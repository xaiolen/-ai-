# -*- coding: utf-8 -*-
"""集成点六 · 独立侧边栏对话。

问答 / 生成 / 改流程 / 解释 四种模式；建议动作一律过 M2-07 决策 + M2-08 确认闸门，
助手的建议永远不能绕过这两道闸。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from .assistant import Assistant, Req, validate
from . import board_commands

SIDEBAR_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": [],
    "properties": {
        "suggested_actions": {"type": "array"},
        "clarification": {"type": "array"},
        "refs": {"type": "array"},
    },
}

CONSTRAINTS = [
    "不能自行直接执行、不能操作屏幕；可以建议软件板块指令，但必须由用户确认后执行。",
    "软件板块负责操作步骤；AI 负责陪跑、答疑、故障处理，并给出板块指令建议。",
    "不主动去 1688 或供应商搜品；只整理 FastMoss、TikTok Shop、平台 CSV 等第三方商品数据。",
    "建议动作只能是画布上真实存在的步骤类型。",
    "生成测试数据时必须符合字段类型与长度，不得包含真实隐私数据。",
]

MODE_RULES = (
    ("qa", ("是什么", "为什么", "怎么了", "现在", "哪", "什么是", "怎么用", "？?", "?")),
    ("generate", ("生成", "写一段", "造几条", "帮我编", "造点", "示例数据")),
    ("rewrite", ("改成", "换成", "加一步", "删掉", "删除", "调整顺序", "改一下")),
    ("explain", ("解释一下", "说明", "讲一下", "什么意思")),
)

PRIVACY = (
    (r"\b1[3-9]\d{9}\b", "手机号"),
    (r"\b\d{17}[\dXx]\b", "身份证"),
    (r"\b\d{16,19}\b", "银行卡"),
)

# 动作类型 → 画布上的真实指令。这里只做映射，不执行；执行还要过 Gate + 用户点击。
STEP_MAP = {
    "click": ("click_text", ("text",)),
    "type": ("type_text", ("text",)),
    "key": ("press_key", ("key",)),
    "hotkey": ("hotkey", ("keys",)),
    "scroll": ("scroll", ("amount",)),
    "drag": ("drag", ("x1", "y1", "x2", "y2")),
    "wait": ("wait", ("seconds",)),
}
STEP_MAP.update(board_commands.STEP_MAP)

RISKY_WORDS = ("支付", "付款", "下单", "提交订单", "金额", "转账", "退款", "提交", "发送", "删除")

# 整段长代码 / 网页 / 动画文件生成特征词；本地 3B 写不出完整可用长代码，前置给边界说明。
_CODE_CREATION_WORDS = (
    "html", "svg", "css", "javascript", "代码", "网页文件", "网站", "动画",
    "前端", "脚本", "程序", "xml", "动画效果", "代码块", "小程序",
)
_SCREEN_ACTION_WORDS = (
    "打开", "点击", "双击", "右键", "输入", "发送", "发给", "搜索", "搜一下", "查一下",
    "帮我查", "查查", "查询", "下载", "安装", "卸载", "截图", "登录", "进入", "滚动",
    "拖动", "复制", "粘贴", "删除", "关闭窗口", "切换窗口", "打开文件", "资料", "新闻",
    "最新", "热榜", "榜单", "热搜",
)

CODE_CREATION_LOCAL_HINT = (
    "这类整段 HTML/SVG/代码/动画文件需要长代码生成能力，本机搭载的 3B 本地模型"
    "写不出完整可用的长代码（容易中途截断或重复），所以没有把它送进模型生成。\n"
    "你可以：1) 在设置页切换到云端强模型档位并填好 API Key；"
    "2) 把需求拆成简短的操作或问答，我先帮你规划步骤；"
    "3) 长代码文件建议在外部强模型里生成后，再把成品发到本机使用。"
)


def is_code_creation(text: str) -> bool:
    low = str(text or "").lower()
    if not any(w in low for w in _CODE_CREATION_WORDS):
        return False
    # 同时是真实屏幕操作（打开网页 / 点击 / 发送…）时，不按纯生成处理。
    return not any(w in str(text or "") for w in _SCREEN_ACTION_WORDS)


def action_to_step(action: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """把建议动作翻译成一条可执行指令；缺参数或类型不支持返回 None。"""
    kind = str(action.get("action") or "")
    if kind in ("done", "ask"):
        return None
    if kind not in STEP_MAP:
        return None
    step_type, _fields = STEP_MAP[kind]
    target = str(action.get("target") or action.get("text") or action.get("value") or "").strip()
    params: Dict[str, Any] = {}

    if kind == "click":
        if action.get("x") is not None and action.get("y") is not None:
            step_type = "click_at"
            params = {"x": str(action.get("x")), "y": str(action.get("y"))}
        elif target:
            params = {"text": target}
        else:
            return None
    elif kind == "type":
        if not target:
            return None
        params = {"text": target}
    elif kind == "key":
        params = {"key": str(action.get("key") or target or "enter").strip().lower()}
    elif kind == "hotkey":
        if not target:
            return None
        params = {"keys": target.lower()}
    elif kind == "scroll":
        try:
            amount = int(action.get("amount") or -600)
        except Exception:
            amount = -600
        params = {"amount": str(amount)}
    elif kind == "drag":
        keys = ("x1", "y1", "x2", "y2")
        if any(action.get(k) is None or str(action.get(k)).strip() == "" for k in keys):
            return None
        params = {k: str(action.get(k)) for k in keys}
    elif kind == "wait":
        params = {"seconds": str(action.get("seconds") or 2)}
    elif kind in board_commands.STEP_MAP:
        src = action.get("params") if isinstance(action.get("params"), dict) else {}
        for f in _fields:
            if action.get(f) not in (None, ""):
                params[f] = action[f]
            elif src.get(f) not in (None, ""):
                params[f] = src[f]
        if not params:
            return None
        if kind == "browser_open" and not params.get("url"):
            return None
        if kind == "browser_click" and not any(params.get(k) for k in
                                               ("selector_ref", "selector", "text")):
            return None
        if kind == "browser_input" and not params.get("value"):
            return None
        if kind == "fastmoss_search" and not params.get("keywords"):
            return None
        if kind == "product_clean" and not (params.get("source") or params.get("csv")):
            params["source"] = "products"

    return {"type": step_type, "params": params,
            "name": str(action.get("title") or action.get("action"))}


def is_risky_action(action: Dict[str, Any]) -> bool:
    blob = " ".join(str(action.get(k) or "") for k in ("title", "target", "text", "value"))
    return any(w in blob for w in RISKY_WORDS)


def detect_mode(text: str, manual: str = "") -> str:
    if manual and manual in ("chat", "qa", "generate", "rewrite", "explain"):
        return manual
    t = str(text or "")
    for mode, kws in MODE_RULES:
        if any(k in t for k in kws):
            return mode
    return "chat"


def build_context(running: str, node: str, last_results: List[Dict[str, Any]],
                  screen: Dict[str, Any], variables: List[str], flow_name: str = "") -> Dict[str, Any]:
    return {
        "flow": {"name": flow_name or "主流程.flow", "state": running, "current_node": node},
        "recent": [{"name": r.get("name"), "ok": r.get("ok"), "msg": str(r.get("message") or "")[:60]}
                   for r in (last_results or [])[-3:]],
        "screen": {"elements": [e.get("name") for e in (screen.get("elements") or [])[:20]],
                   "ocr_blocks": [b.get("text") for b in (screen.get("ocr_blocks") or [])[:12]]},
        "variables": variables or [],
        "board_commands": board_commands.prompt_context(),
    }


def compress_history(history: List[Dict[str, str]], budget_chars: int = 6000) -> Dict[str, Any]:
    """保留最近 10 轮原文，更早压成一段摘要；仍超预算就拒绝发送。"""
    hist = history or []
    recent = hist[-20:]
    old = hist[:-20]
    summary = ""
    if old:
        names = []
        for m in old:
            t = str(m.get("content") or "")
            names.append(t[:40])
        summary = "早期对话摘要：" + " / ".join(names[-6:])
    size = sum(len(str(m.get("content") or "")) for m in recent) + len(summary)
    compressed = bool(old)
    if size > budget_chars:
        return {"ok": False, "message": "上下文超预算，请清除对话后重试", "history": recent[-10:],
                "summary": summary, "compressed": compressed}
    return {"ok": True, "history": recent, "summary": summary, "compressed": compressed,
            "message": "早期对话已压缩，关键信息已保留" if compressed else ""}


def check_generated(text: str, gen_schema: Dict[str, Any] | None = None,
                    payload: Any = None) -> Dict[str, Any]:
    hits = []
    for pat, label in PRIVACY:
        if re.search(pat, str(text or "")):
            hits.append(label)
    if payload is not None and gen_schema:
        errs = validate(gen_schema, payload)
        if errs:
            return {"ok": False, "reason": "结构不符合字段 schema：" + "；".join(errs[:3])}
    if hits:
        return {"ok": False, "reason": "生成内容包含疑似真实隐私数据：" + "、".join(hits)}
    return {"ok": True, "reason": "", "mark": "AI 生成，请核对", "auto_write": False}


class Gate:
    """M2-07 决策 + M2-08 确认。助手的按钮只负责提出，不负责执行。"""

    ALLOWED = ("click", "type", "key", "hotkey", "scroll", "drag", "wait", "done", "ask",
               "browser_open", "browser_click", "browser_input", "browser_wait",
               "browser_screenshot", "browser_products", "fastmoss_search", "product_clean")

    def propose(self, suggestion: Dict[str, Any]) -> Dict[str, Any]:
        """展示给用户，点击前不执行任何动作。"""
        return {"ask": f"助手建议执行：{suggestion.get('title') or suggestion.get('action')}，是否允许？",
                "action": suggestion, "executed": False}

    def decide(self, action: Dict[str, Any], confirmed: bool, risky: bool = False) -> Dict[str, Any]:
        if not confirmed:
            return {"ok": False, "status": "cancelled", "message": "已取消"}
        kind = str(action.get("action") or "")
        if kind not in self.ALLOWED:
            return {"ok": False, "status": "rejected", "message": f"动作不在决策白名单：{kind}"}
        if risky:
            return {"ok": False, "status": "need_confirm",
                    "message": "涉及资金/提交/发送，需要二次确认"}
        return {"ok": True, "status": "formal_action", "action": action,
                "engine": "M2-08"}


class Sidebar:
    def __init__(self, assistant: Assistant, gate: Gate | None = None):
        self.assistant = assistant
        self.gate = gate or Gate()

    def ask(self, text: str, ctx: Dict[str, Any], history: List[Dict[str, str]] | None = None,
            manual_mode: str = "") -> Dict[str, Any]:
        mode = detect_mode(text, manual_mode)
        comp = compress_history(history or [])
        if not comp["ok"]:
            return {"status": "error", "message": comp["message"], "mode": mode}
        if not self.assistant.available:
            return {"status": "error", "message": self.assistant.degrade("sidebar"), "mode": mode}

        # 本地小模型写不了整段长代码 / 网页 / 动画，前置给能力边界说明，不调模型，
        # 避免空返回或半截代码被当成有效回答。云端强模型（model_call 注入）不在此列。
        if self.assistant.model_call is None and is_code_creation(text):
            return {"status": "error", "mode": mode, "message": CODE_CREATION_LOCAL_HINT,
                    "refs": [], "suggestions": [], "compressed": comp["compressed"]}

        # 闲聊 / 答疑 / 解释 / 本地生成 / 改写走纯文本短提示词，不强制 JSON。
        # B8 的 3B 视觉模型被长 JSON schema 约束时容易复读，触发 Ollama 的
        # token repeat limit（接口 500）。本地小模型下生成/改写也不强制结构化信封，
        # 直接说人话更稳；只有云端强模型（model_call 注入）才走结构化决策链路。
        if mode in ("chat", "qa", "explain", "generate", "rewrite") and self.assistant.model_call is None:
            resp = self.assistant.chat_plain(
                text, history=comp["history"][-8:], context=ctx)
            return {"status": resp.status, "mode": mode, "message": resp.content,
                    "refs": [], "suggestions": [], "compressed": comp["compressed"]}

        req = Req(caller="sidebar", mode=mode, user_text=text,
                  context_ref={**ctx, "history_summary": comp["summary"],
                               "history": comp["history"][-8:]},
                  output_schema=SIDEBAR_SCHEMA, constraints=CONSTRAINTS)
        resp = self.assistant.ask(req)
        out = {"status": resp.status, "mode": mode, "message": resp.content,
               "refs": resp.structured.get("refs") if isinstance(resp.structured, dict) else [],
               "suggestions": [], "compressed": comp["compressed"]}
        if resp.status != "ok":
            return out
        sug = resp.structured.get("suggested_actions") or []
        out["suggestions"] = [s for s in sug if isinstance(s, dict) and s.get("action") in Gate.ALLOWED]
        return out
