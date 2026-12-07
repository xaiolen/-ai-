# -*- coding: utf-8 -*-
"""真实窗口滚动体检：等主窗真正上屏，量"一次滚动重绘多久 + 连续滚动时事件循环滞后多久"。

用法：py\\python.exe scripts\\smoke_scroll_live.py
输出：一行 JSON。画面只闪 3~6 秒，测完立刻退出。
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("XIAOYING_ALLOW_MULTI", "1")


def emit(payload: dict, code: int = 0) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    os._exit(code)


def pump(app, seconds: float) -> None:
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        app.update()
        time.sleep(0.002)


def window_items(canvas) -> int:
    n = 0
    try:
        for item in canvas.find_all():
            if canvas.type(item) == "window":
                n += 1
    except Exception:
        return -1
    return n


def repaint_cost(canvas, times: int = 12):
    """一次滚动 + 把重绘真正做完的时间。"""
    cost = []
    for i in range(times):
        t0 = time.perf_counter()
        canvas.yview_scroll(4 if i % 2 else -4, "units")
        canvas.update_idletasks()
        cost.append((time.perf_counter() - t0) * 1000)
    cost.sort()
    return {
        "中位ms": round(cost[len(cost) // 2], 2),
        "p95ms": round(cost[int(len(cost) * 0.95)], 2),
    }


def lag_test(app, canvas, scroller, wheel_ms: float = 8.0, seconds: float = 1.2):
    """连续灌滚轮，测"计划 16ms 一次的节拍实际迟到多少"。"""
    lags = []
    last = time.perf_counter()
    end = last + seconds
    nxt_wheel = last
    nxt_tick = last

    def tick():
        nonlocal last, nxt_tick
        now = time.perf_counter()
        lags.append((now - nxt_tick) * 1000)
        nxt_tick = now + 0.016

    while time.perf_counter() < end:
        now = time.perf_counter()
        if now >= nxt_wheel:
            if scroller is not None:
                scroller.scroll(canvas, 4)
            else:
                canvas.yview_scroll(4, "units")
            nxt_wheel = now + wheel_ms / 1000.0
        if now >= nxt_tick:
            tick()
        app.update()
        if canvas.yview()[0] > 0.55:
            canvas.yview_moveto(0.02)
    lags.sort()
    if not lags:
        return {"中位滞后ms": None, "p95滞后ms": None}
    return {
        "中位滞后ms": round(lags[len(lags) // 2], 2),
        "p95滞后ms": round(lags[int(len(lags) * 0.95)], 2),
    }


def main() -> None:
    try:
        from xiaoying.app import App
        app = App()
    except SystemExit:
        emit({"error": "已有实例在运行，冒烟放弃"})
    except Exception as exc:
        emit({"error": "启动失败: %s" % exc})

    if getattr(app, "_workbench", None) is None:
        try:
            app.act_workbench()
        except Exception as exc:
            emit({"error": "打开工作台失败: %s" % exc})

    wb = None
    dead = time.perf_counter() + 45
    while time.perf_counter() < dead:
        app.update()
        wb = getattr(app, "_workbench", None)
        if wb is not None:
            try:
                if wb.wm_state() == "withdrawn":
                    wb.deiconify()
            except Exception:
                shown = False
            if wb.winfo_width() > 800:
                break
        time.sleep(0.05)
    if wb is None:
        emit({"error": "工作台没起来"})
    pump(app, 1.5)

    canvas = getattr(wb, "page_canvas", None)
    if canvas is not None and canvas.winfo_width() < 300:
        canvas = None
    if canvas is None:
        stack = [wb]
        best = 0
        while stack:
            w = stack.pop()
            try:
                stack.extend(w.winfo_children())
            except Exception:
                continue
            try:
                if w.winfo_class() != "Canvas":
                    continue
                area = w.winfo_width() * w.winfo_height()
            except Exception:
                continue
            if area > best:
                best, canvas = area, w
    if canvas is None:
        emit({"error": "找不到可滚画布", "窗口": [wb.winfo_width(), wb.winfo_height()]})
    if os.environ.get("XIAOYING_SCROLL_DIAG"):
        rows = []
        stack = [wb]
        while stack:
            w = stack.pop()
            try:
                stack.extend(w.winfo_children())
            except Exception:
                continue
            try:
                if w.winfo_class() != "Canvas":
                    continue
                rows.append({
                    "name": str(w),
                    "size": [w.winfo_width(), w.winfo_height()],
                    "sr": str(w.cget("scrollregion") or "")[:40],
                    "items": len(w.find_all()),
                    "wins": window_items(w),
                })
            except Exception:
                continue
        rows.sort(key=lambda r: r["size"][0] * r["size"][1], reverse=True)
        sys.stdout.write(json.dumps({"画布清单": rows[:6], "有page_canvas": hasattr(wb, "page_canvas")},
                                    ensure_ascii=False) + "\n")
        sys.stdout.flush()
    try:
        if not str(canvas.cget("scrollregion") or "").strip():
            canvas.configure(scrollregion=canvas.bbox("all") or (0, 0, 1, 1))
    except Exception as exc:
        emit({"error": "设置滚动范围失败: %s" % exc})

    info = {
        "窗口": [wb.winfo_width(), wb.winfo_height()],
        "画布": [canvas.winfo_width(), canvas.winfo_height()],
        "画布内子窗口数": window_items(canvas),
        "重绘": repaint_cost(canvas),
    }
    sys.stdout.write(json.dumps({"阶段": "重绘测完", **info}, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    from xiaoying import smooth_scroll
    sm = smooth_scroll.scroller_for(canvas)
    info["直连容器·事件循环滞后"] = lag_test(app, canvas, None)
    info["单帧节流·事件循环滞后"] = lag_test(app, canvas, sm)
    emit({"ready": True, **info})


if __name__ == "__main__":
    main()