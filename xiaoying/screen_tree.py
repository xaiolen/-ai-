# -*- coding: utf-8 -*-
"""ScreenContext 采集 · Win32 窗口树（只读）。

条件判断过去只能拿 OCR 词框当元素，元素名不稳定、也分不清按钮和标签。
这里用 User32 的窗口枚举把前台程序 + 子控件读成元素表：
名称取控件文字（没有文字就退回类名），control_id 用「类名#序号」稳定生成，
指纹因此可复用；OCR 词框只作为补充。
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List

MAX_ELEMENTS = 60
MAX_WINDOWS = 8
MAX_CHILDREN = 120


def _norm(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def make_elements(rows: List[Dict[str, Any]], limit: int = MAX_ELEMENTS) -> List[Dict[str, Any]]:
    """把采集到的原始行整理成去重、限长的元素表（纯函数，便于单测）。"""
    out: List[Dict[str, Any]] = []
    seen = set()
    for r in rows or []:
        name = _norm(r.get("text") or r.get("name") or "")
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        if len(name) > 80:
            name = name[:80]
        rect = list(r.get("rect") or [0, 0, 0, 0])[:4]
        try:
            rect = [int(x) for x in rect]
        except Exception:
            rect = [0, 0, 0, 0]
        cls = _norm(r.get("cls") or r.get("kind") or "")
        out.append({
            "name": name,
            "control_id": f"{cls or 'ctrl'}#{r.get('idx', len(out))}",
            "enabled": bool(r.get("enabled", True)),
            "value": r.get("value") if r.get("value") is not None else name,
            "rect": rect,
            "kind": cls or "control",
            "source": r.get("source") or "uia",
        })
        if len(out) >= max(1, int(limit)):
            break
    return out


def _windows_impl(max_windows: int, max_children: int) -> Dict[str, Any]:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    LP = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def text_of(hwnd) -> str:
        try:
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return ""
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            return buf.value
        except Exception:
            return ""

    def class_of(hwnd) -> str:
        try:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, buf, 256)
            return buf.value
        except Exception:
            return ""

    def rect_of(hwnd) -> List[int]:
        try:
            r = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(r)):
                return [int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)]
        except Exception:
            pass
        return [0, 0, 0, 0]

    def enum_children(hwnd) -> List[int]:
        found: List[int] = []

        def cb(h, _lp):
            found.append(h)
            return True

        try:
            user32.EnumChildWindows(hwnd, LP(cb), 0)
        except Exception:
            pass
        return found

    def enum_top() -> List[int]:
        found: List[int] = []

        def cb(h, _lp):
            found.append(h)
            return True

        try:
            user32.EnumWindows(LP(cb), 0)
        except Exception:
            pass
        return found

    fg = 0
    try:
        fg = int(user32.GetForegroundWindow())
    except Exception:
        fg = 0

    rows: List[Dict[str, Any]] = []
    windows: List[Dict[str, Any]] = []
    idx = 0

    tops = [fg] if fg else []
    for h in enum_top():
        if h not in tops:
            tops.append(h)
    for h in tops:
        if len(windows) >= max_windows:
            break
        try:
            if not user32.IsWindowVisible(h):
                continue
        except Exception:
            continue
        title = _norm(text_of(h))
        if not title:
            continue
        cls = class_of(h)
        rect = rect_of(h)
        windows.append({"title": title, "hwnd": int(h), "rect": rect,
                        "foreground": int(h) == fg})
        if int(h) == fg or len(windows) <= 2:
            rows.append({"text": title, "cls": cls, "rect": rect, "idx": idx,
                         "enabled": True, "source": "uia-win"})
            idx += 1

    if fg:
        for h in enum_children(fg)[:max_children]:
            try:
                if not user32.IsWindowVisible(h):
                    continue
            except Exception:
                pass
            name = _norm(text_of(h))
            cls = class_of(h)
            if not name:
                # 没有文字就把类名当名字，至少能证明这个控件存在
                name = cls
            if not name:
                continue
            rows.append({"text": name, "cls": cls, "rect": rect_of(h), "idx": idx,
                         "enabled": bool(user32.IsWindowEnabled(h)), "source": "uia"})
            idx += 1

    fg_title = _norm(text_of(fg)) if fg else ""
    return {"ok": bool(rows), "windows": windows, "elements": make_elements(rows),
            "foreground": fg_title, "reason": "" if rows else "前台窗口没有可读控件"}


def capture(max_windows: int = MAX_WINDOWS, max_children: int = MAX_CHILDREN) -> Dict[str, Any]:
    """读取当前屏幕的窗口/控件结构；失败一律返回 ok=False，不抛异常。"""
    if os.name != "nt":
        return {"ok": False, "reason": "窗口树仅 Windows 可用", "windows": [], "elements": []}
    try:
        return _windows_impl(max_windows, max_children)
    except Exception as e:  # 被安全软件拦截、无桌面会话等
        return {"ok": False, "reason": f"窗口树采集失败：{e}", "windows": [], "elements": []}
