# -*- coding: utf-8 -*-
"""集成点五 · 画布对话修改。

用户一句话 → intent + patch + 建议卡片 → 用户确认 → 改副本 → 静态校验 → 整体替换。
永远不在正式流程对象上直接改；每次修改前压栈，可撤销 20 次。
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any, Dict, List, Optional

from .assistant import Assistant, Req, is_risky_step
from .ops import OP_MAP

INTENTS = ("edit", "add", "delete", "reorder", "explain")
VAR_RE = re.compile(r"\{\{\s*([A-Za-z0-9_\u4e00-\u9fa5]+)\s*\}\}")

EDIT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["intent", "target_node_id", "patch", "confirmation_text", "risk", "explain"],
    "properties": {
        "intent": {"type": "string", "enum": list(INTENTS)},
        "target_node_id": {"type": "string"},
        "patch": {"type": "object"},
        "new_step_type": {"type": "string"},
        "confirmation_text": {"type": "string"},
        "risk": {"type": "string", "enum": ["low", "medium", "high"]},
        "explain": {"type": "string"},
        "missing": {"type": "array"},
    },
}

CONSTRAINTS = [
    "target_node_id 必须是流程摘要里真实存在的节点 ID；新增节点时留空并填 new_step_type。",
    "patch 只能包含目标节点允许修改的字段，不能改引擎配置、变量作用域、异常策略。",
    "涉及资金、提交、对外发送的节点，risk 必须标为 high。",
    "用户指令有歧义（如「第二步」但流程只有一步）时返回 clarify 并列出可选节点。",
]


def summarize(wf_dict: Dict[str, Any]) -> Dict[str, Any]:
    steps = wf_dict.get("steps") or []
    nodes = []
    for i, s in enumerate(steps):
        params = s.get("params") or {}
        brief = {k: (str(v)[:50]) for k, v in params.items()}
        nodes.append({"node_id": s.get("id") or f"n{i+1}", "index": i + 1,
                      "type": s.get("type"), "name": s.get("name") or s.get("type"),
                      "params": brief})
    return {"flow_id": wf_dict.get("name") or "flow", "nodes": nodes,
            "variables": sorted({v for s in steps for v in VAR_RE.findall(json.dumps(s.get("params") or {}, ensure_ascii=False))})}


def _allowed_fields(node_type: str) -> List[str]:
    op = OP_MAP.get(node_type, {})
    keys = [f["key"] for f in op.get("fields", [])]
    return keys + ["need_confirm", "enabled"]


def validate_suggestion(s: Dict[str, Any], snapshot: Dict[str, Any]) -> List[str]:
    errs: List[str] = []
    intent = s.get("intent")
    if intent not in INTENTS:
        return [f"intent 非法：{intent}"]
    nodes = {n["node_id"]: n for n in snapshot.get("nodes") or []}
    tid = str(s.get("target_node_id") or "")
    if intent != "add":
        if not tid:
            errs.append("target_node_id 为空")
        elif tid not in nodes:
            errs.append(f"节点不存在：{tid}")
    if intent == "add":
        nst = str(s.get("new_step_type") or "")
        if nst not in OP_MAP:
            errs.append(f"new_step_type 不在可用清单：{nst}")
    patch = s.get("patch") or {}
    if not isinstance(patch, dict):
        errs.append("patch 不是对象")
        patch = {}
    if intent == "edit" and tid in nodes:
        allowed = set(_allowed_fields(nodes[tid]["type"]))
        for k, v in patch.items():
            if k not in allowed:
                errs.append(f"字段 {k} 不属于 {nodes[tid]['type']} 可改范围")
            for var in VAR_RE.findall(str(v)):
                if var not in (snapshot.get("variables") or []):
                    errs.append(f"变量 {{{{{var}}}}} 未定义")
    if str(s.get("risk") or "").lower() not in ("low", "medium", "high"):
        errs.append("risk 缺失或非法")
    return errs


def _step_risky(step: Dict[str, Any]) -> bool:
    return is_risky_step({"step_type": step.get("type"), "params": step.get("params") or {}})


def apply_patch(wf_dict: Dict[str, Any], intent: str, target: str, patch: Dict[str, Any],
                new_step_type: str = "") -> Dict[str, Any]:
    """在副本上改，返回新流程 dict；失败抛 ValueError。"""
    out = copy.deepcopy(wf_dict)
    steps: List[Dict[str, Any]] = out.setdefault("steps", [])
    idx = next((i for i, s in enumerate(steps) if str(s.get("id")) == target), -1)

    if intent == "edit":
        if idx < 0:
            raise ValueError("目标节点不存在")
        steps[idx].setdefault("params", {}).update(patch or {})
        if patch.get("need_confirm"):
            steps[idx].setdefault("params", {})["need_confirm"] = True
    elif intent == "add":
        op = OP_MAP.get(new_step_type)
        if not op:
            raise ValueError("新增步骤类型不存在")
        params = {f["key"]: f.get("default", "") for f in op.get("fields", [])}
        params.update(patch or {})
        import uuid
        steps.append({"id": uuid.uuid4().hex[:10], "type": new_step_type,
                      "name": op["name"], "params": params, "enabled": True})
    elif intent == "delete":
        if idx < 0:
            raise ValueError("目标节点不存在")
        steps.pop(idx)
    elif intent == "reorder":
        if idx < 0:
            raise ValueError("目标节点不存在")
        to = int(patch.get("to_index", 0))
        if to < 0 or to >= len(steps):
            raise ValueError("目标位置越界")
        steps.insert(to, steps.pop(idx))
    else:
        raise ValueError("explain 不修改流程")
    return out


def static_check(wf_dict: Dict[str, Any]) -> List[str]:
    errs: List[str] = []
    steps = wf_dict.get("steps") or []
    if not steps:
        errs.append("流程至少需要 1 步")
    for i, s in enumerate(steps):
        if s.get("type") not in OP_MAP:
            errs.append(f"第 {i+1} 步类型非法：{s.get('type')}")
        params = s.get("params") or {}
        op = OP_MAP.get(s.get("type") or "", {})
        for f in op.get("fields", []):
            if f.get("required") and not str(params.get(f["key"], "")).strip():
                errs.append(f"第 {i+1} 步缺少必填参数 {f['key']}")
    return errs


def build_card(s: Dict[str, Any], snapshot: Dict[str, Any]) -> Dict[str, Any]:
    nodes = {n["node_id"]: n for n in snapshot.get("nodes") or []}
    tid = str(s.get("target_node_id") or "")
    before = nodes.get(tid, {})
    patch = s.get("patch") or {}
    after = dict(before)
    if before:
        merged = dict(before.get("params") or {})
        merged.update({k: str(v)[:50] for k, v in patch.items()})
        after = {**before, "params": merged}
    risk = str(s.get("risk") or "low")
    if before and _step_risky({"type": before.get("type"), "params": before.get("params") or {}}):
        risk = "high"
    idx = before.get("index", 0)
    impacted = max(0, len(snapshot.get("nodes") or []) - idx) if idx else 0
    return {
        "intent": s.get("intent"),
        "before": before,
        "after": after,
        "impact": {"later_nodes": impacted, "variables": snapshot.get("variables") or []},
        "risk": risk,
        "confirmation_text": s.get("confirmation_text") or "确认修改这条流程吗？",
        "explain": s.get("explain") or "",
        "target_node_id": tid,
        "patch": patch,
        "new_step_type": s.get("new_step_type"),
    }


class CanvasEditor:
    MAX_UNDO = 20

    def __init__(self, assistant: Assistant, undo_stack: Optional[List[Dict]] = None):
        self.assistant = assistant
        self.undo_stack: List[Dict[str, Any]] = undo_stack if undo_stack is not None else []

    def suggest(self, text: str, wf_dict: Dict[str, Any]) -> Dict[str, Any]:
        snap = summarize(wf_dict)
        if not self.assistant.available:
            return {"status": "error", "message": self.assistant.degrade("canvas")}
        req = Req(caller="canvas", mode="rewrite", user_text=text,
                  context_ref={"flow_id": snap["flow_id"], "flow_snapshot": snap},
                  output_schema=EDIT_SCHEMA, constraints=CONSTRAINTS)
        resp = self.assistant.ask(req)
        if resp.status == "refuse":
            return {"status": "refuse", "message": resp.content}
        if resp.status == "clarify":
            return {"status": "clarify", "message": resp.content,
                    "clarification": resp.structured.get("clarification") or []}
        if resp.status == "error":
            return {"status": "error", "message": self.assistant.degrade("canvas")}

        s = resp.structured
        errs = validate_suggestion(s, snap)
        if errs:
            return {"status": "error", "message": "无法理解这条修改指令，请手动编辑节点。",
                    "errors": errs}
        if s.get("intent") == "explain":
            return {"status": "ok", "intent": "explain", "message": resp.content,
                    "card": None}
        card = build_card(s, snap)
        return {"status": "ok", "intent": s.get("intent"), "message": resp.content,
                "card": card, "raw": s}

    def confirm(self, suggestion: Dict[str, Any], wf_dict: Dict[str, Any],
                variables: Optional[List[str]] = None) -> Dict[str, Any]:
        s = suggestion.get("raw") or {}
        intent = s.get("intent") or suggestion.get("intent")
        if intent == "explain":
            return {"ok": True, "wf": wf_dict, "message": "仅解释，未修改"}
        try:
            new_wf = apply_patch(wf_dict, intent, str(s.get("target_node_id") or ""),
                                 s.get("patch") or {}, str(s.get("new_step_type") or ""))
        except ValueError as e:
            return {"ok": False, "wf": wf_dict, "message": str(e)}
        errs = static_check(new_wf)
        if errs:
            return {"ok": False, "wf": wf_dict, "message": "静态校验失败：" + "；".join(errs[:3]),
                    "errors": errs}
        self.undo_stack.append(copy.deepcopy(wf_dict))
        self.undo_stack = self.undo_stack[-self.MAX_UNDO:]
        return {"ok": True, "wf": new_wf, "message": "已应用修改"}

    def undo(self) -> Optional[Dict[str, Any]]:
        if not self.undo_stack:
            return None
        return self.undo_stack.pop()
