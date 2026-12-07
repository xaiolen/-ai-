# -*- coding: utf-8 -*-
"""主窗滚动冒烟：真起一次工作台，量"滚轮一次画布动多少 + 面板帧间距"，然后立刻退出。

用法：py\\python.exe scripts\\smoke_main_scroll.py
输出：一行 JSON（ready/moved/paused/帧间距/等效帧率），失败写 error 字段。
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
os.environ.setdefault("XIAOYING_SMOKE", "1")


def emit(payload: dict, code: int = 0) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    os._exit(code)


def pump(app, seconds: float, gaps: list | None = None) -> None:
    end = time.perf_counter() + seconds
    last = time.perf_counter()
    while time.perf_counter() < end:
        app.update()
        now = time.perf_counter()
        if gaps is not None:
            gaps.append((now - last) * 1000)
        last = now
        time.sleep(0.002)


def find_scroll_canvas(top):
    """找窗口里最大的、设了 scrollregion 的画布：就是用户真正在滚的那块。"""
    best = None
    stack = [top]
    while stack:
        w = stack.pop()
        if w is None:
            continue
        try:
            kids = w.winfo_children()
        except Exception:
            kids = []
        stack.extend(kids)
        try:
            if w.winfo_class() != "Canvas":
                continue
        except Exception:
            continue
        try:
            if not str(w.cget("scrollregion") or "").strip():
                continue
            if w.winfo_width() < 300 or w.winfo_height() < 200:
                continue
        except Exception:
            continue
        area = w.winfo_width() * w.winfo_height()
        if best is None or area > best[0]:
            best = (area, w)
    return best[1] if best else None


def main() -> None:
    try:
        from xiaoying.app import App
        app = App()
    except SystemExit:
        emit({"error": "另一个实例在运行，冒烟放弃"})
    except Exception as exc:
        emit({"error": "启动失败: %s" % exc})

    dead_line = time.perf_counter() + 40
    while time.perf_counter() < dead_line:
        try:
            app.update()
        except Exception as exc:
            emit({"error": "update 失败: %s" % exc})
        if app.winfo_ismapped():
            break
        time.sleep(0.05)
    pump(app, 1.2)

    wb = getattr(app, "_workbench", None)
    cv = getattr(wb, "page_canvas", None) or find_scroll_canvas(wb)
    if cv is None:
        emit({"error": "没有可滚画布"})

    class _Wheel:
        widget = cv
        delta = -120
        num = None

    try:
        region = str(cv.cget("scrollregion"))
        h = cv.winfo_height()
        w = cv.winfo_width()
        before = cv.yview()
        wb._on_wheel(_Wheel())
        paused = bool(getattr(getattr(wb, "center_flow", None), "_paused", False))
        gaps: list = []
        pump(app, 1.0, gaps)
        after = cv.yview()
    except Exception as exc:
        emit({"error": "滚动失败: %s" % exc})

    gaps.sort()
    n = max(1, len(gaps))
    fps = round(1000 / max(0.1, sum(gaps) / n), 0)
    emit({
        "ready": True,
        "mapped": bool(wb.winfo_ismapped()),
        "canvas": [w, h],
        "scrollregion": region,
        "moved": round((after[0] - before[0]) * 1000, 2),
        "星场已暂停": paused,
        "帧间距p95_ms": round(gaps[int(n * 0.95)], 2) if gaps else None,
        "等效帧率": fps,
        "resumed": not bool(getattr(getattr(wb, "center_flow", None), "_paused", True)),
    })


if __name__ == "__main__":
    main()