# -*- coding: utf-8 -*-
"""量"Tk 那层滚动一次到底花多少毫秒"，并对比"滚动条显隐写法"的代价。

为什么要有它：网页层已经实测满帧，但用户仍在说"按按钮上下滚动卡"。
怀疑点在 Tk：ScrollBox 的 yscrollcommand 回调里每次都重新 pack 滚动条，
等于每滚一帧重排一次页面。这里把这条假设量化：

    python scripts/probe_tk_scroll.py

窗口建在屏幕外（+4000+4000），不打扰正在用的界面。
输出每步耗时与事件循环迟到分布，判读方式：
  p95 单步 < 4ms  → Tk 滚动本身很便宜，卡不在这一层
  p95 单步 > 10ms → 每滚一帧就吃满一帧预算，手感必然顿
"""
from __future__ import annotations

import statistics
import sys
import time
import tkinter as tk

ROOT_X, ROOT_Y = 4000, 4000
WIN_W, WIN_H = 1200, 820
ROWS = 90          # 造出足够长的内容，让滚动有量程
STEPS = 60


class ScrollBoxFixed(tk.Frame):
    """与 settings_ui.ScrollBox 同构，唯一的差别：滚动条显隐带状态判断。"""

    def __init__(self, parent, naive: bool) -> None:
        super().__init__(parent, bg="#101418")
        self.naive = naive
        self._bar_on = None
        self.canvas = tk.Canvas(self, bg="#101418", highlightthickness=0)
        self.vs = tk.Scrollbar(self, orient="vertical", width=8, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._on_set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg="#101418")
        self._win = self.canvas.create_window(0, 0, anchor="nw", window=self.body)
        self.body.bind("<Configure>", self._inner_cfg)
        self.canvas.bind("<Configure>", self._outer_cfg)
        for i in range(ROWS):
            tk.Label(self.body, text="设置项 %02d · 说明文字" % i, bg="#101418",
                     fg="#c9d4e3", anchor="w").pack(fill="x", padx=18, pady=6)

    def _on_set(self, lo, hi):
        at_edge = float(lo) <= 0.001 and float(hi) >= 0.999
        if self.naive:
            # 旧写法：每一步都重排一次
            if at_edge:
                self.vs.pack_forget()
            else:
                self.vs.pack(side="right", fill="y", pady=6)
        else:
            want = not at_edge
            if want != self._bar_on:
                self._bar_on = want
                if want:
                    self.vs.pack(side="right", fill="y", pady=6)
                else:
                    self.vs.pack_forget()
        self.vs.set(lo, hi)

    def _inner_cfg(self, _e=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _outer_cfg(self, e):
        self.canvas.itemconfigure(self._win, width=e.width)
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))


def run_case(root, naive: bool):
    for w in root.winfo_children():
        w.destroy()
    box = ScrollBoxFixed(root, naive=naive)
    box.pack(fill="both", expand=True)
    root.update_idletasks()
    root.update()

    unit = 0.01
    box.canvas.yview_moveto(0.0)
    root.update()

    costs = []
    late = []
    last = time.perf_counter()
    for i in range(STEPS):
        t0 = time.perf_counter()
        late.append((t0 - last) * 1000.0)
        last = t0
        box.canvas.yview_moveto(min(0.9, i * 0.01))
        root.update_idletasks()
        root.update()
        costs.append((time.perf_counter() - t0) * 1000.0)

    costs = costs[5:]
    late = late[5:]
    return {
        "naive": naive,
        "step_p50": round(statistics.median(costs), 2),
        "step_p95": round(sorted(costs)[int(len(costs) * 0.95) - 1], 2),
        "step_max": round(max(costs), 2),
        "loop_p50": round(statistics.median(late), 2),
        "loop_max": round(max(late), 2),
        "judge": "单步便宜" if sorted(costs)[int(len(costs) * 0.95) - 1] < 4 else "单步很贵",
    }


def out(msg: str) -> None:
    sys.stdout.write(msg + "\n")


def main() -> int:
    root = tk.Tk()
    root.geometry("%dx%d+%d+%d" % (WIN_W, WIN_H, ROOT_X, ROOT_Y))
    root.configure(bg="#101418")
    root.update_idletasks()

    old = run_case(root, naive=True)
    fixed = run_case(root, naive=False)

    out("旧写法（每帧重排滚动条）: %s" % old)
    out("带状态判断（只变时重排）: %s" % fixed)
    gain = old["step_p95"] - fixed["step_p95"]
    out("单步 p95 差值: %.2f ms" % gain)
    root.destroy()
    return 0


if __name__ == "__main__":
    sys.exit(main())