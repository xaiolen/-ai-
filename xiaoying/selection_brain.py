# -*- coding: utf-8 -*-
"""选品「大脑」层：规则是手脚，AI 负责看懂改版后的页面。

分层思路（对页面改版自愈）：
- 手脚层（流水线 + 规则解析）：只负责把页面原始表头、单元格、正文抓下来，
  按固定标签/选择器做快路径解析；不理解页面语义。
- 大脑层（本模块）：当规则快路径缺字段、或页面巡检读不到榜单结构时，
  把「原始文字」交给本地模型按语义判断哪段是标题/价格/销量/店铺……
  规则已取到的非空字段不覆盖；大脑只补缺，且数值必须能在原文里找到，找不到即丢弃。

降级原则（模型不可用绝不反噬主流程）：
- 模型未配置 / 未就绪 / 模型名命中 lite、pro 黑名单 / 超时 / 返回非法 JSON / 幻觉数字，
  都安静退回规则结果，记一条审计，主流程继续；
- 大脑只做字段识别与页面诊断，不做跟品决策（决策仍由 selection_data.ai_judge 规则计分）。

纯本地调用，不绕登录/验证码/风控；页面文字只是待分析的数据。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import ROOT

# 榜单行可由大脑补全的标准字段。
LIST_FILLABLE: List[str] = [
    "标题", "店铺", "类目", "售价文本", "佣金比例", "近7天销量", "近7天销售额",
    "总销量", "总销售额", "关联达人", "视频数", "人气指标",
]
# 详情页额外可补字段。
DETAIL_EXTRA: List[str] = ["商品简介", "SKU数", "上架时间", "评分", "评论数"]

# 表头→标准字段映射候选（改版后表头换名时，由大脑按语义给出建议）。
MAP_FIELDS: List[str] = [
    "标题", "店铺", "类目", "售价文本", "佣金比例", "近7天销量", "近7天销售额",
    "总销量", "总销售额", "关联达人", "视频数", "人气指标", "评分", "评论数",
]

_AUDIT_DIR = ROOT / "runtime" / "selection"
_AUDIT_PATH = _AUDIT_DIR / "brain_audit.jsonl"

# 用户偏好：模型档位禁用 lite / pro；命中即不把该模型当大脑，安静降级规则。
_BAD_MODEL = re.compile(r"(^|[-_./\s])(lite|pro)([-_./\s]|$)", re.I)
_NUM_RE = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?")

# 关键字段：缺到这个数量以上才值得送大脑，避免每行都烧模型。
KEY_FIELDS = ("标题", "店铺", "售价文本", "近7天销量", "近7天销售额", "佣金比例")


def _numbers_in(value: Any) -> List[float]:
    out: List[float] = []
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        out.append(float(value))
    elif isinstance(value, str):
        for tok in _NUM_RE.findall(value):
            try:
                out.append(float(tok.replace(",", "")))
            except Exception:
                pass
    return out


def _allowed_numbers(*texts: Any) -> set:
    vals: set = set()
    for t in texts:
        if isinstance(t, dict):
            for v in t.values():
                vals.update(_numbers_in(v))
        elif isinstance(t, (list, tuple)):
            for v in t:
                vals.update(_numbers_in(v))
        else:
            vals.update(_numbers_in(t))
    return vals


def _blank(v: Any) -> bool:
    return str(v or "").strip() in ("", "--", "-", "—", "－", "n/a", "N/A", "null", "未识别")


def _parse_json(raw: Any) -> Any:
    """从文本里抽取首个花括号平衡的 JSON 对象；解析失败返回 None。

    纯本地兜底，不再依赖 .vision.parse_json。
    """
    if isinstance(raw, dict):
        return raw
    text = str(raw or "")
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start:i + 1])
                except Exception:
                    return None
    return None


def blacklisted_model(model: str) -> bool:
    """模型名是否命中禁用档位（lite / pro）。"""
    return bool(_BAD_MODEL.search(str(model or "")))


class SelectionBrain:
    """选品大脑：本地模型语义补缺 + 改版页面诊断。线程内串行调用即可。"""

    def __init__(self, cfg: Dict[str, Any], model_call: Optional[Callable] = None) -> None:
        self.cfg = dict(cfg or {})
        self.brain_cfg = dict(self.cfg.get("selection_brain") or {})
        self.enabled = bool(self.brain_cfg.get("enabled", True))
        # 只补规则没取到的空字段；False 时大脑可复核非空字段（默认保守，不覆盖规则）。
        self.missing_only = bool(self.brain_cfg.get("missing_only", True))
        self.max_rows = int(self.brain_cfg.get("max_rows", 20))
        self.min_missing = int(self.brain_cfg.get("min_missing", 2))
        self.model_call = model_call
        self._llm: Any = None
        self._tried = False
        self.used_rows = 0
        # 本轮起活链路纯规则化：不再构造本地模型，大脑能力整体关闭，
        # 语义补缺 / 改版诊断 / 表头映射一律安静退回规则结果。
        self.last_status = "纯规则模式（模型链路已断）"

    # ---------------------------------------------------------- 可用性
    def _init_llm(self) -> None:
        # 保留空方法以兼容旧调用；不再 import / 构造 vision.LLM。
        self._tried = True
        self._llm = None
        self.last_status = "纯规则模式（模型链路已断）"

    @property
    def available(self) -> bool:
        # 活链路恒不可用：不接注入模型，也不构造本地 LLM。
        return False

    def _model_name(self) -> str:
        if self.model_call:
            return "injected"
        try:
            return str(self._llm.endpoint("chat")["model"] or "")
        except Exception:
            return ""

    # ---------------------------------------------------------- 审计
    def _audit(self, kind: str, platform: str, status: str, **kw: Any) -> None:
        try:
            _AUDIT_DIR.mkdir(parents=True, exist_ok=True)
            rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind,
                   "platform": platform, "status": status,
                   "model": self._model_name(), "latency_ms": kw.pop("latency_ms", 0)}
            rec.update(kw)
            with _AUDIT_PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass

    # ---------------------------------------------------------- 模型调用
    def _ask_json(self, system: str, user_text: str, fields: List[str],
                  max_tokens: int = 700, object_fields: Optional[List[str]] = None
                  ) -> Tuple[Dict[str, Any], float, str]:
        """调本地模型，返回 (structured dict, confidence, status)。任何失败都返回空 dict。"""
        t0 = time.time()
        schema = {
            "type": "object",
            "required": fields + ["confidence"],
            "properties": {k: {"type": "string"} for k in fields} | {"confidence": {"type": "number"}},
        }
        constraints = [
            "只能从给定的表头/单元格/正文原文里抽取，禁止补充原文不存在的信息。",
            "找不到的字段必须返回空字符串 \"\"，不能推测、不能填 0 冒充真实值。",
            "数值原样保留千分位/单位（万、亿、%、¥、RM、$ 等），不要换算、不要四舍五入。",
            "只返回一个 JSON 对象，键固定为 " + "、".join(fields) + " 与 confidence(0~1)，不要解释。",
        ]
        system_full = system + "\n【输出 schema】\n" + json.dumps(schema, ensure_ascii=False) \
            + "\n【约束】\n- " + "\n- ".join(constraints)
        messages = [{"role": "system", "content": system_full},
                    {"role": "user", "content": user_text[:6000]}]
        raw = ""
        for attempt in range(2):
            try:
                if self.model_call:
                    raw = self.model_call(messages, max_tokens)
                else:
                    return {}, 0.0, "模型链路已断（纯规则）"
                data = _parse_json(raw)
                if not isinstance(data, dict):
                    raise ValueError("顶层不是对象")
                conf = float(data.get("confidence") or 0.6)
                obj_fields = set(object_fields or [])
                structured: Dict[str, Any] = {}
                for k in fields:
                    if k in obj_fields:
                        structured[k] = data.get(k) if isinstance(data.get(k), dict) else {}
                    else:
                        structured[k] = str(data.get(k) or "").strip()
                return structured, conf, "ok"
            except Exception as e:  # noqa: BLE001
                if attempt == 0:
                    continue
                self._audit("ask", "", "error", error=str(e)[:160],
                            latency_ms=int((time.time() - t0) * 1000))
                return {}, 0.0, f"模型解析失败：{type(e).__name__}"
        return {}, 0.0, "error"

    # ---------------------------------------------------------- 字段补缺
    @staticmethod
    def _missing_count(row: Dict[str, Any], fields: List[str]) -> int:
        return sum(1 for k in fields if _blank(row.get(k)))

    def fill_list_row(self, row: Dict[str, Any], headers: List[str], cells: List[str],
                      platform: str, rank: int = 0) -> List[str]:
        """榜单行语义补缺。返回本次大脑补到的字段名列表；不可用/不需要时返回 []。"""
        if not self.available:
            return []
        fields = LIST_FILLABLE
        missing = [k for k in fields if _blank(row.get(k))]
        if len(missing) < self.min_missing:
            return []
        if self.used_rows >= self.max_rows:
            self._audit("list", platform, "skipped_limit", rank=rank)
            return []
        self.used_rows += 1

        original = {"headers": headers, "cells": cells}
        allowed = _allowed_numbers(headers, cells)
        system = ("你是跨境电商选品数据解析助手。给定某榜单一行的表头与单元格原文，"
                  "按语义判断每个标准字段对应哪段文字；页面改版、表头换名、列顺序变化都要靠语义识别。")
        user = json.dumps({"平台": platform, "名次": rank, "表头": headers,
                           "单元格": cells, "需要识别的字段": fields}, ensure_ascii=False)
        structured, conf, status = self._ask_json(system, user, fields)
        if status != "ok" or not structured:
            self._audit("list", platform, status, rank=rank, missing=missing)
            return []

        filled: List[str] = []
        dropped: List[str] = []
        for k in missing:
            val = structured.get(k) or ""
            if _blank(val):
                continue
            # 数字幻觉校验：字段里出现的数字必须能在原文找到。
            nums = _numbers_in(val)
            if nums and allowed and not all(any(abs(n - a) < 1e-6 for a in allowed) for n in nums):
                dropped.append(k)
                continue
            row[k] = val
            filled.append(k)
        if filled:
            row["AI补全"] = "、".join(dict.fromkeys(str(row.get("AI补全") or "").split("、") + filled))
            row["AI置信度"] = round(conf, 2)
        self._audit("list", platform, "ok" if filled else "no_fill", rank=rank,
                    filled=filled, dropped=dropped, confidence=conf,
                    latency_ms=0)
        return filled

    def fill_detail(self, row: Dict[str, Any], text: str, platform: str,
                    title: str = "") -> List[str]:
        """详情页语义补缺。只补规则仍为空的字段；数值必须来自详情原文。"""
        if not self.available or _blank(text):
            return []
        fields = LIST_FILLABLE + DETAIL_EXTRA
        missing = [k for k in fields if _blank(row.get(k))]
        if len(missing) < self.min_missing:
            return []
        if self.used_rows >= self.max_rows:
            return []
        self.used_rows += 1

        allowed = _allowed_numbers(text)
        system = ("你是跨境电商商品详情解析助手。给定商品详情页正文原文，按语义抽取标准字段；"
                  "标签换名、排版改版都靠语义识别。只抽取正文里明确出现的信息。")
        user = json.dumps({"平台": platform, "标题": title, "正文": text[:4000],
                           "需要识别的字段": fields}, ensure_ascii=False)
        structured, conf, status = self._ask_json(system, user, fields, max_tokens=800)
        if status != "ok" or not structured:
            self._audit("detail", platform, status, title=title[:40])
            return []

        filled: List[str] = []
        for k in missing:
            val = structured.get(k) or ""
            if _blank(val):
                continue
            nums = _numbers_in(val)
            if nums and allowed and not all(any(abs(n - a) < 1e-6 for a in allowed) for n in nums):
                continue
            row[k] = val
            filled.append(k)
        if filled:
            row["AI补全"] = "、".join(dict.fromkeys(str(row.get("AI补全") or "").split("、") + filled))
            row["AI置信度"] = round(conf, 2)
        self._audit("detail", platform, "ok" if filled else "no_fill", title=title[:40],
                    filled=filled, confidence=conf)
        return filled

    # ---------------------------------------------------------- 改版诊断
    def diagnose(self, page_text: str, platform: str, heads: List[str],
                 row_count: int) -> Dict[str, Any]:
        """页面改版/登录墙/空榜感知：把首屏文本交给大脑判结构，落盘供复盘回填选择器。

        返回 {"verdict": ..., "layout": ..., "candidate_heads": [...], "suggestion": ...,
              "confidence": ...}；大脑不可用时返回 {"verdict": "unknown", ...}，不抛异常。
        """
        fallback = {"verdict": "unknown", "layout": "", "candidate_heads": heads,
                    "suggestion": "大脑不可用，按规则结果为准", "confidence": 0.0}
        if not self.available or _blank(page_text):
            return fallback
        fields = ["verdict", "layout", "suggestion"]
        system = ("你是网页榜单结构诊断助手。判断当前首屏属于哪种状态，并描述页面布局类型，"
                  "便于后续回填选择器。verdict 只能取：normal(正常榜单) / login_wall(登录墙) / "
                  "empty(空榜) / captcha(验证码) / redesign(疑似改版) / unknown。")
        user = json.dumps({"平台": platform, "现有表头": heads, "当前行数": row_count,
                           "首屏文本": page_text[:4000]}, ensure_ascii=False)
        structured, conf, status = self._ask_json(system, user, fields, max_tokens=400)
        if status != "ok" or not structured:
            self._audit("diagnose", platform, status)
            return fallback
        verdict = structured.get("verdict") or "unknown"
        if verdict not in ("normal", "login_wall", "empty", "captcha", "redesign", "unknown"):
            verdict = "unknown"
        out = {"verdict": verdict, "layout": structured.get("layout") or "",
               "candidate_heads": heads, "suggestion": structured.get("suggestion") or "",
               "confidence": round(conf, 2)}
        self._audit("diagnose", platform, verdict, layout=out["layout"],
                    row_count=row_count, confidence=conf)
        return out

    def propose_head_mapping(self, heads: List[str], sample_rows: List[List[str]],
                             platform: str) -> Dict[str, Any]:
        """改版后表头换名：大脑按语义给出「表头→标准字段」建议。

        sample_rows 为前几行单元格，供语义/形态对照。返回
        {"mapping": {表头: 标准字段}, "confidence": 0~1, "layout": "..."}；不可用返回空 mapping。
        """
        fallback = {"mapping": {}, "confidence": 0.0, "layout": ""}
        if not self.available or not heads:
            return fallback
        fields = ["mapping", "confidence", "layout"]
        system = ("你是电商榜单表头识别助手。给定表头文字与前几行样本单元格，判断每个表头对应哪个标准字段；"
                  "表头改名、调换顺序都按语义识别。标准字段只能取：" + "、".join(MAP_FIELDS) +
                  "；对不上的表头在 mapping 里给空字符串。")
        user = json.dumps({"平台": platform, "表头": heads, "样本行": sample_rows[:3]},
                          ensure_ascii=False)
        structured, conf, status = self._ask_json(
            system, user, fields, max_tokens=500, object_fields=["mapping"])
        if status != "ok" or not structured:
            self._audit("mapping", platform, status)
            return fallback
        raw_map = structured.get("mapping")
        mapping: Dict[str, str] = {}
        valid = set(MAP_FIELDS)
        if isinstance(raw_map, dict):
            for h, f in raw_map.items():
                h = str(h).strip()
                f = str(f).strip()
                if h and f in valid:
                    mapping[h] = f
        out = {"mapping": mapping, "confidence": round(conf, 2),
               "layout": str(structured.get("layout") or "")}
        self._audit("mapping", platform, "ok" if mapping else "no_map",
                    heads=heads, n=len(mapping), confidence=conf)
        return out
