# -*- coding: utf-8 -*-
"""步骤风险分级、幂等键、敏感变量脱敏。"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, Optional

# 高风险：真金白银 / 不可逆 / 对外发送 / 删除覆盖
HIGH_WORDS = (
    "支付", "付款", "下单", "提交订单", "确认收货", "退款", "提现", "转账",
    "删除", "清空", "格式化", "卸载", "注销", "授权", "重置",
    "发送", "群发", "发布", "提交", "上传", "覆盖",
    "pay", "checkout", "place order", "submit", "delete", "remove", "format",
    "uninstall", "send", "publish", "transfer", "refund", "upload", "overwrite",
)
HIGH_BLOCK_PREFIXES = (
    "file.delete", "dir.delete", "database.execute", "database.delete",
    "http.request", "web_service.", "email.send", "workqueue.clear",
    "process.kill", "system.run_dos_command", "word.export", "excel.execute_macro",
)
# 硬黑名单：支付/资金/不可逆删除/提交订单，必须二次人工确认，流程参数不得绕过
HARD_WORDS = (
    "支付", "付款", "下单", "提交", "提交订单", "确认收货", "退款", "提现", "转账",
    "删除", "清空", "格式化", "卸载", "注销", "重置",
    "pay", "checkout", "place order", "submit", "delete", "format",
    "uninstall", "transfer", "refund",
)
# 这些参数不进幂等键，避免重试配置变化导致重复执行
_IGNORE_PARAMS = {"retries", "retry_delay", "stop_on_fail", "idem_key", "idem_scope",
                  "idem_seconds", "allow_high_risk", "confirm_high_risk", "debug"}


def _block(step: Any) -> str:
    try:
        if getattr(step, "type", "") == "yingdao_run":
            return str((getattr(step, "params", {}) or {}).get("block") or "")
    except Exception:
        return ""
    return ""


def _text(step: Any) -> str:
    try:
        return (str(getattr(step, "type", "")) + " " + str(getattr(step, "name", "")) + " " +
                json.dumps(getattr(step, "params", {}) or {}, ensure_ascii=False, default=str)).lower()
    except Exception:
        return ""


def risk_level(step: Any) -> str:
    block = _block(step).lower()
    if block.startswith(HIGH_BLOCK_PREFIXES):
        return "high"
    text = _text(step)
    for w in HIGH_WORDS:
        if w.lower() in text:
            return "high"
    return "normal"


def is_hard(step: Any) -> bool:
    """硬黑名单：即使全局关闭确认或步骤声明 allow_high_risk，也要二次确认。"""
    text = _text(step)
    if _block(step).lower().startswith(("file.delete", "dir.delete", "database.delete")):
        return True
    return any(w.lower() in text for w in HARD_WORDS)


def needs_confirm(step: Any, cfg: Optional[Dict[str, Any]] = None) -> bool:
    if risk_level(step) != "high":
        return False
    p = getattr(step, "params", {}) or {}
    # 关键：流程文件里的 allow_high_risk 不能绕过确认闸。
    # 硬黑名单（支付/删除/提交订单等）即使关闭全局确认也必须二次确认。
    if is_hard(step):
        return True
    if bool(p.get("confirm_high_risk")) is False:
        return False
    ec = (cfg or {}).get("execution") or {}
    return bool(ec.get("confirm_high_risk", True))


def canonical_params(params: Dict[str, Any]) -> str:
    clean = {k: v for k, v in (params or {}).items() if k not in _IGNORE_PARAMS}
    return json.dumps(clean, ensure_ascii=False, sort_keys=True, default=str)


def idem_key(step: Any, wf: Any, run_key: str = "", scope: str = "") -> str:
    p = getattr(step, "params", {}) or {}
    explicit = str(p.get("idem_key") or "").strip()
    if explicit:
        return "explicit:" + explicit
    scope = str(scope or p.get("idem_scope") or "").lower()
    if scope == "none":
        return ""
    high = risk_level(step) == "high"
    if not scope:
        scope = "run" if high else "none"
    if scope == "none":
        return ""
    wf_key = str(getattr(wf, "path", "") or getattr(wf, "name", "") or "")
    parts = [wf_key, str(getattr(step, "id", "")), str(getattr(step, "type", "")),
             _block(step), canonical_params(p)]
    if scope in ("run", "task"):
        parts.insert(0, str(run_key or wf_key))
    elif scope == "day":
        parts.insert(0, __import__("datetime").date.today().isoformat())
    raw = "|".join(parts).encode("utf-8")
    return "idem:" + hashlib.sha256(raw).hexdigest()[:32]


def idem_window(step: Any) -> int:
    p = getattr(step, "params", {}) or {}
    if p.get("idem_seconds") not in (None, ""):
        try:
            return max(0, int(float(p.get("idem_seconds"))))
        except Exception:
            pass
    return 300 if risk_level(step) == "high" else 0


_SECRET_RE = re.compile(r"(api[_-]?key|token|password|secret|cookie|authorization)", re.I)


def redact(obj: Any, depth: int = 0) -> Any:
    if depth > 5:
        return str(obj)[:200]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if _SECRET_RE.search(str(k)):
                out[k] = "***"
            else:
                out[k] = redact(v, depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact(v, depth + 1) for v in list(obj)[:200]]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return str(obj)[:500]


def summary(step: Any) -> str:
    return f"{getattr(step, 'display', lambda: getattr(step, 'name', ''))()} · {risk_level(step)}"
