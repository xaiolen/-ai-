# -*- coding: utf-8 -*-
"""统一帧钟：一个 after 循环驱动所有动画，按需升降帧、看不见就停。

为什么要有它
- 以前每个动画控件各开一条 after 链（60ms/80ms/120ms/220ms 各一套），
  谁都想画一帧，主线程被切得很碎；窗口切到后台还在烧 CPU。
- 这里只留一条调度链：按每个订阅者自己的 fps 触发，一帧内统一算完，
  再按"这一帧实际花了多久"自动降档（超过 9ms 降到 30fps，超过 24ms 降到 20fps），
  用户看到的是流畅，机器付出的是够用就好。

用法
    from .frame_clock import clock_for
    clk = clock_for(widget)
    clk.subscribe("ball", self._on_frame, fps=60, alive=lambda: self.winfo_ismapped())
    clk.unsubscribe("ball")

统计
    clock_for(root).stats() -> {"fps": ..., "frame_ms": ..., "subs": n}
"""
from __future__ import annotations

import os
import time

_CLOCKS = {}


def clock_for(widget):
    """按 Tk 根窗口拿同一个帧钟；同一进程只有一条调度链。"""
    try:
        root = widget._root()
    except Exception:
        root = widget
    key = id(root)
    clk = _CLOCKS.get(key)
    if clk is None or not getattr(clk, "alive", False):
        clk = FrameClock(root)
        _CLOCKS[key] = clk
    return clk


class FrameClock:
    def __init__(self, root, base_ms: int = 6):
        self.root = root
        self.base_ms = max(6, int(base_ms))
        self.alive = True
        self._subs = {}
        self._job = None
        self._last_cost = 0.0
        self._slow_streak = 0
        self._fast_streak = 0
        self._fps_now = 144.0
        self._frames = 0
        self._t0 = time.perf_counter()
        # 排障口：XIAOYING_FRAME_LOG=1 时每 5 秒把真实帧率写进 runtime/logs/frame.log，
        # 改了渲染相关代码要对比前后帧率时用；不设这个变量就一次 IO 都不产生。
        self._log_on = os.environ.get("XIAOYING_FRAME_LOG", "") == "1"
        self._log_t = self._t0
        self._log_f = 0

    # ------------------------------------------------------------ 订阅管理
    def subscribe(self, key: str, callback, fps: int = 60, alive=None) -> None:
        self._subs[key] = {
            "cb": callback,
            "fps": max(1, min(120, int(fps))),
            "alive": alive,
            "next": 0.0,
        }
        self._kick()

    def unsubscribe(self, key: str) -> None:
        self._subs.pop(key, None)

    def has(self, key: str) -> bool:
        return key in self._subs

    def stats(self) -> dict:
        span = max(0.001, time.perf_counter() - self._t0)
        return {
            "fps": round(self._frames / span, 1),
            "frame_ms": round(self._last_cost, 2),
            "subs": len(self._subs),
            "target_fps": round(self._fps_now, 1),
        }

    def _dump_frame(self, now: float) -> None:
        """把这一段的真实帧率追加到 frame.log（只在 XIAOYING_FRAME_LOG=1 时调用）。"""
        try:
            from pathlib import Path
            from .config import ROOT
            span = max(0.001, now - self._log_t)
            line = "%s fps=%.1f cost=%.2fms subs=%d target=%.0f\n" % (
                time.strftime("%H:%M:%S"), self._log_f / span,
                self._last_cost, len(self._subs), self._fps_now)
            p = Path(ROOT) / "runtime" / "logs" / "frame.log"
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass
        self._log_t = now
        self._log_f = 0

    # ------------------------------------------------------------ 调度
    def _kick(self) -> None:
        if self._job is None and self.alive:
            try:
                self._job = self.root.after(1, self._tick)
            except Exception:
                self.alive = False

    def _visible(self) -> bool:
        """主窗被最小化或收起时整条链停摆，一个 CPU 周期都不白花。"""
        try:
            if self.root.state() in ("iconic", "withdrawn"):
                return False
        except Exception:
            pass
        return True

    def _tick(self) -> None:
        self._job = None
        if not self.alive:
            return
        t_begin = time.perf_counter()
        now = t_begin
        # 注意：不能因为主窗 withdraw 就把整条链停掉——
        # 桌面悬浮球本来就在主窗收起时独立显示，按它自己的 alive() 判断就好。
        slow = not self._visible()
        for key, sub in list(self._subs.items()):
            if sub["next"] > now:
                continue
            period = 1.0 / sub["fps"]
            if slow:
                period *= 4
            try:
                if sub["alive"] is not None and not sub["alive"]():
                    sub["next"] = now + max(period, 0.2)
                    continue
                sub["cb"]()
            except Exception:
                # 单个动画出错不许拖垮整条链，下一帧继续
                try:
                    from . import app_log
                    app_log.record("warn", "帧钟", "订阅回调异常")
                except Exception:
                    pass
            sub["next"] = max(now + period, sub["next"] + period)

        cost_ms = (time.perf_counter() - t_begin) * 1000.0
        self._last_cost = cost_ms
        self._frames += 1
        if self._log_on:
            self._log_f += 1
            if now - self._log_t >= 5.0:
                self._dump_frame(now)

        # 自适应选档：目标 144fps 起步，帧内代价撑不住就往下退档（144→120→90→60→30），
        # 退档要连续 2 帧坐实（防止偶发一次卡顿就掉帧），升档要连续 6 帧都轻松才回。
        # 阈值放宽过一轮：原来 >6ms 就退到 90、>10.5ms 直接退 60，Tk 画一屏十几毫秒的
        # 页面永远停在 60 帧，用户看到的就是"帧率上不去 100"。现在 100 帧以上的档位
        # 只在意"有没有明显掉帧"，不再一有开销就砍半。
        tier = 144.0
        if cost_ms > 5.0:
            tier = 120.0
        if cost_ms > 8.5:
            tier = 90.0
        if cost_ms > 13.0:
            tier = 60.0
        if cost_ms > 22.0:
            tier = 30.0
        if tier < self._fps_now:
            self._slow_streak += 1
            self._fast_streak = 0
            if self._slow_streak >= 2:
                self._fps_now = tier
                self._slow_streak = 0
        elif tier > self._fps_now:
            self._fast_streak += 1
            self._slow_streak = 0
            if self._fast_streak >= 6:
                self._fps_now = tier
                self._fast_streak = 0
        else:
            self._slow_streak = 0
            self._fast_streak = 0

        gap = self.base_ms
        if self._fps_now < 144:
            gap = max(6, int(round(1000 / self._fps_now)))
        if not self._subs:
            self.alive = False
            return
        try:
            self._job = self.root.after(gap, self._tick)
        except Exception:
            self.alive = False


def shutdown_all() -> None:
    for clk in list(_CLOCKS.values()):
        clk.alive = False
    _CLOCKS.clear()
