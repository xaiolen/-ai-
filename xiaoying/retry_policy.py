# -*- coding: utf-8 -*-
"""失败重跑策略收口。

把分散在 retry.py / backoff.py / workflow 步骤里的重试次数、间隔、跳过条件
统一到一处：策略可按任务类型覆盖，能识别「不该重试」的失败原因（登录失效、
未授权、验证码、确认被拦、参数不全等），命中即直接失败，不再叠加退避放大。

口径约定：
- ``max_tries`` 指首次执行之外的额外重试次数，与 workflow 步骤 ``retries`` 一致；
- 策略只做判定与参数导出，真正的退避仍由 backoff.BackoffPolicy / retry.call_with_retry 执行；
- 纯本地、不联网，时间源可注入便于离线自检。
"""
from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

# 默认策略：额外重试 2 次，指数退避封顶 8s，带抖动
DEFAULTS: Dict[str, Any] = {
    "max_tries": 2,
    "base": 1.0,
    "factor": 2.0,
    "cap": 8.0,
    "jitter": 0.25,
    "alert_on_fail": True,
}

# 命中任意关键词即视为致命失败：不再退避重试（交给上层降级 / 人工 / 站点冷却）
FATAL_KEYWORDS = (
    "登录失效", "未登录", "登录态过期", "登录已失效", "会话过期",
    "未授权", "授权失败", "401", "403", "无权访问",
    "验证码", "captcha", "滑块",
    "额度不足", "套餐到期", "次数用完", "余额不足", "配额耗尽", "会员专享",
    "二次确认未通过", "未确认，已跳过", "已拦截", "硬黑名单",
    "参数不全", "参数缺失", "配置不全", "缺少商品标识",
)

# 各任务类型可在配置 ``retry.<task_type>`` 下覆盖默认值
_KNOWN_TASKS = ("selection", "detail", "export", "upload", "generic")


def _num(v: Any, default: float) -> float:
    try:
        if v is None or v == "":
            return default
        return float(v)
    except Exception:
        return default


def policy_for(task_type: str, cfg: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """按任务类型取合并后的重跑策略。

    合并顺序：DEFAULTS ← cfg.retry.default ← cfg.retry.<task_type>。
    缺字段时回落默认值，非法数值不污染默认。
    """
    cfg = cfg or {}
    retry_cfg = cfg.get("retry") if isinstance(cfg, Mapping) else None
    merged = dict(DEFAULTS)
    if isinstance(retry_cfg, Mapping):
        defaults = retry_cfg.get("default")
        if isinstance(defaults, Mapping):
            merged.update({k: v for k, v in defaults.items() if v is not None})
        specific = retry_cfg.get(task_type)
        if isinstance(specific, Mapping):
            merged.update({k: v for k, v in specific.items() if v is not None})

    # 数值字段做兜底清洗
    merged["max_tries"] = max(0, int(_num(merged.get("max_tries"), DEFAULTS["max_tries"])))
    merged["base"] = max(0.0, _num(merged.get("base"), DEFAULTS["base"]))
    merged["factor"] = max(1.0, _num(merged.get("factor"), DEFAULTS["factor"]))
    merged["cap"] = max(0.0, _num(merged.get("cap"), DEFAULTS["cap"]))
    merged["jitter"] = min(0.5, max(0.0, _num(merged.get("jitter"), DEFAULTS["jitter"])))
    merged["alert_on_fail"] = bool(merged.get("alert_on_fail", True))
    return merged


def is_fatal_reason(reason: Any) -> bool:
    """判断失败原因是否属于「不该重试」的类别。"""
    text = str(reason or "").lower()
    if not text:
        return False
    for kw in FATAL_KEYWORDS:
        if kw.lower() in text:
            return True
    return False


def should_retry(attempt: int, reason: Any, policy: Mapping[str, Any]) -> bool:
    """当前第 attempt 次失败后，是否还值得重试一次。

    attempt 从 1 开始；超过 ``max_tries`` 或命中致命原因即不再重试。
    """
    if is_fatal_reason(reason):
        return False
    if not isinstance(policy, Mapping):
        policy = DEFAULTS
    try:
        max_tries = int(policy.get("max_tries", DEFAULTS["max_tries"]))
    except (TypeError, ValueError):
        max_tries = DEFAULTS["max_tries"]
    return attempt < max_tries


def describe(policy: Mapping[str, Any]) -> str:
    """给日志 / 界面看的人话摘要。"""
    return (f"重试 {policy.get('max_tries', DEFAULTS['max_tries'])} 次，"
            f"基线间隔 {policy.get('base', DEFAULTS['base'])}s，封顶 "
            f"{policy.get('cap', DEFAULTS['cap'])}s")
