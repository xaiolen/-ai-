# -*- coding: utf-8 -*-
"""选品自适应规则库（改版自愈的「自己改」部分）。

红线：AI 不改 Python 源码，只更新运行时规则数据（表头别名映射）。
内置硬编码别名是兜底；本库存的是大脑从当前页面样本反推、并经本地回跑校验通过的新映射，
优先级高于内置。每条规则带来源样本、置信度、命中/失败计数与版本，可一键回滚到内置默认。

闭环：
1. 规则快路径解析整页样本，统计关键字段命中率；
2. 命中率偏低时大脑反推「新表头 → 标准字段」候选映射；
3. 用候选映射在同批样本上本地回跑，命中率确有提升且无越界字段才采纳；
4. 写入本库；下次采集先合并自适应别名；后续持续低命中会被降权，可 reset 清空。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import ROOT
from .selection_data import FIELDS, list_row, num

STORE_PATH = ROOT / "runtime" / "selection" / "adaptive_rules.json"
_LOCK = threading.RLock()

# 自愈只允许映射到这些可采集的标准字段，防止模型把表头乱映射到分数/建议类字段。
_ALLOWED_TARGETS = {
    "标题", "店铺", "类目", "售价文本", "佣金比例", "近7天销量", "近7天销售额",
    "总销量", "总销售额", "关联达人", "视频数", "人气指标", "评分", "评论数",
}
KEY_FIELDS = ("标题", "店铺", "售价文本", "近7天销量", "近7天销售额", "佣金比例")

# 表头偏离多少比例以上算疑似改版（基线非空时才比较）。
CHANGE_RATIO = 0.4
MAX_HISTORY = 20


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _norm(head: str) -> str:
    return re.sub(r"\s+", "", str(head or "")).lower()


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _blank(v: Any) -> bool:
    return str(v or "").strip() in ("", "--", "-", "—", "－", "n/a", "N/A", "null", "未识别")


def _key_hit_count(row: Dict[str, Any]) -> int:
    return sum(1 for k in KEY_FIELDS if not _blank(row.get(k)))


def evaluate(platform: str, heads: List[str], sample_rows: List[List[str]],
             aliases: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """在样本行上回跑规则解析，返回关键字段命中数与命中率（不调模型）。"""
    if not sample_rows:
        return {"hits": 0, "rate": 0.0, "per_row": []}
    per_row: List[int] = []
    total = 0
    for cells in sample_rows:
        row = list_row(heads, list(cells or []), platform, extra_aliases=aliases)
        h = _key_hit_count(row)
        per_row.append(h)
        total += h
    rate = total / (len(sample_rows) * len(KEY_FIELDS))
    return {"hits": total, "rate": round(rate, 3), "per_row": per_row}


class AdaptiveRules:
    def __init__(self, path: Path = STORE_PATH) -> None:
        self.path = Path(path)

    # ---------------------------------------------------------- 持久化
    def _read(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {"schema": "xiaoying/adaptive-rules/v1", "platforms": {}}

    def _write(self, data: Dict[str, Any]) -> None:
        data["updated"] = _now()
        _atomic_write(self.path, json.dumps(data, ensure_ascii=False, indent=1))

    def _platform(self, data: Dict[str, Any], platform: str) -> Dict[str, Any]:
        plats = data.setdefault("platforms", {})
        p = plats.setdefault(platform, {"entries": []})
        p.setdefault("baseline_heads", [])
        p.setdefault("layout", {"type": "", "clues": [], "ok": 0, "fail": 0})
        p.setdefault("history", [])
        p.setdefault("stats", {"runs": 0, "healed": 0, "last_verdict": ""})
        return p

    # ---------------------------------------------------------- 合并视图
    def aliases(self, platform: str) -> Dict[str, str]:
        """当前生效的自适应别名：归一化表头 → 标准字段。"""
        with _LOCK:
            data = self._read()
            out: Dict[str, str] = {}
            for e in (self._platform(data, platform).get("entries") or []):
                if e.get("status") != "active":
                    continue
                to = str(e.get("to") or "")
                if to in _ALLOWED_TARGETS:
                    out[_norm(e.get("head"))] = to
            return out

    def entries(self, platform: str) -> List[Dict[str, Any]]:
        with _LOCK:
            return list(self._platform(self._read(), platform).get("entries") or [])

    # ---------------------------------------------------------- 学习采纳
    def propose(self, platform: str, header_map: Dict[str, str], confidence: float,
                heads: List[str], sample_rows: List[List[str]],
                sample: str = "", min_confidence: float = 0.55) -> Dict[str, Any]:
        """校验并采纳候选表头映射。返回采纳/拒绝报告；不通过则不落库。"""
        report: Dict[str, Any] = {"accepted": False, "added": [], "rejected": [],
                                  "baseline": None, "candidate": None, "reason": ""}
        clean_map: Dict[str, str] = {}
        for head, to in (header_map or {}).items():
            head = str(head or "").strip()
            to = str(to or "").strip()
            if not head or to not in _ALLOWED_TARGETS:
                report["rejected"].append({"head": head, "to": to, "why": "目标字段不合法"})
                continue
            clean_map[head] = to
        if not clean_map:
            report["reason"] = "没有合法的候选映射"
            return report
        if float(confidence or 0) < min_confidence:
            report["reason"] = f"置信度 {confidence} 低于阈值 {min_confidence}"
            return report

        baseline = evaluate(platform, heads, sample_rows)
        cand_aliases = dict(self.aliases(platform))
        cand_aliases.update({_norm(h): t for h, t in clean_map.items()})
        candidate = evaluate(platform, heads, sample_rows, aliases=cand_aliases)
        report["baseline"] = baseline
        report["candidate"] = candidate

        # 必须确有提升，且候选关键字段命中达到可用下限；否则视为误判，不采纳。
        if candidate["hits"] <= baseline["hits"]:
            report["reason"] = "回跑命中率未提升，候选映射不采纳"
            return report
        if candidate["hits"] < 2:
            report["reason"] = "回跑命中字段过少，候选映射不采纳"
            return report

        with _LOCK:
            data = self._read()
            plat = self._platform(data, platform)
            entries = plat.setdefault("entries", [])
            now = _now()
            for head, to in clean_map.items():
                key = "alias:" + _norm(head)
                existing = next((e for e in entries if e.get("key") == key), None)
                if existing:
                    existing["to"] = to
                    existing["confidence"] = max(float(existing.get("confidence") or 0),
                                                 float(confidence))
                    existing["updated"] = now
                    existing["version"] = int(existing.get("version") or 1) + 1
                    existing["status"] = "active"
                    report["added"].append(head)
                else:
                    entries.append({
                        "key": key, "kind": "alias", "head": head, "to": to,
                        "confidence": round(float(confidence), 2), "sample": sample[:300],
                        "ok": 0, "fail": 0, "status": "active",
                        "created": now, "updated": now, "version": 1,
                    })
                    report["added"].append(head)
            self._write(data)
        report["accepted"] = True
        report["reason"] = f"回跑命中 {baseline['hits']} → {candidate['hits']}，已采纳 {len(report['added'])} 条"
        return report

    # ---------------------------------------------------------- 命中反馈
    def record(self, platform: str, head: str, ok: bool) -> None:
        """后续采集反馈：持续失败的自适应映射降权为 degraded。"""
        with _LOCK:
            data = self._read()
            plat = self._platform(data, platform)
            key = "alias:" + _norm(head)
            for e in plat.get("entries") or []:
                if e.get("key") != key:
                    continue
                e["ok"] = int(e.get("ok") or 0) + (1 if ok else 0)
                e["fail"] = int(e.get("fail") or 0) + (0 if ok else 1)
                e["updated"] = _now()
                if not ok and int(e.get("fail") or 0) >= 3:
                    e["status"] = "degraded"
                elif ok:
                    e["status"] = "active"
                self._write(data)
                return

    # ---------------------------------------------------------- 改版检测 / 基线
    def compare_baseline(self, platform: str, heads: List[str]) -> Dict[str, Any]:
        """本次表头与上次成功基线对比；首次运行（无基线）不算改版。"""
        with _LOCK:
            data = self._read()
            plat = self._platform(data, platform)
            baseline = [str(h) for h in (plat.get("baseline_heads") or [])]
            cur = [str(h) for h in (heads or [])]
            if not baseline:
                return {"changed": False, "ratio": 0.0, "added": cur, "removed": [],
                        "baseline": [], "note": "首次采集，无基线可对比"}
            bn = {_norm(h) for h in baseline}
            cn = {_norm(h) for h in cur}
            added = [h for h in cur if _norm(h) not in bn]
            removed = [h for h in baseline if _norm(h) not in cn]
            union = len(bn | cn) or 1
            ratio = len(bn ^ cn) / union
            return {"changed": ratio >= CHANGE_RATIO, "ratio": round(ratio, 3),
                    "added": added, "removed": removed, "baseline": baseline}

    def record_success(self, platform: str, heads: List[str],
                       layout: str = "", clues: Optional[List[str]] = None) -> None:
        """本轮成功采到行：更新基线表头、布局线索与运行统计。"""
        with _LOCK:
            data = self._read()
            plat = self._platform(data, platform)
            plat["baseline_heads"] = [str(h) for h in (heads or [])]
            if layout:
                plat["layout"]["type"] = layout
            if clues:
                plat["layout"]["clues"] = [str(c) for c in clues][:8]
            plat["layout"]["ok"] = int(plat["layout"].get("ok") or 0) + 1
            stats = plat.setdefault("stats", {})
            stats["runs"] = int(stats.get("runs") or 0) + 1
            stats["last_verdict"] = "normal"
            self._write(data)

    def record_fail(self, platform: str, heads: List[str], verdict: str, note: str = "") -> None:
        """本轮读不到行/改版：记失败与历史，不覆盖成功基线。"""
        with _LOCK:
            data = self._read()
            plat = self._platform(data, platform)
            plat["layout"]["fail"] = int(plat["layout"].get("fail") or 0) + 1
            stats = plat.setdefault("stats", {})
            stats["runs"] = int(stats.get("runs") or 0) + 1
            stats["last_verdict"] = str(verdict or "unknown")
            hist = plat.setdefault("history", [])
            hist.append({"ts": _now(), "verdict": str(verdict or "unknown"),
                         "heads": [str(h) for h in (heads or [])],
                         "note": str(note or "")[:200]})
            plat["history"] = hist[-MAX_HISTORY:]
            self._write(data)

    def mark_healed(self, platform: str) -> None:
        """自适应/大脑介入后本轮成功，记一次自愈。"""
        with _LOCK:
            data = self._read()
            stats = self._platform(data, platform).setdefault("stats", {})
            stats["healed"] = int(stats.get("healed") or 0) + 1
            self._write(data)

    def history(self, platform: str) -> List[Dict[str, Any]]:
        with _LOCK:
            return list(self._platform(self._read(), platform).get("history") or [])

    # ---------------------------------------------------------- 回滚 / 概览
    def reset(self, platform: Optional[str] = None) -> int:
        with _LOCK:
            data = self._read()
            plats = data.get("platforms") or {}
            if platform:
                plats.pop(platform, None)
            else:
                plats.clear()
            self._write(data)
            return len(plats)

    def info(self) -> Dict[str, Any]:
        with _LOCK:
            data = self._read()
            out: Dict[str, Any] = {"updated": data.get("updated", ""), "platforms": {}}
            for p, plat in (data.get("platforms") or {}).items():
                entries = plat.get("entries") or []
                out["platforms"][p] = {
                    "total": len(entries),
                    "active": sum(1 for e in entries if e.get("status") == "active"),
                    "degraded": sum(1 for e in entries if e.get("status") == "degraded"),
                    "baseline_heads": plat.get("baseline_heads") or [],
                    "layout": plat.get("layout") or {},
                    "stats": plat.get("stats") or {},
                    "history": (plat.get("history") or [])[-5:],
                    "entries": entries,
                }
            return out


_STORE: Optional[AdaptiveRules] = None
_STORE_LOCK = threading.Lock()


def get_rules(path: Optional[Path] = None) -> AdaptiveRules:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None or (path and Path(path) != _STORE.path):
            _STORE = AdaptiveRules(path or STORE_PATH)
        return _STORE
