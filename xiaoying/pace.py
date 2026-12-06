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

import os
import time

_LAST = 0.0
IDLE_SEC = 3.0
IDLE_FPS = 60
FULL_FPS = 90
FRAME_MS = 1000.0 / FULL_FPS      # 11.1ms —— 90 帧节奏

# 自适应：某帧绘制超过预算就临时降档，连续多帧轻松再升回 90。
_DEGRADE_UNTIL = 0.0
_SLOW_HITS = 0

# 定时器精度只提一次，结果缓存（重复调用 timeBeginPeriod 会累加引用计数）
_TIMER_RESOLVED = None


def ensure_timer_resolution() -> bool:
    """把 Windows 定时器精度提到 1ms——否则 90 帧根本跑不出来。

    实测：Windows 默认定时器精度 15.6ms，Tk 的 after(11) 会被量化到下一个
    15.6ms 边界，于是"90 帧"实际只有 64.1 帧（平均间隔 15.59ms）。提到 1ms
    后同样 after(11)：88.9 帧、平均间隔 11.24ms、抖动 0.22ms。
    这是帧率能不能稳定在 90±10 的前提，必须在建界面之前调用。
    非 Windows 平台直接返回 False，不影响其他逻辑。
    """
    global _TIMER_RESOLVED
    if _TIMER_RESOLVED is not None:
        return _TIMER_RESOLVED
    ok = False
    if os.name == "nt":
        try:
            import ctypes
            ok = ctypes.windll.winmm.timeBeginPeriod(1) == 0
        except Exception:
            ok = False
    _TIMER_RESOLVED = ok
    return ok


def timer_resolution_ok() -> bool:
    return bool(_TIMER_RESOLVED)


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
    """这一帧该隔多久再画（毫秒）。

    这里是全局限速闸：人操作时不超过 90 帧、走开 3 秒后不超过 60 帧。
    以前只是把调用方传进来的 base 原样返回，于是 dash2 传 7ms 就真的按 142 帧跑，
    "操作 90"形同虚设。现在取 base 与目标帧率间隔的较大值：
    更慢的动效维持自己的节奏（45ms 光带照样 45ms），更快的被压到 90/60。
    """
    if time.monotonic() < _DEGRADE_UNTIL:
        target = IDLE_FPS                   # 掉帧时先降到 60，稳两秒再试探回升
    else:
        target = FULL_FPS if busy() else IDLE_FPS
    floor = int(1000.0 / target)          # 向上取整会让 60 帧变成 56 帧，这里取整数下界
    return max(1, floor, int(round(float(base_ms))))


def stats() -> dict:
    return {"fps_cap": fps_cap(), "idle": round(idle_for(), 2),
            "degraded": time.monotonic() < _DEGRADE_UNTIL}
