# -*- coding: utf-8 -*-
"""统一的退避重试（指数退避 + 抖动 + 上限）。

之前三套退避各写各的：详情固定 2 秒、翻页 0.8 秒、API 1.0×(n+1)，
既不一致也没法调。这里给一份公共策略，新代码直接用；老代码按需替换。

约定：
- 只重试「抛异常」或返回 False 的情况，业务判定（比如登录失效）由调用方自己判断；
- 抖动（jitter）是为了避免多个并发线程同一秒一起重试造成二次拥塞；
- 有上限 cap：网络彻底断了也不会越等越久。
"""
from __future__ import annotations

import random
import time
from typing import Any, Callable, Iterable, Optional, Tuple


def backoff_delay(attempt: int, base: float = 0.8, factor: float = 2.0,
                  cap: float = 8.0, jitter: float = 0.2) -> float:
    """第 attempt 次（从 1 开始）重试前该等多少秒。"""
    attempt = max(1, int(attempt))
    delay = min(float(cap), float(base) * (float(factor) ** (attempt - 1)))
    if jitter > 0:
        delay += random.uniform(0, float(jitter) * delay)
    return round(delay, 3)


def call_with_retry(fn: Callable[[], Any], tries: int = 3, base: float = 0.8,
                    factor: float = 2.0, cap: float = 8.0, jitter: float = 0.2,
                    retry_on: Iterable[type] = (Exception,),
                    on_retry: Optional[Callable[[int, BaseException, float], None]] = None,
                    sleep: Callable[[float], None] = time.sleep) -> Tuple[bool, Any, str]:
    """反复调用 fn，成功返回 (True, 结果, "")；全失败返回 (False, 最后一次结果或 None, 原因)。

    on_retry(第几次, 异常, 下次等待秒数) 用来写日志，避免调用方自己拼字符串。
    """
    tries = max(1, int(tries))
    last_exc: Optional[BaseException] = None
    last_value: Any = None
    for attempt in range(1, tries + 1):
        try:
            value = fn()
            if value is not None and value is not False:
                return True, value, ""
            last_value = value
        except tuple(retry_on) as exc:  # type: ignore[misc]
            last_exc = exc
        if attempt >= tries:
            break
        delay = backoff_delay(attempt, base=base, factor=factor, cap=cap, jitter=jitter)
        if on_retry is not None:
            try:
                on_retry(attempt, last_exc or RuntimeError("返回空/False"), delay)
            except Exception:
                pass
        sleep(delay)
    reason = f"{type(last_exc).__name__}: {last_exc}" if last_exc else "多次尝试仍返回空"
    return False, last_value, reason