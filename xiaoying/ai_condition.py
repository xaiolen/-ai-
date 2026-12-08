# -*- coding: utf-8 -*-
"""集成点二 · 条件判断（调用方 M2-15）。

自然语言条件 → 机器可验证断言 → 规则判定 pass / fail / unknown。
unknown 是独立状态，绝不折叠成 true/false。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List

from .assistant import Assistant, Req

EXPR_TYPES = ("element_exists", "text_contains", "state", "count", "color", "combine")
OPERATORS = {
    "element_exists": {"exists", "not_exists"},
    "text_contains": {"contains", "not_contains"},
    "state": {"equals", "not_equals", "truthy", "falsy"},
    "count": {"eq", "gt", "gte", "lt", "lte"},
    "color": {"equals", "not_equals"},
    "combine": {"and", "or", "not"},
}

ASSERTION_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["assertion", "explain", "verifiable", "needed_info"],
    "properties": {
        "assertion": {
            "type": "object",
            "required": ["expr_type", "target", "operator", "expected"],
            "properties": {
                "expr_type": {"type": "string", "enum": list(EXPR_TYPES)},
                "target": {"type": "string"},
                "operator": {"type": "string"},
                "expected": {},
                "timeout_ms": {"type": "integer"},
                "children": {"type": "array"},
            },
        },
        "explain": {"type": "string"},
        "verifiable": {"type": "boolean"},
        "needed_info": {"type": "array"},
    },
}

CONSTRAINTS = [
    "expr_type 只能取 element_exists / text_contains / state / count / color / combine。",
    "assertion 里的 target 必须能在给定屏幕元素或 OCR 文本里找到；找不到就把 verifiable 设为 false。",
    "不允许把「大概」「看起来像」写成断言；不确定就 verifiable=false 并写清缺什么信息。",
    "多条件只能用 and / or / not 组合，不得引入其他逻辑。",
]


def fingerprint(screen: Dict[str, Any]) -> str:
    if not isinstance(screen, dict):
        return ""
    els = screen.get("elements") or []
    if not isinstance(els, list):
        return ""

    def _pair(e: Dict[str, Any]) -> List[str]:
        if not isinstance(e, dict):
            return ["", ""]
        return [e.get("control_id") or "", e.get("name") or ""]

    key = json.dumps([_pair(e) for e in els],
                     ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def _target_known(target: str, screen: Dict[str, Any]) -> bool:
    t = str(target or "").strip().lower()
    if not t:
        return False
    for e in screen.get("elements") or []:
        for f in ("name", "control_id", "label"):
            if t == str(e.get(f) or "").strip().lower():
                return True
        if t and t in str(e.get("name") or "").lower():
            return True
    for b in screen.get("ocr_blocks") or []:
        if t and t in str(b.get("text") or "").lower():
            return True
    return False


def validate_assertion(assertion: Dict[str, Any], screen: Dict[str, Any]) -> List[str]:
    errs: List[str] = []
    if not isinstance(assertion, dict):
        return ["assertion 不是对象"]
    et = assertion.get("expr_type")
    if et not in EXPR_TYPES:
        errs.append(f"expr_type 非法：{et}")
        return errs
    op = assertion.get("operator")
    if op not in OPERATORS[et]:
        errs.append(f"{et} 不支持 operator={op}")
    target = str(assertion.get("target") or "")
    if et != "combine":
        if not target:
            errs.append("target 为空")
        elif not _target_known(target, screen):
            errs.append(f"target 在屏幕信息里找不到：{target}")
    exp = assertion.get("expected")
    if et == "count" and not isinstance(exp, (int, float)):
        errs.append("count 的 expected 必须是数字")
    if et == "color":
        if not isinstance(exp, str) or not exp.startswith("#"):
            errs.append("color 的 expected 必须是 #RRGGBB")
    if et == "combine":
        children = assertion.get("children") or []
        if not isinstance(children, list) or not children:
            errs.append("combine 需要 children")
        for i, c in enumerate(children if isinstance(children, list) else []):
            errs += [f"children[{i}] {e}" for e in validate_assertion(c, screen)]
    return errs


def normalize(text: str, screen: Dict[str, Any], assistant: Assistant,
              use_cache: bool = True) -> Dict[str, Any]:
    """返回 {status, assertion, explain, verifiable, needed_info, from_cache}。"""
    fp = screen.get("fingerprint") or fingerprint(screen)
    key = (str(text or "").strip(), fp)
    cache = getattr(assistant, "_cond_cache", None)
    if cache is None:
        cache = assistant._cond_cache = {"data": {}, "hits": 0, "miss": 0}
    if use_cache and key in cache["data"]:
        cache["hits"] += 1
        out = dict(cache["data"][key])
        out["from_cache"] = True
        return out

    ctx = {
        "screen": {
            "elements": (screen.get("elements") or [])[:80],
            "ocr_blocks": (screen.get("ocr_blocks") or [])[:40],
            "values": (screen.get("values") or {}),
        },
        "task": "把一句自然语言条件规范化成 ConditionAssertion",
    }
    req = Req(caller="condition", mode="structure", user_text=str(text),
              context_ref=ctx, output_schema=ASSERTION_SCHEMA,
              constraints=CONSTRAINTS, max_retry=1)
    resp = assistant.ask(req)

    if resp.status == "refuse":
        return {"status": "refuse", "assertion": {}, "explain": resp.content,
                "verifiable": False, "needed_info": [], "from_cache": False}
    if resp.status == "error":
        return {"status": "error", "assertion": {}, "explain": assistant.degrade("condition"),
                "verifiable": False, "needed_info": [], "from_cache": False}

    s = resp.structured
    assertion = s.get("assertion") or {}
    errs = validate_assertion(assertion, screen)
    if errs:
        return {"status": "error", "assertion": {}, "explain": "断言校验失败：" + "；".join(errs[:3]),
                "verifiable": False, "needed_info": errs, "from_cache": False}
    out = {
        "status": resp.status,
        "assertion": assertion,
        "explain": s.get("explain") or resp.content,
        "verifiable": bool(s.get("verifiable")) and resp.status != "clarify",
        "needed_info": s.get("needed_info") or [],
        "from_cache": False,
    }
    if out["verifiable"]:
        cache["data"][key] = {k: v for k, v in out.items() if k != "from_cache"}
        cache["miss"] += 1
        if len(cache["data"]) > 200:
            cache["data"].pop(next(iter(cache["data"])))
    return out


# ---------------------------------------------------------------- 规则判定
def _find_elements(name: str, screen: Dict[str, Any]) -> List[Dict[str, Any]]:
    t = str(name or "").strip().lower()
    out = []
    for e in screen.get("elements") or []:
        if t == str(e.get("name") or "").lower() or t == str(e.get("control_id") or "").lower():
            out.append(e)
        elif t and t in str(e.get("name") or "").lower():
            out.append(e)
    return out


def evaluate(assertion: Dict[str, Any], screen: Dict[str, Any]) -> Dict[str, Any]:
    """纯规则判定，模型不参与。返回 {verdict: pass|fail|unknown, reason, evidence}。"""
    if not isinstance(assertion, dict):
        return {"verdict": "unknown", "reason": "断言不是对象", "evidence": {}}
    et = assertion.get("expr_type")
    op = assertion.get("operator")
    target = str(assertion.get("target") or "")
    exp = assertion.get("expected")
    ev = {"target": target, "expr_type": et, "operator": op}
    if et not in EXPR_TYPES:
        return {"verdict": "unknown", "reason": f"未知表达式 {et}", "evidence": ev}
    if et != "combine" and op not in OPERATORS[et]:
        return {"verdict": "unknown", "reason": f"{et} 不支持 operator={op}", "evidence": ev}

    if et == "combine":
        children = assertion.get("children") or []
        vals = [evaluate(c, screen) for c in children]
        if any(v["verdict"] == "unknown" for v in vals) and op != "or":
            return {"verdict": "unknown", "reason": "子条件存在 unknown", "evidence": ev}
        if op == "and":
            ok = all(v["verdict"] == "pass" for v in vals)
            return {"verdict": "pass" if ok else "fail", "reason": "and 组合", "evidence": ev}
        if op == "or":
            ok = any(v["verdict"] == "pass" for v in vals)
            if not ok and any(v["verdict"] == "unknown" for v in vals):
                return {"verdict": "unknown", "reason": "or 组合存在 unknown", "evidence": ev}
            return {"verdict": "pass" if ok else "fail", "reason": "or 组合", "evidence": ev}
        if op == "not" and vals:
            v = vals[0]["verdict"]
            return {"verdict": {"pass": "fail", "fail": "pass"}.get(v, "unknown"),
                    "reason": "not 组合", "evidence": ev}
        return {"verdict": "unknown", "reason": "combine 结构不完整", "evidence": ev}

    els = _find_elements(target, screen)
    if et == "element_exists":
        exists = bool(els)
        ok = exists if op == "exists" else not exists
        return {"verdict": "pass" if ok else "fail",
                "reason": f"找到 {len(els)} 个匹配元素", "evidence": {**ev, "count": len(els)}}

    if et == "text_contains":
        needle = str(exp or "")
        hay = " ".join(str(b.get("text") or "") for b in screen.get("ocr_blocks") or [])
        found = needle in hay
        if not hay.strip():
            return {"verdict": "unknown", "reason": "OCR 文本为空，无法判断", "evidence": ev}
        ok = found if op == "contains" else not found
        return {"verdict": "pass" if ok else "fail",
                "reason": f"OCR {'包含' if found else '不含'}「{needle}」", "evidence": ev}

    if et == "state":
        if not els:
            return {"verdict": "unknown", "reason": "元素不在当前界面", "evidence": ev}
        e = els[0]
        key = target_field(assertion)
        val = e.get(key)
        if key == "value" and val is None:
            return {"verdict": "unknown", "reason": "控件无 value 值", "evidence": ev}
        if op in ("truthy", "falsy"):
            truthy = bool(val)
            ok = truthy if op == "truthy" else not truthy
        elif op == "equals":
            ok = _loose_eq(val, exp)
        else:
            ok = not _loose_eq(val, exp)
        return {"verdict": "pass" if ok else "fail",
                "reason": f"{key}={val!r} 与 {exp!r}", "evidence": {**ev, "value": val}}

    if et == "count":
        if not isinstance(exp, (int, float)):
            return {"verdict": "unknown", "reason": "expected 不是数字", "evidence": ev}
        n = len(els)
        cmp = {"eq": n == exp, "gt": n > exp, "gte": n >= exp, "lt": n < exp, "lte": n <= exp}[op]
        return {"verdict": "pass" if cmp else "fail",
                "reason": f"匹配数量 {n} {op} {exp}", "evidence": {**ev, "count": n}}

    if et == "color":
        colors = screen.get("colors") or {}
        got = colors.get(target)
        if not got:
            return {"verdict": "unknown", "reason": "未采样到该区域颜色", "evidence": ev}
        ok = str(got).lower() == str(exp).lower()
        if op == "not_equals":
            ok = not ok
        return {"verdict": "pass" if ok else "fail",
                "reason": f"实际颜色 {got}，期望 {exp}", "evidence": {**ev, "color": got}}

    return {"verdict": "unknown", "reason": f"未知表达式 {et}", "evidence": ev}


def target_field(assertion: Dict[str, Any]) -> str:
    if not isinstance(assertion, dict):
        return "value"
    return str((assertion.get("field") or "value"))


def _loose_eq(a: Any, b: Any) -> bool:
    if a is None:
        return False
    if isinstance(b, bool):
        return bool(a) == b
    return str(a).strip().lower() == str(b).strip().lower()


class ConditionService:
    """给流程引擎用：normalize + 判定 + 缓存 + 三态。"""

    def __init__(self, assistant: Assistant):
        self.assistant = assistant
        self.last: Dict[str, Any] = {}

    def check(self, text: str, screen: Dict[str, Any]) -> Dict[str, Any]:
        norm = normalize(text, screen, self.assistant)
        if norm["status"] in ("refuse", "error"):
            self.last = {"matched": None, "verdict": "unknown", "reason": norm["explain"],
                         "assertion": {}, "from_cache": norm.get("from_cache", False)}
            return self.last
        if not norm.get("verifiable"):
            reason = "缺少信息：" + "；".join(str(x) for x in norm.get("needed_info") or []) \
                     if norm.get("needed_info") else "条件不可验证"
            self.last = {"matched": None, "verdict": "unknown", "reason": reason,
                         "assertion": norm["assertion"], "from_cache": norm.get("from_cache", False)}
            return self.last
        ev = evaluate(norm["assertion"], screen)
        self.last = {"matched": ev["verdict"] == "pass", "verdict": ev["verdict"],
                     "reason": ev["reason"], "evidence": ev["evidence"],
                     "assertion": norm["assertion"], "from_cache": norm.get("from_cache", False)}
        return self.last
