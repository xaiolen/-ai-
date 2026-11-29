# -*- coding: utf-8 -*-
"""集成点一 · 任务规划（调用方 M2-06）。

一句模糊任务 → 可导入画布的步骤草案；信息不够就反问，不编变量、不造步骤。
草案只进「草案区」，用户点确认才落正式流程。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from .assistant import Assistant, Req, is_risky_step
from .ops import OP_MAP, OPS

FUZZY_WORDS = ("帮我", "查一下", "查下", "处理", "批量", "如果", "每天", "定时", "自动", "整理", "导出")
VAR_RE = re.compile(r"\{\{\s*([A-Za-z0-9_\u4e00-\u9fa5]+)\s*\}\}")

STEP_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["step_type", "params", "depends_on", "purpose"],
    "properties": {
        "step_type": {"type": "string"},
        "params": {"type": "object"},
        "depends_on": {"type": "array", "items": {"type": "integer"}},
        "purpose": {"type": "string"},
    },
}

PLAN_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["steps", "variables", "missing_info", "clarification", "summary"],
    "properties": {
        "steps": {"type": "array", "items": STEP_SCHEMA, "maxItems": 50},
        "variables": {"type": "array"},
        "missing_info": {"type": "array"},
        "clarification": {"type": "array"},
        "summary": {"type": "string"},
    },
}

CONSTRAINTS = [
    "只能使用「可用步骤清单」里列出的 step_type，不得创造新步骤。",
    "不得编造变量；变量只能来自给定变量清单，或列入 missing_info。",
    "缺少必要信息（年份、目标系统、输出位置等）时必须列入 clarification 并提出问题。",
    "只输出计划，不输出执行动作，不假设任务已完成。",
    "涉及资金、提交、对外发送的步骤，params 里必须带 need_confirm=true。",
    "【影刀参考】里的指令只用于理解标准操作语义，不得当作 step_type 使用。",
]


def needs_assistant(text: str, has_structured: bool = False) -> bool:
    t = (text or "").strip()
    if has_structured:
        return False
    if not t:
        return False
    if len(t) > 20:
        return True
    if any(w in t for w in FUZZY_WORDS):
        return True
    if VAR_RE.search(t):
        return True
    return False


def allowed_steps() -> List[str]:
    return [o["type"] for o in OPS]


def validate_plan(struct: Dict[str, Any], variables: List[str] | None = None) -> List[str]:
    errs: List[str] = []
    allowed = set(allowed_steps())
    vars_known = set(variables or []) | {str(v) for v in (struct.get("variables") or [])}
    missing = {str(v) for v in (struct.get("missing_info") or [])}
    steps = struct.get("steps") or []
    if not isinstance(steps, list):
        return ["steps 不是数组"]
    if len(steps) > 50:
        errs.append(f"步骤数 {len(steps)} 超过上限 50")
    for i, s in enumerate(steps):
        st = s.get("step_type")
        if st not in allowed:
            errs.append(f"第 {i+1} 步 step_type 不在可用清单：{st}")
        for dep in s.get("depends_on") or []:
            if not isinstance(dep, int) or dep < 1 or dep > len(steps):
                errs.append(f"第 {i+1} 步 depends_on={dep} 越界")
            elif dep >= i + 1:
                errs.append(f"第 {i+1} 步 depends_on={dep} 必须指向前置步骤")
        params = s.get("params") or {}
        for name in VAR_RE.findall(json.dumps(params, ensure_ascii=False)):
            if name not in vars_known and name not in missing:
                errs.append(f"第 {i+1} 步引用了不存在的变量 {{{{{name}}}}}")
        if is_risky_step(s) and not params.get("need_confirm"):
            params["need_confirm"] = True
    if not str(struct.get("summary") or "").strip():
        errs.append("summary 为空")
    return errs


class Planner:
    """澄清轮次上限 3；返回草案与状态，不直接改画布。"""

    MAX_ROUNDS = 3

    @staticmethod
    def _yingdao_ref(text: str) -> List[Dict[str, Any]]:
        """按用户原话召回影刀标准指令，作为语义参考（不可执行）。"""
        try:
            from . import yingdao_lib
            rows = yingdao_lib.search(text or "")[:6]
            if not rows:
                return []
            return [{"id": b["id"], "name": b["name"], "category": b["category"],
                    "desc": (b.get("desc") or "")[:80]} for b in rows]
        except Exception:
            return []

    def __init__(self, assistant: Assistant):
        self.assistant = assistant
        self.rounds = 0

    def plan(self, text: str, screen: Dict[str, Any], variables: List[str] | None = None,
             clarifications: Optional[List[str]] = None) -> Dict[str, Any]:
        if not self.assistant.available:
            return {"status": "error", "message": self.assistant.degrade("planner"),
                    "steps": [], "clarification": [], "rounds": self.rounds}
        vars_list = list(variables or [])
        user_text = text
        if clarifications:
            user_text = text + "\n补充信息：" + "；".join(clarifications)

        ctx = {
            "catalog_id": "ops",
            "available_steps": [{"type": o["type"], "name": o["name"], "fields": [f["key"] for f in o.get("fields", [])]}
                                for o in OPS],
            "variables": vars_list,
            "screen": {"elements": (screen.get("elements") or [])[:40],
                       "ocr_blocks": (screen.get("ocr_blocks") or [])[:20]},
            "影刀参考": self._yingdao_ref(text),
        }
        req = Req(caller="planner", mode="structure", user_text=user_text,
                  context_ref=ctx, output_schema=PLAN_SCHEMA, constraints=CONSTRAINTS)
        resp = self.assistant.ask(req)
        self.rounds += 1

        if resp.status == "refuse":
            return {"status": "refuse", "message": resp.content, "steps": [],
                    "clarification": [], "rounds": self.rounds}
        if resp.status == "error":
            return {"status": "error", "message": self.assistant.degrade("planner"),
                    "steps": [], "clarification": [], "rounds": self.rounds}

        struct = resp.structured
        errs = validate_plan(struct, vars_list)
        if errs and resp.status != "clarify":
            return {"status": "error", "message": "草案校验失败：" + "；".join(errs[:3]) +
                                                   "（已降级，请手动编排）",
                    "steps": [], "clarification": [], "rounds": self.rounds, "errors": errs}

        clar = [str(x) for x in (struct.get("clarification") or [])]
        if resp.status == "clarify" or clar:
            if self.rounds >= self.MAX_ROUNDS:
                return {"status": "error",
                        "message": f"澄清 {self.MAX_ROUNDS} 轮仍不明确，建议改用手动编排。",
                        "steps": [], "clarification": clar, "rounds": self.rounds}
            return {"status": "clarify", "message": resp.content or "还需要补充信息",
                    "steps": [], "clarification": clar[:3], "rounds": self.rounds,
                    "variables": struct.get("variables") or [],
                    "missing_info": struct.get("missing_info") or []}

        steps = [self._clean_step(s) for s in struct.get("steps") or []]
        return {"status": "ok", "message": resp.content or struct.get("summary") or "",
                "summary": struct.get("summary") or "", "steps": steps,
                "variables": struct.get("variables") or [],
                "clarification": [], "rounds": self.rounds,
                "draft": True, "confidence": resp.confidence}

    @staticmethod
    def _clean_step(s: Dict[str, Any]) -> Dict[str, Any]:
        op = OP_MAP.get(s.get("step_type"), {})
        params = dict(s.get("params") or {})
        for f in op.get("fields", []):
            params.setdefault(f["key"], f.get("default", ""))
        if is_risky_step(s):
            params["need_confirm"] = True
        for f in op.get("fields", []):
            if f.get("key") == "need_confirm":
                params["need_confirm"] = True if params.get("need_confirm") else f.get("default", False)
        return {"type": s.get("step_type"), "name": op.get("name", s.get("step_type")),
                "params": params, "depends_on": s.get("depends_on") or [],
                "purpose": s.get("purpose") or "", "draft": True}

    def plan_from_screen_text(self, text: str) -> str:
        return "补充信息：" if text else ""
