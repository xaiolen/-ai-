# -*- coding: utf-8 -*-
"""集成点三 · 数据提取（调用方 M2-12）。

规则抽取负责「准」，助手只负责「懂」：只能解释已抽到的数据，不能补数字。
所有数字都要与 raw_rows 逐一比对，出现集合外数字即判幻觉 → 重试一次 → 降级。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Tuple

from .assistant import Assistant, Req

NUM_RE = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?")

EXTRACT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["summary", "field_notes", "anomalies", "suggested_variables"],
    "properties": {
        "summary": {"type": "string"},
        "field_notes": {"type": "array"},
        "anomalies": {"type": "array"},
        "suggested_variables": {"type": "array"},
    },
}

CONSTRAINTS = [
    "只能使用给定 raw_rows 中的数据，禁止补充任何不存在的值。",
    "缺失字段必须写「未识别」，不能推测、不能填空字符串冒充。",
    "摘要中每一个数字都必须能在 raw_rows 中找到；找不到即判违规。",
    "字段说明只解释字段含义，不给业务建议。",
    "不确定时返回 clarify，并指出是哪一行哪一列不确定。",
]


def _num(s: Any) -> float | None:
    try:
        return float(str(s).replace(",", "").strip())
    except Exception:
        return None


def numbers_in(value: Any) -> List[float]:
    out: List[float] = []
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        out.append(float(value))
    elif isinstance(value, str):
        for tok in NUM_RE.findall(value):
            v = _num(tok)
            if v is not None:
                out.append(v)
    return out


def allowed_numbers(raw_rows: List[Dict[str, Any]], row_count: int | None = None) -> set:
    vals = set()
    for row in raw_rows:
        for v in (row or {}).values():
            vals.update(numbers_in(v))
    n = len(raw_rows) if row_count is None else row_count
    vals.add(float(n))
    # 行号 / 序号也是合法数字（「第 2 行」不算幻觉）
    vals.update(float(i) for i in range(0, n + 1))
    return vals


def find_hallucinations(texts: List[str], allowed: set) -> List[str]:
    bad: List[str] = []
    for t in texts:
        for tok in NUM_RE.findall(str(t or "")):
            v = _num(tok)
            if v is None:
                continue
            if v not in allowed:
                bad.append(tok)
    return bad


def truncate_rows(raw_rows: List[Dict[str, Any]], keep: int = 20) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    rows = raw_rows or []
    stats = {"total": len(rows), "kept": min(len(rows), keep),
             "empty_rate": _empty_rate(rows)}
    return rows[:keep], stats


def _empty_rate(rows: List[Dict[str, Any]]) -> float:
    total = sum(len(r or {}) for r in rows) or 1
    empty = sum(1 for r in rows for v in (r or {}).values() if str(v).strip() in ("", "未识别"))
    return round(empty / total, 3)


def needs_assistant(raw_rows: List[Dict[str, Any]], fields: List[str], want_notes: bool = False,
                    low_conf: bool = False) -> bool:
    if want_notes or low_conf:
        return True
    if len(fields) > 5:
        return True
    for row in raw_rows:
        for v in (row or {}).values():
            if isinstance(v, str) and len(v) > 40 and not str(v).strip().replace(".", "").isdigit():
                return True
    return False


class Extractor:
    def __init__(self, assistant: Assistant):
        self.assistant = assistant

    def explain(self, goal: str, raw_rows: List[Dict[str, Any]], fields: List[str],
                capture_id: str = "") -> Dict[str, Any]:
        rows, stats = truncate_rows(raw_rows)
        base = {"rows": raw_rows, "stats": stats, "capture_id": capture_id,
                "summary": "", "field_notes": [], "anomalies": [], "suggested_variables": []}
        if not self.assistant.available:
            return {**base, "status": "error", "message": self.assistant.degrade("extractor")}
        if not needs_assistant(raw_rows, fields):
            return {**base, "status": "ok", "message": "字段少且结构规整，未调用助手", "called": False}

        allowed = allowed_numbers(raw_rows)
        attempts = 0
        err_text = ""
        resp = None
        while attempts < 2:
            ctx = {"capture_id": capture_id, "fields": fields, "rows": rows, "stats": stats}
            req = Req(caller="extractor", mode="generate" if not err_text else "explain",
                      user_text=goal + (("\n" + err_text) if err_text else ""),
                      context_ref=ctx, output_schema=EXTRACT_SCHEMA, constraints=CONSTRAINTS)
            resp = self.assistant.ask(req)
            attempts += 1
            if resp.status in ("refuse", "error"):
                return {**base, "status": resp.status,
                        "message": resp.content or self.assistant.degrade("extractor"), "called": True}
            s = resp.structured
            bad = find_hallucinations([s.get("summary") or ""] +
                                      [json.dumps(x, ensure_ascii=False) for x in
                                       (s.get("field_notes") or []) + (s.get("anomalies") or [])],
                                      allowed)
            if not bad:
                err_text = ""
                break
            err_text = "上次输出出现表中不存在的数字：" + "、".join(bad[:5]) + "，请只用 raw_rows 里的数字重写。"
        else:
            return {**base, "status": "error", "called": True,
                    "message": "数字比对未通过，数据说明不可用，原始数据不受影响。"}

        s = resp.structured
        return {**base, "status": "ok", "called": True,
                "summary": s.get("summary") or "", "field_notes": s.get("field_notes") or [],
                "anomalies": s.get("anomalies") or [],
                "suggested_variables": s.get("suggested_variables") or [],
                "message": "数据说明已生成（AI 生成，请核对）",
                "attempts": attempts, "confidence": resp.confidence}
