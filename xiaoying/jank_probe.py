# -*- coding: utf-8 -*-
"""卡顿采样器：把"感觉卡"变成可读的数据。

两种触发：
1. 常态：每 500ms 看一次事件循环有没有迟到（迟到 = 主线程被占住），连续 3 次超阈值就写报告；
2. 手按：Ctrl+Alt+F 立刻细采样 3 秒（16ms 一次），记录帧时分布 + 当时鼠标下的控件路径。

报告写到 runtime/logs/jank-*.json。开销：常态基本为零（一个 500ms 定时器），
细采样只在按下热键时跑 3 秒，不会给界面添负担。
"""
from __future__ import annotations

import json
import time
import tkinter as tk
from pathlib import Path

WATCH_MS = 500          # 常态采样周期
SLOW_MS = 40.0          # 迟到超过这个值算一次卡顿
STREAK = 3              # 连续几次算"真的卡"
FINE_MS = 16            # 细采样间隔
FINE_SECONDS = 3.0      # 细采样时长
COOLDOWN_S = 60.0       # 自动报告最短间隔，避免刷屏


def stats(samples, t0: float) -> dict:
    """把一串采样时间点算成帧时分布：fps 用平均帧时，p95 用排序取位。"""
    gaps = []
    prev = t0
    for t in samples:
        gaps.append((t - prev) * 1000.0)
        prev = t
    gaps = gaps[1:] or [0.0]
    gaps.sort()
    n = len(gaps)
    return {
        "frames": n,
        "fps": round(1000.0 / max(0.1, sum(gaps) / n), 1),
        "p50_ms": round(gaps[n // 2], 1),
        "p95_ms": round(gaps[min(n - 1, int(n * 0.95))], 1),
        "max_ms": round(gaps[-1], 1),
    }


class JankProbe:
    def __init__(self, root: tk.Misc, out_dir: Path, context=None) -> None:
        self.root = root
        self.out_dir = Path(out_dir)
        self.context = context          # 返回当前页面/任务描述的字符串
        self._next = time.perf_counter() + WATCH_MS / 1000.0
        self._streak = 0
        self._last_report = 0.0
        self._fine_job = None
        self._samples = []
        self._fine_end = 0.0
        self._fine_t0 = 0.0
        self._watch_job = None
        self._bind_hotkey()
        self._watch()

    # ---------------------------------------------------------------- 热键
    def _bind_hotkey(self) -> None:
        for seq in ("<Control-Alt-f>", "<Control-Alt-F>"):
            try:
                self.root.bind_all(seq, self._on_hotkey, add="+")
            except tk.TclError:
                return

    def _on_hotkey(self, _event=None) -> str:
        self.sample(reason="hotkey")
        return "break"

    # ---------------------------------------------------------------- 常态
    def _watch(self) -> None:
        self._watch_job = None
        now = time.perf_counter()
        drift = (now - self._next) * 1000.0
        self._next = now + WATCH_MS / 1000.0
        if drift >= SLOW_MS:
            self._streak += 1
        else:
            self._streak = 0
        if self._streak >= STREAK:
            self._streak = 0
            if now - self._last_report >= COOLDOWN_S:
                self.sample(reason="auto", drift=round(drift, 1))
        try:
            self._watch_job = self.root.after(WATCH_MS, self._watch)
        except tk.TclError:
            self._watch_job = None

    # ---------------------------------------------------------------- 细采样
    def sample(self, reason: str = "manual", drift: float | None = None) -> None:
        if self._fine_job is not None:
            return
        self._samples = []
        self._fine_t0 = self._fine_end = time.perf_counter()
        self._fine_end += FINE_SECONDS
        self._reason = reason
        self._drift = drift
        self._fine_tick()

    def _fine_tick(self) -> None:
        self._fine_job = None
        now = time.perf_counter()
        self._samples.append(now)
        if now >= self._fine_end:
            self._write()
            return
        try:
            self._fine_job = self.root.after(FINE_MS, self._fine_tick)
        except tk.TclError:
            self._fine_job = None

    # ---------------------------------------------------------------- 落盘
    def _pointer_widget(self) -> str:
        try:
            x, y = self.root.winfo_pointerxy()
            w = self.root.winfo_containing(x, y)
        except tk.TclError:
            return ""
        chain = []
        while w is not None and len(chain) < 6:
            try:
                chain.append(w.winfo_class())
            except tk.TclError:
                break
            w = getattr(w, "master", None)
        return " < ".join(chain)

    def _write(self) -> None:
        report = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "reason": self._reason,
            "drift_ms": self._drift,
            "pointer": self._pointer_widget(),
            "context": self.context() if callable(self.context) else None,
        }
        report.update(stats(self._samples, self._fine_t0))
        self._last_report = time.perf_counter()
        try:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            path = self.out_dir / ("jank-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
            path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            self._last_write_failed = True

    def stop(self) -> None:
        for job in (self._watch_job, self._fine_job):
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    job = None
        self._watch_job = self._fine_job = None