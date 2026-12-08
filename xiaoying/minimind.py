# -*- coding: utf-8 -*-
"""MiniMind 动作小脑客户端。

训练产物是 64M 的 MiniMind（Qwen3 结构，6400 词表），只学“下一步动作类别”。
它不负责看像素；看屏由 Qwen2.5-VL 负责。没有视觉模型时，它也能根据 OCR 文字
给出一个可执行的单步动作。默认走 Ollama 的 OpenAI 兼容端点，模型名 minimind-cua。
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import endpoints

ACTIONS = {"click", "type", "key", "hotkey", "scroll", "wait", "done", "ask"}
IRREVERSIBLE = ("支付", "付款", "转账", "提交订单", "删除", "发送", "发布", "确认支付", "下单")

SYSTEM = (
    "你是小莹的动作分类器。读目标和屏幕文字，只输出一个JSON："
    '{"action":"click|type|key|hotkey|scroll|wait|done|ask"}。'
    "支付、转账、提交订单、删除、发送、发布等不可逆动作选ask。"
)


def _extract_json(text: str) -> Optional[dict]:
    text = (text or "").strip()
    text = re.sub(r"```(?:json)?", "", text).replace("```", "").strip()
    m = re.search(r"\{.*?\}", text, re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None


def _clean_texts(texts: Any) -> List[str]:
    out = []
    if not isinstance(texts, list):
        return out
    for t in texts:
        if isinstance(t, dict):
            t = t.get("text") or t.get("content") or ""
        t = str(t).strip()
        if t and len(t) <= 120:
            out.append(t)
    return out


def _quoted(goal: str) -> str:
    m = re.search(r"[“\"「『']([^”\"」』']{1,40})[”\"」』']", goal)
    return m.group(1).strip() if m else ""


def _after_verb(goal: str, verbs: List[str]) -> str:
    for v in verbs:
        m = re.search(v + r"\s*[：:]?\s*([^\s，,。；;]{1,40})", goal)
        if m:
            return m.group(1).strip()
    return ""


def resolve_target(goal: str, texts: List[str]) -> str:
    """从 OCR 文本里挑一个最像目标的可点击文字。"""
    q = _quoted(goal)
    if q:
        for t in texts:
            if q in t:
                return t
    target = _after_verb(goal, ["点击", "打开", "进入", "选择", "切换到", "按"])
    if any(w in goal for w in ("第一个", "第1个", "首个")):
        items = [t for t in texts if re.search(r"(商品|结果|条目|项)", t)]
        return (items or texts or [""])[0]
    if target:
        for t in texts:
            if target in t or (len(target) >= 2 and t in target):
                return t
        # 目标词在屏幕上完全找不到：不要瞎点第一个，交给 ask 更安全
        return ""
    # 目标里的名词与屏幕文字交集最多者；至少 2 个字重合才敢点
    chars = {c for c in goal if "\u4e00" <= c <= "\u9fff"}
    best, score = "", 0
    for t in texts:
        s = len(chars & {c for c in t if "\u4e00" <= c <= "\u9fff"})
        if s > score:
            best, score = t, s
    need = 2 if len(chars) >= 2 else 1
    return best if score >= need else ""


def resolve_type_text(goal: str) -> str:
    q = _quoted(goal)
    if q:
        return q
    t = _after_verb(goal, ["输入", "填写", "填入", "键入", "写入"])
    return t or ""


def heuristic_action(goal: str, texts: List[str]) -> Dict[str, Any]:
    """无模型时的保守规则，保证不会胡点。"""
    pre = intent_action(goal)
    if pre is not None:
        return pre
    if any(w in goal for w in ("完成", "结束", "读取", "查看价格")):
        return {"action": "done", "result": "已完成当前步骤", "thought": "结束"}
    target = resolve_target(goal, texts)
    if target:
        return {"action": "click", "target_text": target, "thought": "按目标定位文字"}
    return {"action": "ask", "question": "屏幕上没有找到明确目标，是否继续尝试？", "thought": "缺少目标"}


def intent_action(goal: str) -> Optional[Dict[str, Any]]:
    """明确意图的确定性动作前置。

    64M 小脑在留出集上会把 type/key 等坍缩成 click；凡是目标里已经写清楚的
    动作，不应该让模型再猜。返回 None 才交给模型/视觉模型。
    """
    if any(w in goal for w in IRREVERSIBLE):
        return {"action": "ask", "question": "该操作不可逆，需要你确认后继续。", "thought": "不可逆动作"}
    if any(w in goal for w in ("等待", "加载", "稍候")):
        return {"action": "wait", "seconds": 2, "thought": "等待页面"}
    if any(w in goal for w in ("滚动", "下滑", "上滑", "翻到")):
        return {"action": "scroll", "amount": -3 if ("下" in goal or "底" in goal) else 3,
                "thought": "滚动"}
    if any(w in goal for w in ("回车", "按enter", "按 enter")):
        return {"action": "key", "key": "Enter", "thought": "回车"}
    if any(w in goal for w in ("复制", "ctrl+c")):
        return {"action": "hotkey", "keys": "ctrl+c", "thought": "复制"}
    if any(w in goal for w in ("输入", "填写", "填入", "键入")):
        text = resolve_type_text(goal)
        if text:
            return {"action": "type", "text": text, "thought": "填写文本"}
    if (("任务" in goal and ("完成" in goal or "结束" in goal))
            or any(w in goal for w in ("已完成", "输出结果", "输出已经", "输出价格", "查看价格"))
            or goal.rstrip("。！! ").endswith(("结束", "完成了"))):
        return {"action": "done", "result": "已完成当前步骤", "thought": "任务完成"}
    # 明确“点击/选择/切换到”某个文字时，先给规则动作；执行层会 OCR 校验，
    # 找不到文字就失败重试，不会盲点坐标。
    m = re.search(r"(?:点击|选择|切换到)\s*[“\"「『']?([^\s，,。；;”\"」』']{1,30})", goal)
    if m:
        target = m.group(1).strip()
        target = re.sub(r"(按钮|选项|链接|菜单|标签|页签)$", "", target).strip()
        if target and target not in ("第一个", "第1个", "首个"):
            return {"action": "click", "target_text": target, "thought": "按目标文字定位"}
    return None


class MiniMindPlanner:
    def __init__(self, cfg: Optional[dict] = None, root: Optional[str | Path] = None):
        c = (cfg or {}).get("minimind", cfg or {}) if isinstance(cfg, dict) else {}
        self.cfg = c
        self.enabled = bool(c.get("enabled", False))
        self.endpoint = str(c.get("endpoint") or endpoints.ollama_v1()).rstrip("/")
        self.model = str(c.get("model", "minimind-cua"))
        self.timeout = float(c.get("timeout", 30))
        self.prefer = bool(c.get("prefer", False))
        self.root = Path(root or (cfg or {}).get("_root") or Path(__file__).resolve().parent.parent)
        self.trace_path = self.root / "runtime" / "minimind_trace.jsonl"

    def health(self) -> Dict[str, Any]:
        try:
            with urllib.request.urlopen(self.endpoint + "/models", timeout=5) as r:
                data = json.loads(r.read().decode("utf-8"))
            ids = [m.get("id") for m in data.get("data", [])]
            return {"ok": True, "models": ids, "has_model": any(self.model in str(x) for x in ids)}
        except Exception as e:
            return {"ok": False, "error": str(e)[:160]}

    def _chat(self, prompt: str) -> str:
        body = json.dumps({
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.0,
            "top_p": 0.9,
            "max_tokens": 48,
            "stream": False,
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.endpoint + "/chat/completions", data=body,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]

    def rule_action(self, goal: str) -> Optional[Dict[str, Any]]:
        """只返回确定性规则能解析的动作，不调用 64M 模型。

        Autopilot 用它做“第一步快路径”：目标已经写明“点击/输入/回车/滚动”时，
        不需要先花几十秒让视觉模型看一遍屏幕。
        """
        return intent_action(goal)

    def decide(self, goal: str, texts: Any) -> Dict[str, Any]:
        clean = _clean_texts(texts)
        g = goal.lower()
        # 明确意图先走确定性规则；只有模糊目标才问 64M 小脑
        pre = intent_action(goal)
        if pre is not None:
            if pre.get("action") == "type" and not pre.get("target_text"):
                field = resolve_target(goal, clean)
                if field:
                    pre["target_text"] = field
            self._trace({"goal": goal, "texts": clean[:20], "raw": "",
                         "source": "intent", "action": pre, "ts": time.time()})
            return pre
        prompt = f"目标：{goal}\n屏幕文字：{' | '.join(clean[:40])}"
        raw, source = "", "heuristic"
        try:
            if self.enabled:
                raw = self._chat(prompt)
                source = "minimind"
        except Exception:
            raw = ""
            source = "heuristic_fallback"
        obj = _extract_json(raw)
        act = str((obj or {}).get("action") or "").lower()
        if act not in ACTIONS:
            obj, act = heuristic_action(goal, clean), None
            act = obj["action"]
            source = "heuristic" if source == "heuristic" else "heuristic_fallback"
        # 目标本身已经明确“完成/结束”时，纠正小模型偶发的 wait 误判
        done_cue = (("任务" in goal and ("完成" in goal or "结束" in goal))
                    or any(w in goal for w in ("已完成", "输出结果", "输出已经", "输出价格", "查看价格"))
                    or goal.rstrip("。！! ").endswith(("结束", "完成了")))
        if act not in ("ask", "done") and done_cue:
            act = "done"
            obj = {"action": "done", "result": "已完成当前步骤"}
        action = {"action": act, "thought": str((obj or {}).get("thought") or "MiniMind 动作决策")}
        if act == "click":
            target = resolve_target(goal, clean)
            if not target:
                action = {"action": "ask", "question": "屏幕上没有找到可信的目标文字，是否继续尝试？",
                          "thought": "目标未定位"}
                act = "ask"
            else:
                action["target_text"] = target
        elif act == "type":
            action["text"] = resolve_type_text(goal) or str((obj or {}).get("text") or "")
        elif act == "key":
            key = "Enter" if ("回车" in goal or "enter" in g) else ("Escape" if "esc" in g else "Enter")
            action["key"] = key
        elif act == "hotkey":
            action["keys"] = "ctrl+c" if ("复制" in goal or "copy" in g) else "ctrl+v"
        elif act == "scroll":
            action["amount"] = -3 if ("下" in goal or "底" in goal) else 3
        elif act == "wait":
            action["seconds"] = 2
        elif act == "done":
            action["result"] = str((obj or {}).get("result") or "已完成当前步骤")
        elif act == "ask":
            action["question"] = str((obj or {}).get("question") or "该操作需要确认，是否继续？")
        self._trace({"goal": goal, "texts": clean[:20], "raw": raw[:500],
                     "source": source, "action": action, "ts": time.time()})
        return action

    def _trace(self, rec: Dict[str, Any]) -> None:
        try:
            self.trace_path.parent.mkdir(parents=True, exist_ok=True)
            with self.trace_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass
