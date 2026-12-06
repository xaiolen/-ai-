# -*- coding: utf-8 -*-
"""键鼠操作封装：懒加载 pyautogui，中文走剪贴板，所有动作带人类化延迟。"""
from __future__ import annotations

import sys
import time
from typing import Dict, Optional

_pg = None


def pg():
    global _pg
    if _pg is None:
        import pyautogui

        pyautogui.FAILSAFE = True  # 鼠标甩到左上角可紧急中断
        pyautogui.PAUSE = 0.06
        _pg = pyautogui
    return _pg


def sleep(cfg: Optional[Dict] = None, key: str = "action_delay") -> None:
    delay = 0.4
    if cfg:
        delay = float(cfg.get("runtime", {}).get(key, delay))
    time.sleep(max(0.05, delay))


def _clipboard_get() -> str:
    try:
        import pyperclip
        return str(pyperclip.paste() or "")
    except Exception:
        return ""


def _clipboard_set(text: str) -> bool:
    try:
        import pyperclip
        pyperclip.copy(str(text))
        return True
    except Exception:
        pass
    try:
        import tkinter
        r = tkinter.Tk()
        r.withdraw()
        r.clipboard_clear()
        r.clipboard_append(str(text))
        r.update()
        # 让剪贴板内容在窗口销毁后仍可用：延迟释放
        r.after(1200, r.destroy)
        return True
    except Exception:
        return False


def _clipboard_copy(text: str) -> bool:
    return _clipboard_set(text)


def _clipboard_formats() -> set:
    try:
        import win32clipboard as w
        w.OpenClipboard()
        fmts = set()
        fmt = w.EnumClipboardFormats(0)
        while fmt:
            fmts.add(fmt)
            fmt = w.EnumClipboardFormats(fmt)
        w.CloseClipboard()
        return fmts
    except Exception:
        return set()


def _clipboard_has_nontext() -> bool:
    # CF_BITMAP=2, CF_METAFILEPICT=3, CF_HDROP=15, CF_DIB=8, CF_DIBV5=17
    return bool(_clipboard_formats() & {2, 3, 8, 15, 17})


def paste_text(text: str, delay: float = 0.4, restore: bool = True) -> bool:
    """整段写入剪贴板再 Ctrl+V；比逐字输入快，中文不经过输入法。"""
    text = str(text)
    if not text:
        return True
    old = _clipboard_get() if restore else ""
    has_nontext = _clipboard_has_nontext() if restore else False
    if not _clipboard_set(text):
        return False
    py = pg()
    try:
        if sys.platform == "darwin":
            py.hotkey("command", "v")
        else:
            py.hotkey("ctrl", "v")
    except Exception:
        return False
    time.sleep(max(0.2, delay))
    # 恢复用户原剪贴板：有文本恢复文本；原本为空且没有图片/文件时清空；否则保留目标文字
    if restore:
        try:
            if old and old != text:
                _clipboard_set(old)
            elif not old and not has_nontext:
                _clipboard_set("")
        except Exception:
            pass
    return True


def hover(x: int, y: int, delay: float = 0.12) -> None:
    """只移动指针不点击：跑品时先悬停确认落点，再按下去。"""
    try:
        pg().moveTo(int(x), int(y), duration=0.12)
        time.sleep(max(0.0, delay))
    except Exception:
        pass


def click(x: int, y: int, button: str = "left", clicks: int = 1, delay: float = 0.4) -> None:
    py = pg()
    py.moveTo(int(x), int(y), duration=min(0.35, max(0.12, delay * 0.4)))
    py.click(clicks=clicks, interval=0.12, button=button)
    time.sleep(delay)


def double_click(x: int, y: int, delay: float = 0.4) -> None:
    py = pg()
    py.moveTo(int(x), int(y), duration=0.18)
    py.doubleClick(interval=0.12)
    time.sleep(delay)


def right_click(x: int, y: int, delay: float = 0.4) -> None:
    py = pg()
    py.moveTo(int(x), int(y), duration=0.18)
    py.click(button="right")
    time.sleep(delay)


