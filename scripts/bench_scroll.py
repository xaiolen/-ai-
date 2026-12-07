# -*- coding: utf-8 -*-
"""滚动手感基准：40 张卡片画布上，比较"全部窗口都跟着滚"和"只滚屏幕内的"。

用法：py\\python.exe scripts\\bench_scroll.py
输出：每次滚动的平均/中位/p95 耗时（ms），以及占 60 帧预算的比例。
"""
from __future__ import annotations

import json
import sys
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def build_cards(canvas: tk.Canvas, n: int = 40):
    """铺 n 张卡片（每张 1 个窗口图元 + 4 行文字），返回 [(item, y, h)]。"""
    items = []
    y = 0
    for i in range(n):
        f = tk.Frame(canvas, bg="#141824", height=96, width=880)
        f.pack_propagate(False)
        for k in range(4):
            tk.Label(f, text=f"步骤 {i} · 行 {k} · 这里是一段说明文字", bg="#141824",
                     fg="#c8d2e0", anchor="w").pack(fill="x", padx=8, pady=1)
        it = canvas.create_window(12, y, anchor="nw", window=f, width=880, height=96)
        items.append((it, y, 96))
        y += 104
    canvas.configure(scrollregion=(0, 0, 920, y))
    return items


def cull(canvas: tk.Canvas, items, margin: int = 220) -> None:
    """屏幕外的卡片直接 state=hidden：Tk 不再为它们做窗口定位。"""
    try:
        top = canvas.canvasy(0)
        h = canvas.winfo_height()
    except Exception:
        return
    lo, hi = top - margin, top + h + margin
    for it, y, ih in items:
        vis = (y + ih) >= lo and y <= hi
        canvas.itemconfigure(it, state="normal" if vis else "hidden")


def timed_scroll(canvas: tk.Canvas, frames: int = 120, items=None) -> dict:
    canvas.yview_moveto(0)
    canvas.update_idletasks()
    if items:
        cull(canvas, items)
    costs = []
    for i in range(frames):
        t0 = time.perf_counter()
        canvas.yview_scroll(4 if i % 2 else -4, "units")
        canvas.update_idletasks()
        if items:
            cull(canvas, items)
        costs.append((time.perf_counter() - t0) * 1000)
    costs.sort()
    n = len(costs)
    return {
        "avg_ms": round(sum(costs) / n, 2),
        "p50_ms": round(costs[n // 2], 2),
        "p95_ms": round(costs[int(n * 0.95)], 2),
        "max_ms": round(costs[-1], 2),
        "帧预算占比": str(round(sum(costs) / n / (1000 / 60) * 100, 0)) + "%",
    }


def arrow_bench(root, canvas, scrollbar, clicks: int = 20, use_smooth: bool = True) -> dict:
    """连点滚动条箭头：分别看"点了之后主线程被占多久"和"画面多久走到位"。"""
    from xiaoying import smooth_scroll as smooth
    if use_smooth:
        smooth.bind_scrollbar(canvas, scrollbar)
    else:
        scrollbar.configure(command=canvas.yview)
    canvas.yview_moveto(0.0)
    root.update_idletasks()
    cmd = scrollbar.cget("command")
    block = 0.0
    for _ in range(clicks):
        t0 = time.perf_counter()
        scrollbar.tk.call(cmd, "scroll", 1, "units")
        root.update_idletasks()
        block += time.perf_counter() - t0
    t_start = time.perf_counter()
    last = canvas.yview()[0]
    still = 0
    end = t_start + 1.5
    while time.perf_counter() < end:
        root.update()
        cur = canvas.yview()[0]
        if cur == last:
            still += 1
            if still > 30:
                break
        else:
            still = 0
            last = cur
        time.sleep(0.002)
    motion = (time.perf_counter() - t_start) * 1000
    return {
        "点完卡住主线程ms": round(block * 1000, 1),
        "单次点击卡顿ms": round(block * 1000 / max(1, clicks), 2),
        "松手后走完ms": round(motion, 0),
    }


def storm_bench(root, canvas, scroller, wheel_hz: float = 200.0, seconds: float = 1.0) -> dict:
    """每秒灌 200 次滚轮，数"位置改了几次"。仅作趋势参考：本机无可见桌面时
    update() 不真正合成，绝对值不可当帧率用。"""
    t0 = time.perf_counter()
    nxt = t0
    last = canvas.yview()[0]
    changes = 0
    loops = 0
    while True:
        now = time.perf_counter()
        if now - t0 >= seconds:
            break
        if now >= nxt:
            if scroller is not None:
                scroller.scroll(canvas, 4)
            else:
                canvas.yview_scroll(4, "units")
            nxt += 1.0 / wheel_hz
        root.update()
        loops += 1
        cur = canvas.yview()[0]
        if cur != last:
            changes += 1
            last = cur
        if cur > 0.7:
            canvas.yview_moveto(0.05)
            last = canvas.yview()[0]
    return {"位置更新": changes, "循环次数": loops}


def main() -> int:
    root = tk.Tk()
    root.title("scroll bench")
    root.geometry("1000x700")
    canvas = tk.Canvas(root, bg="#0b0e16", highlightthickness=0)
    canvas.place(x=0, y=0, width=960, height=680)
    items = build_cards(canvas)
    root.update()

    out = {}
    out["整块重绘·全部窗口"] = timed_scroll(canvas, 120, None)
    out["整块重绘·屏外隐藏"] = timed_scroll(canvas, 120, items)

    from xiaoying.smooth_scroll import SmoothScroller
    from tkinter import ttk
    scroller = SmoothScroller(root)
    sb = ttk.Scrollbar(root, orient="vertical")
    sb.place(x=968, y=0, height=680)
    out["箭头连点·直连容器"] = arrow_bench(root, canvas, sb, 20, False)
    out["箭头连点·单帧缓动"] = arrow_bench(root, canvas, sb, 20, True)

    sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    root.destroy()
    return 0


if __name__ == "__main__":
    sys.exit(main())