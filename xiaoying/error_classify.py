# -*- coding: utf-8 -*-
"""采集 / 详情 / 云端调用的异常统一归类与人话提示。

把零散的堆栈、HTTP 码、站点文案归到固定几类：
- 登录失效、未授权、人机验证、限流、网络/超时、其它；
- 每类给一句界面可直接展示的人话 + 一条建议动作；
- 是否属于「不该重试」的致命原因复用 retry_policy 的判定，避免两套口径打架。

界面只展示 label/advice，原始堆栈收进日志与「看原文」，不把 traceback 甩给用户。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import retry_policy

# 类别 → 命中关键词（小写匹配）、人话标签、建议动作
_RULES: List[Dict[str, Any]] = [
    {
        "category": "login_expired",
        "keywords": ["登录失效", "未登录", "登录态过期", "登录已失效", "会话过期",
                     "请重新登录", "login expired", "session expired", "token expired"],
        "label": "登录已失效",
        "advice": "重新登录该平台账号后再采集",
    },
    {
        "category": "unauthorized",
        "keywords": ["未授权", "授权失败", "401", "403", "无权访问", "forbidden",
                     "unauthorized", "access denied"],
        "label": "未授权 / 无权访问",
        "advice": "检查账号权限或接口 Key 是否有效",
    },
    {
        "category": "captcha",
        "keywords": ["验证码", "滑块", "人机验证", "captcha", "风控", "安全验证",
                     "verify you are human", "challenge"],
        "label": "触发人机验证",
        "advice": "手动完成验证，或降低操作节奏后再试",
    },
    {
        "category": "rate_limit",
        "keywords": ["429", "限流", "请求过快", "too many", "rate limit", "被限",
                     "操作频繁", "稍后再试", "throttl"],
        "label": "请求被限流",
        "advice": "降低并发 / 等待站点冷却后再采",
    },
    {
        "category": "quota",
        "keywords": ["额度不足", "套餐到期", "次数用完", "余额不足", "配额耗尽",
                     "会员专享", "quota", "insufficient balance", "usage limit"],
        "label": "额度 / 套餐不足",
        "advice": "确认账号额度或套餐后再继续，不自动重试",
    },
    {
        "category": "network",
        "keywords": ["超时", "timeout", "timed out", "timed-out", "连接拒绝",
                     "connection refused", "network", "断网", "dns",
                     "reset by peer", "temporarily unavailable"],
        "label": "网络连接失败",
        "advice": "检查网络与目标站点是否可访问后重试",
    },
]

_OTHER = {
    "category": "other",
    "label": "采集失败",
    "advice": "查看日志原文，必要时人工复核",
}


def classify(reason: Any) -> Dict[str, Any]:
    """把异常文本归到固定类别。

    返回：{category, label, advice, fatal, raw}
    fatal=True 表示属于不该自动重试的原因（登录/授权/验证/限流/参数不全等）。
    """
    text = str(reason or "").lower()
    hit: Optional[Dict[str, Any]] = None
    for rule in _RULES:
        if any(kw.lower() in text for kw in rule["keywords"]):
            hit = rule
            break
    if hit is None:
        hit = _OTHER
    return {
        "category": hit["category"],
        "label": hit["label"],
        "advice": hit["advice"],
        "fatal": retry_policy.is_fatal_reason(reason),
        "raw": str(reason or ""),
    }


def humanize(reason: Any) -> str:
    """一行人话：标签 + 建议；不带原始堆栈。"""
    c = classify(reason)
    return f"{c['label']}：{c['advice']}"