def drag(x1: int, y1: int, x2: int, y2: int, duration: float = 0.9, delay: float = 0.5) -> None:
    py = pg()
    py.moveTo(int(x1), int(y1), duration=0.2)
    py.mouseDown()
    py.moveTo(int(x2), int(y2), duration=max(0.4, duration), tween=py.easeOutQuad)
    time.sleep(0.08)
    py.mouseUp()
    time.sleep(delay)


def type_text(text: str, delay: float = 0.4, interval: float = 0.02) -> None:
    """整段粘贴优先：中文 / 长文本 / 多行都不逐字敲。"""
    text = str(text)
    if not text:
        return
    if paste_text(text, delay=delay, restore=True):
        return
    py = pg()
    py.typewrite(text, interval=interval)
    time.sleep(delay)


def write_text(text: str, delay: float = 0.4) -> None:
    """对外统一入口：能粘贴就粘贴，避免逐字模拟。"""
    type_text(text, delay=delay)


def key(name: str, times: int = 1, delay: float = 0.25) -> None:
    py = pg()
    for _ in range(max(1, times)):
        py.press(name)
        time.sleep(0.06)
    time.sleep(delay)


def hotkey(*keys: str, delay: float = 0.3) -> None:
    pg().hotkey(*keys)
    time.sleep(delay)


def scroll(amount: int, x: Optional[int] = None, y: Optional[int] = None, delay: float = 0.4) -> None:
    py = pg()
    if x is not None and y is not None:
        py.moveTo(int(x), int(y), duration=0.15)
    py.scroll(int(amount))
    time.sleep(delay)


def clear_field() -> None:
    """全选后删除，兼容 Windows / macOS。"""
    if sys.platform == "darwin":
        hotkey("command", "a", delay=0.15)
    else:
        hotkey("ctrl", "a", delay=0.15)
    key("backspace", delay=0.15)



def dispatch(action: str, params: Dict, cfg: Optional[Dict] = None, shot=None) -> str:
    """执行小莹的单个原子动作，返回人类可读的执行结果。"""
    delay = float((cfg or {}).get("runtime", {}).get("action_delay", 0.4))
    p = params or {}

    def to_px(nx, ny):
        if shot is None:
            py = pg()
            return int(nx / 1000.0 * py.size()[0]), int(ny / 1000.0 * py.size()[1])
        return shot.norm_to_abs(nx, ny)

    x, y = p.get("x"), p.get("y")

    if action == "click":
        ax, ay = to_px(x, y)
        click(ax, ay, delay=delay)
        return f"点击 ({ax},{ay})"
    if action == "double_click":
        ax, ay = to_px(x, y)
        double_click(ax, ay, delay=delay)
        return f"双击 ({ax},{ay})"
    if action == "right_click":
        ax, ay = to_px(x, y)
        right_click(ax, ay, delay=delay)
        return f"右键 ({ax},{ay})"
    if action == "type":
        type_text(str(p.get("text", "")), delay=delay)
        return f"输入「{p.get('text','')}」"
    if action == "key":
        key(str(p.get("key", "enter")), int(p.get("times", 1) or 1), delay=delay)
        return f"按键 {p.get('key')}"
    if action == "hotkey":
        keys = p.get("keys") or []
        if isinstance(keys, str):
            keys = keys.split("+")
        hotkey(*[k.strip() for k in keys], delay=delay)
        return f"组合键 {'+'.join(keys)}"
    if action == "scroll":
        if x is not None and y is not None:
            ax, ay = to_px(x, y)
            scroll(int(p.get("amount", -600)), ax, ay, delay=delay)
        else:
            scroll(int(p.get("amount", -600)), delay=delay)
        return f"滚动 {p.get('amount')}"
    if action == "drag":
        ax1, ay1 = to_px(p.get("x1", 0), p.get("y1", 0))
        ax2, ay2 = to_px(p.get("x2", 0), p.get("y2", 0))
        drag(ax1, ay1, ax2, ay2, delay=delay)
        return f"拖拽 ({ax1},{ay1})→({ax2},{ay2})"
    if action == "wait":
        time.sleep(float(p.get("seconds", 1.2)))
        return f"等待 {p.get('seconds')}s"
    raise ValueError(f"未知动作: {action}")

