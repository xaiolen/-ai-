# -*- coding: utf-8 -*-
"""全局节拍闸：把"人正在操作"和"人已经走开"分开，并统一最高 90 帧。

为什么要它
- 界面上的动效以前是"只要窗口在最前就按 144 帧跑"，人只是把它摆在副屏、
  手已经离开鼠标，动画照样 144 帧刷，白白吃掉 5~7% 的单核。
- 诉求是"前台流畅、没人看就别烧"，所以这里只记一个时间戳：
  鼠标移动、点击、按键、滚轮都算"人在"，3 秒内按 90 帧；超时降到 60 帧。
  一旦再有输入，下一帧立刻回满，用户感觉不到。
- 本机是 180Hz 屏，90 帧有真实意义（不是把 60 帧硬标成 90）。

用法
    from .pace import touch, busy, fps_cap, interval_ms
    root.bind_all("<Motion>", lambda e: touch(), add="+")   # 由 App 统一挂
    self.after(interval_ms(11), self._animate)
"""
from __future__ import annotations

import time

_LAST = 0.0
IDLE_SEC = 3.0
IDLE_FPS = 60
FULL_FPS = 90
FRAME_MS = 1000.0 / FULL_FPS      # 11.1ms —— 90 帧节奏

# 自适应：某帧绘制超过预算就临时降档，连续多帧轻松再升回 90。
_DEGRADE_UNTIL = 0.0
_SLOW_HITS = 0


def touch():
    """有人操作了：刷新时间戳。"""
    global _LAST
    _LAST = time.monotonic()


def idle_for() -> float:
    if _LAST <= 0:
        return 999.0
    return time.monotonic() - _LAST


def busy() -> bool:
    return idle_for() < IDLE_SEC


def fps_cap() -> int:
    return FULL_FPS if busy() else IDLE_FPS


def report_frame(cost_ms: float) -> None:
    """每帧把自绘制耗时回报一次，用于自适应降档（不降画质，只降帧）。"""
    global _DEGRADE_UNTIL, _SLOW_HITS
    now = time.monotonic()
    if cost_ms > FRAME_MS + 3.0:          # 一帧超过 14ms 基本就掉帧了
        _SLOW_HITS += 1
        if _SLOW_HITS >= 6:
            _DEGRADE_UNTIL = now + 2.0    # 降一档跑 2 秒，再试探回升
            _SLOW_HITS = 0
    else:
        _SLOW_HITS = max(0, _SLOW_HITS - 1)


def interval_ms(base_ms: int | float = FRAME_MS) -> int:
    """这一帧该隔多久再画。"""
    if time.monotonic() < _DEGRADE_UNTIL:
        return 16                            # 临时 60 帧
    if busy():
        return max(1, int(base_ms))
    return int(1000 / IDLE_FPS)


def stats() -> dict:
    return {"fps_cap": fps_cap(), "idle": round(idle_for(), 2),
            "degraded": time.monotonic() < _DEGRADE_UNTIL}
