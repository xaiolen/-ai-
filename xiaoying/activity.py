"""用户在场检测：给"按需算力"用的极轻量时钟。

设计原则（对应"最少算力做最多事"）：
- 只读一次 `time.monotonic()`，不做任何计算、不建对象；
- 只在四个输入事件上打时间戳（鼠标移动/按下/滚轮/键盘），单次开销亚微秒；
- 任何人都可以问 `idle_seconds()`，动画循环据此决定"该不该快跑"。
"""

from __future__ import annotations

import time

_last = 0.0
_bound = False


def touch(_event=None) -> None:
    global _last
    _last = time.monotonic()


def idle_seconds() -> float:
    if _last <= 0.0:
        return 1e9
    return time.monotonic() - _last


def watch(root) -> None:
    """在主窗口上挂一次输入监听（不拦截、不消费事件）。"""
    global _bound
    if _bound:
        return
    try:
        for seq in ("<Motion>", "<ButtonPress>", "<MouseWheel>", "<KeyPress>"):
            root.bind_all(seq, touch, add="+")
        _bound = True
    except Exception:
        pass
