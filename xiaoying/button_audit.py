"""按钮体检：点下去必须有反应，哪怕是"这个还没接线"。

用户的原话是"不要是一个放在那里的模型，点击了不响应"。Tk 里这种按钮有两种成因：

1. `command` 压根是空的（历史占位按钮，界面留下了、逻辑没接）；
2. `command` 里抛异常，而 `glass.GlassButton._on_release` 把异常吞了——
   现象就是"点了一下，屏幕什么都没发生"，日志里也查不到。

本模块做两件事：`find_dead(root)` 找出没人接线的按钮；`wire(root, on_hit)`
给它们接一个兜底回调，点了至少给出"这个按钮还没接线，已记录"的反馈。
视觉上不动任何像素：只挂回调，不改配置、不改布局。
"""
from __future__ import annotations

from typing import Any, Dict, List

from . import app_log
from . import swallow

_WALK_LIMIT = 4000  # 控件树安全上限，防止极端情况下无限递归


def _text_of(w: Any) -> str:
    """按钮上显示的字；取不到就用控件路径兜底，方便在日志里定位。"""
    for getter in ("cget",):
        try:
            t = w.cget("text")
            if str(t).strip():
                return str(t).strip()[:24]
        except Exception as e:
            swallow.note("button_audit:_text_of:" + getter, e)
    try:
        t = getattr(w, "_text", "")
        if str(t).strip():
            return str(t).strip()[:24]
    except Exception as e:
        swallow.note("button_audit:_text_of:_text", e)
    return "?"


def _has_instance_binding(w: Any) -> bool:
    for seq in ("<Button-1>", "<ButtonRelease-1>", "<ButtonPress-1>"):
        try:
            if str(w.bind(seq) or "").strip():
                return True
        except Exception as e:
            swallow.note("button_audit:_has_instance_binding", e)
    return False


def _is_dead(w: Any) -> bool:
    """这个控件算不算"点了没反应"。只看按钮类，画布/标签一律不碰。"""
    try:
        cls = str(w.winfo_class())
    except Exception as e:
        swallow.note("button_audit:_is_dead:class", e)
        return False
    if cls in ("Canvas",):
        # 玻璃按钮是 Canvas 子类，看它自己的 _command
        if hasattr(w, "_command") and hasattr(w, "_on_release"):
            if getattr(w, "_state", "normal") == "disabled":
                return False
            return getattr(w, "_command", None) is None
        return False
    if cls not in ("Button", "TButton", "Menubutton", "TMenubutton"):
        return False
    if cls in ("Menubutton", "TMenubutton"):
        # 下拉菜单类按钮真正的接线是 menu，不是 command；
        # 只要挂了菜单就算活的（以前把「更多 ⌄」误报成未接线）。
        try:
            if str(w.cget("menu") or "").strip():
                return False
        except Exception as e:
            swallow.note("button_audit:_is_dead:menu", e)
    try:
        cmd = str(w.cget("command") or "").strip()
    except Exception as e:
        swallow.note("button_audit:_is_dead:cget", e)
        cmd = ""
    if cmd:
        return False
    return not _has_instance_binding(w)


def find_dead(root: Any) -> List[Dict[str, str]]:
    """广度遍历控件树，返回 [{path, text, cls}]。永不抛。"""
    out: List[Dict[str, str]] = []
    stack = [root]
    seen = 0
    while stack and seen < _WALK_LIMIT:
        w = stack.pop()
        seen += 1
        try:
            if _is_dead(w):
                out.append(
                    {
                        "path": str(w),
                        "text": _text_of(w),
                        "cls": str(w.winfo_class()),
                    }
                )
            stack.extend(w.winfo_children())
        except Exception as e:
            swallow.note("button_audit:find_dead", e)
    return out


def wire(root: Any, on_hit: Any = None) -> List[Dict[str, str]]:
    """给死按钮接兜底：点了调用 on_hit(text)，并写日志。返回被接线的清单。"""
    dead = find_dead(root)
    for item in dead:
        w = item.get("path")
        text = item.get("text") or "?"
        if not w:
            continue
        try:
            target = _resolve(root, w)
            if target is None:
                continue
            _attach(target, text, on_hit)
        except Exception as e:
            swallow.note("button_audit:wire", e)
    if dead:
        # 只写数量没法定位，把按钮文字一起记下来，方便回查是哪颗漏接了
        names = "、".join(sorted({(i.get("text") or "?") for i in dead}))
        app_log.info("button-audit", "发现 %d 个未接线按钮，已接兜底提示：%s" % (len(dead), names))
    return dead


def _resolve(root: Any, path: str) -> Any:
    """按控件路径找回控件（不用 nav 递归猜）。"""
    try:
        import tkinter as tk

        w = root.nametowidget(path) if hasattr(root, "nametowidget") else None
        return w if isinstance(w, (tk.Misc,)) else None
    except Exception as e:
        swallow.note("button_audit:_resolve", e)
        return None


def _attach(w: Any, text: str, on_hit: Any) -> None:
    def _handler() -> None:
        app_log.info("button-audit", "点了未接线按钮：%s" % text)
        if callable(on_hit):
            on_hit(text)

    if hasattr(w, "_command") and hasattr(w, "_on_release"):
        w._command = _handler
        return
    w.configure(command=_handler)


def summary(dead: List[Dict[str, str]]) -> str:
    if not dead:
        return "按钮体检：全部按钮都有接线"
    names = "、".join(d.get("text") or "?" for d in dead[:6])
    more = "" if len(dead) <= 6 else " 等 %d 个" % len(dead)
    return "按钮体检：%d 个未接线（%s%s）" % (len(dead), names, more)