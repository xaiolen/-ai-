# -*- coding: utf-8 -*-
"""S12 风控退避：步骤级指数退避（封顶 + 抖动）+ 站点级冷却。

纯本地、不联网；时间源与随机源可注入，便于离线自检。

设计口径：
- 步骤重试间隔：base * factor^(attempt-1)，封顶 max_delay，再叠加对称抖动，
  避免多任务在同一时刻集体重试。
- 站点冷却：同一站点（域名/平台标识）连续失败达 strikes 次后进入冷却，
  冷却期内同站点步骤直接短路失败、不再重试；成功一次即清零计数。
- 流程级「连续失败/打转 → 重规划 → 中止」仍由 TaskStateMachine 负责，本模块不重复。
"""
from __future__ import annotations

import random
import time
from typing import Any, Dict, Optional
from urllib.parse import urlparse


def _num(v: Any, default: float) -> float:
    try:
        if v is None or v == "":
            return default
        return float(v)
    except Exception:
        return default


def site_key(step_type: str, params: Dict[str, Any]) -> str:
    """抽取站点标识：URL 取域名，其次 host/domain/site，再退到 platform/market/source。

    抽不到返回空串——空串不参与站点冷却（本地/桌面类步骤无站点概念）。
    """
    p = params if isinstance(params, dict) else {}
    for k in ("url", "host", "domain", "site"):
        v = str(p.get(k) or "").strip()
        if v:
            if "://" in v:
                try:
                    net = urlparse(v).netloc.lower()
                    if net:
                        return net
                except Exception:
                    pass
            return v.lower()
    for k in ("platform", "market", "source"):
        v = str(p.get(k) or "").strip().lower()
        if v:
            return v
    return ""


class BackoffPolicy:
    """指数退避：base * factor^(attempt-1)，封顶 max_delay，叠加对称抖动。"""

    def __init__(self, base_delay: float = 1.0, factor: float = 2.0,
                 max_delay: float = 30.0, jitter: float = 0.25, rng: Optional[random.Random] = None):
        self.base = max(0.0, _num(base_delay, 1.0))
        self.factor = max(1.0, _num(factor, 2.0))
        self.max_delay = max(0.0, _num(max_delay, 30.0))
        self.jitter = min(0.5, max(0.0, _num(jitter, 0.25)))
        self._rng = rng or random.Random()

    @classmethod
    def from_cfg(cls, cfg: Dict[str, Any], rng: Optional[random.Random] = None) -> "BackoffPolicy":
        rt = (cfg or {}).get("runtime") or {}
        return cls(
            base_delay=rt.get("retry_delay", 1.0),
            factor=rt.get("retry_backoff", 2.0),
            max_delay=rt.get("retry_max_delay", 30.0),
            jitter=rt.get("retry_jitter", 0.25),
            rng=rng,
        )

    def _with_base(self, base: float) -> "BackoffPolicy":
        return BackoffPolicy(base, self.factor, self.max_delay, self.jitter, self._rng)

    def delay(self, attempt: int, base: Optional[float] = None) -> float:
        try:
            attempt = int(attempt)
        except (TypeError, ValueError, OverflowError):
            attempt = 1
        attempt = max(1, min(60, attempt))
        policy = self if base is None else self._with_base(base)
        raw = policy.base * (policy.factor ** (attempt - 1))
        raw = min(policy.max_delay, raw)
        if policy.jitter > 0:
            raw *= 1.0 + policy._rng.uniform(-policy.jitter, policy.jitter)
        return max(0.0, min(policy.max_delay, raw))


class SiteCooldown:
    """站点级冷却：连续失败达 strikes 次后冷却，冷却期内短路；成功清零。"""

    def __init__(self, enabled: bool = True, strikes: int = 3, base: float = 10.0,
                 factor: float = 2.0, max_cooldown: float = 120.0, clock=None):
        self.enabled = bool(enabled)
        self.strikes = max(1, int(_num(strikes, 3)))
        self.base = max(0.0, _num(base, 10.0))
        self.factor = max(1.0, _num(factor, 2.0))
        self.max_cooldown = max(0.0, _num(max_cooldown, 120.0))
        self._clock = clock or time.monotonic
        self._state: Dict[str, Dict[str, float]] = {}

    @classmethod
    def from_cfg(cls, cfg: Dict[str, Any], clock=None) -> "SiteCooldown":
        rt = (cfg or {}).get("runtime") or {}
        return cls(
            enabled=rt.get("cooldown_enabled", True),
            strikes=rt.get("cooldown_strikes", 3),
            base=rt.get("cooldown_base", 10.0),
            factor=rt.get("cooldown_factor", 2.0),
            max_cooldown=rt.get("cooldown_max", 120.0),
            clock=clock,
        )

    def remaining(self, key: str) -> float:
        """返回该站点剩余冷却秒数；0 表示未冷却。过期条目顺手清掉，避免长期累积。"""
        if not self.enabled or not key:
            return 0.0
        st = self._state.get(key)
        if not st:
            return 0.0
        until = float(st.get("until", 0.0))
        if until <= 0.0:
            # 尚未达到冷却阈值（仍在累计失败次数）：保留 strikes 计数，不按过期清除。
            return 0.0
        left = max(0.0, until - self._clock())
        if left <= 0.0:
            self._state.pop(key, None)
        return left

    def cooled(self, key: str) -> bool:
        return self.remaining(key) > 0

    def record_failure(self, key: str) -> None:
        if not self.enabled or not key:
            return
        now = self._clock()
        st = self._state.setdefault(key, {"strikes": 0, "until": 0.0})
        st["strikes"] += 1
        if st["strikes"] >= self.strikes:
            level = st["strikes"] - self.strikes + 1
            cd = min(self.max_cooldown, self.base * (self.factor ** (level - 1)))
            st["until"] = now + cd

    def record_success(self, key: str) -> None:
        if not key:
            return
        self._state.pop(key, None)

    def reset(self) -> None:
        self._state.clear()
