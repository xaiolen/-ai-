# -*- coding: utf-8 -*-
"""集成点四 · 异常处理（调用方 M2-09 / M2-10）。

失败现场 → 人话诊断 + 白名单恢复建议；建议永不代替人做不可逆决定。
"""
from __future__ import annotations

from typing import Any, Dict, List

from .assistant import Assistant, Req, is_risky_step, scrub

ACTIONS = ("retry", "re_locate", "rollback", "human")
ACTION_LABELS = {"retry": "重试本步", "re_locate": "重新定位", "rollback": "回滚", "human": "转人工"}
CAUSES = ("定位失败", "控件不可用", "权限不足", "数据不符", "超时", "应用崩溃", "额度不足")

RECOVERY_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["diagnosis", "root_cause_candidates", "suggested_actions", "need_human", "user_message"],
    "properties": {
        "diagnosis": {"type": "string"},
        "root_cause_candidates": {"type": "array"},
        "suggested_actions": {"type": "array"},
        "need_human": {"type": "boolean"},
        "user_message": {"type": "string"},
    },
}

CONSTRAINTS = [
    "诊断只能基于给定现场证据，不得臆测未提供的信息。",
    "原因候选必须归类为：定位失败 / 控件不可用 / 权限不足 / 数据不符 / 超时 / 应用崩溃 / 额度不足 七类之一。",
    "suggested_actions 只能取 retry / re_locate / rollback / human。",
    "只要存在任何不确定性，need_human 必须为 true。",
    "不得建议绕过权限、绕过验证码或修改系统安全设置。",
]


def should_call(status: str, recovery_suggestion: str = "retry") -> bool:
    if status == "pass":
        return False
    if status == "fail" and recovery_suggestion in ("retry", "re_locate"):
        return False
    return status in ("fail", "unknown", "stopped")


def collect(step_id: str, name: str, action: Dict[str, Any], result: Dict[str, Any],
            diff: str = "", recent: List[Dict[str, Any]] | None = None,
            subgoal: str = "") -> Dict[str, Any]:
    """打包失败现场；密码 / 验证码 / 证件 / 卡号 / token 在这里就被替换掉。"""
    scene = {
        "step": {"step_id": step_id, "name": name},
        "action": scrub(action or {}),
        "result": {"status": result.get("status"), "diff": diff,
                   "error_code": result.get("error_code") or result.get("message")},
        "recent": [{"name": r.get("name"), "status": r.get("status")} for r in (recent or [])[-3:]],
        "subgoal": subgoal,
    }
    return scene


def validate_output(s: Dict[str, Any]) -> List[str]:
    errs: List[str] = []
    for a in s.get("suggested_actions") or []:
        if a not in ACTIONS:
            errs.append(f"动作不在白名单：{a}")
    for c in s.get("root_cause_candidates") or []:
        cause = c.get("cause") if isinstance(c, dict) else c
        if cause not in CAUSES:
            errs.append(f"原因分类不在六类：{cause}")
    if not isinstance(s.get("need_human"), bool):
        errs.append("need_human 必须是布尔")
    if not str(s.get("user_message") or "").strip():
        errs.append("user_message 为空")
    return errs


def ui_view(rec: Dict[str, Any], step_name: str = "", idx: int = 0) -> Dict[str, Any]:
    """把诊断结果变成界面卡片要用的纯数据（不依赖 Tk，便于单测）。"""
    lines: List[str] = []
    diagnosis = str(rec.get("diagnosis") or "").strip()
    message = str(rec.get("user_message") or "").strip()
    if diagnosis:
        lines.append(diagnosis)
    if message and message != diagnosis:
        lines.append(message)
    causes = []
    for c in rec.get("causes") or []:
        causes.append(str(c.get("cause") if isinstance(c, dict) else c))
    causes = [c for c in causes if c in CAUSES]
    if causes:
        lines.append("可能原因：" + "、".join(causes))
    actions = []
    for a in rec.get("actions") or []:
        if a in ACTION_LABELS:
            actions.append({"action": a, "label": ACTION_LABELS[a],
                            "risky": rec.get("risk") == "high"})
    if not actions:
        actions = [{"action": "human", "label": ACTION_LABELS["human"], "risky": True}]
    return {"title": f"第 {idx} 步失败：{step_name}" if idx else f"失败：{step_name}",
            "lines": lines, "actions": actions,
            "delay_ms": int(rec.get("confirm_delay_ms") or 2000),
            "need_human": bool(rec.get("need_human")), "auto_execute": False,
            "risk": rec.get("risk") or "normal"}


class Recovery:
    def __init__(self, assistant: Assistant):
        self.assistant = assistant

    def diagnose(self, scene: Dict[str, Any], step: Dict[str, Any] | None = None) -> Dict[str, Any]:
        if not self.assistant.available:
            return {"status": "error", "message": self.assistant.degrade("recovery"),
                    "actions": ["retry", "re_locate", "human"], "need_human": True}
        scene = scrub(scene)
        step = step or {}
        risky = is_risky_step(step) if step else False
        req = Req(caller="recovery", mode="explain",
                  user_text=f"第 {scene.get('step', {}).get('step_id', '?')} 步失败，请诊断原因并给出恢复建议",
                  context_ref={"evidence": scene}, output_schema=RECOVERY_SCHEMA,
                  constraints=CONSTRAINTS, need_confirm=risky)
        resp = self.assistant.ask(req)
        if resp.status == "refuse":
            return {"status": "refuse", "message": resp.content, "actions": ["human"], "need_human": True}
        if resp.status == "error":
            return {"status": "error", "message": self.assistant.degrade("recovery"),
                    "actions": ["retry", "re_locate", "human"], "need_human": True}

        s = resp.structured
        errs = validate_output(s)
        if errs:
            return {"status": "error", "message": "诊断结构不合规，已降级",
                    "actions": ["retry", "re_locate", "human"], "need_human": True, "errors": errs}

        need_human = bool(s.get("need_human")) or risky or resp.status == "clarify"
        actions = [a for a in (s.get("suggested_actions") or []) if a in ACTIONS]
        if risky:
            need_human = True
        # 即使 need_human=false 也先展示 2 秒，给用户取消窗口；绝不自动执行
        return {"status": "ok", "diagnosis": s.get("diagnosis") or "",
                "user_message": s.get("user_message") or resp.content,
                "causes": s.get("root_cause_candidates") or [],
                "actions": actions or ["human"], "need_human": need_human,
                "confirm_delay_ms": 2000, "auto_execute": False,
                "risk": "high" if risky else "normal"}
