# -*- coding: utf-8 -*-
"""主线程卡死看门狗。

后台线程周期性采样主线程栈；若主线程在同一栈帧停留超过阈值，
把全部线程堆栈落盘到 runtime/logs/stack_hang.log，便于定位“点设置后卡死”
这类主线程阻塞问题。看门狗自身是 daemon 线程，不影响主流程。
"""
from __future__ import annotations

import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Optional

from .config import ROOT

_LOG = ROOT / "runtime" / "logs" / "stack_hang.log"
_stop: Optional[threading.Event] = None


def _dump(frames: dict, reason: str) -> None:
    try:
        _LOG.parent.mkdir(parents=True, exist_ok=True)
        lines = [f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} {reason} ====="]
        for tid, frame in frames.items():
            name = ""
            for t in threading.enumerate():
                if t.ident == tid:
                    name = t.name
                    break
            lines.append(f"\n--- thread {tid} ({name}) ---")
            lines.append("".join(traceback.format_stack(frame)))
        with open(_LOG, "a", encoding="utf-8") as f:
            f.write("\n".join(lines))
    except Exception:
        pass


def start(interval: float = 1.0, stuck_sec: float = 6.0) -> None:
    """启动看门狗。interval 采样间隔；stuck_sec 同一栈帧停留多久判定卡死。"""
    global _stop
    if _stop is not None:
        return
    _stop = threading.Event()

    def watch() -> None:
        main = threading.main_thread()
        last_sig: Optional[str] = None
        last_t = time.monotonic()
        dumped = 0
        while not _stop.wait(interval):
            try:
                frames = sys._current_frames()
                frame = frames.get(main.ident)
                if frame is None:
                    continue
                stack = traceback.extract_stack(frame)
                # 主线程停在 Tk 的 mainloop / 事件等待里是**正常空闲**，不是卡死。
                # 早期版本把“栈签名 6 秒没变”当卡死，结果闲置一会儿就往日志里灌
                # 一份全线程快照（还自带一个假的“卡死”标题），既误导又占 IO。
                # 注意：Windows 的 filename 是反斜杠，早先直接 endswith("tkinter/__init__.py")
                # 永远匹配不上，闲置也照样落一份"疑似卡死"，日志里 166 条全是这么来的。
                def _idle_frame(s):
                    fn = str(s.filename).replace("\\", "/")
                    return (fn.endswith(("tkinter/__init__.py", "tkinter/_tkinter.py",
                                         "_tkinter.py", "tkinter/commondialog.py"))
                            and s.name in ("mainloop", "callit", "wait_variable",
                                           "__call__", "update", "do_one_event"))

                idle = any(_idle_frame(s) for s in stack[-4:])
                if idle:
                    last_sig = None
                    last_t = time.monotonic()
                    continue
                sig = "|".join(f"{s.filename}:{s.lineno}:{s.name}" for s in stack[-3:])
                now = time.monotonic()
                if sig == last_sig:
                    if now - last_t >= stuck_sec and dumped < 2:
                        _dump(frames, f"主线程疑似卡死 {stuck_sec:.0f}s")
                        dumped += 1
                        last_t = now
                else:
                    last_sig = sig
                    last_t = now
            except Exception:
                pass

    threading.Thread(target=watch, daemon=True, name="hang-watchdog").start()


def stop() -> None:
    global _stop
    if _stop is not None:
        _stop.set()
        _stop = None
