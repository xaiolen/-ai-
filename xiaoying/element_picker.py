# -*- coding: utf-8 -*-
"""可视化元素拾取器 + 元素库。

流程：
1. 截取整个虚拟桌面；
2. 全屏半透明画布，鼠标拖拽框选目标控件；
3. 用 Windows UIA 读取控件 Name / AutomationId / ClassName / ControlType；
4. 生成稳定选择器，保存到 runtime/elements.json；
5. 可一键插入「点击元素 / 输入内容」步骤。

坐标均为物理像素（screen.ensure_dpi 已开启 DPI 感知）。
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import ROOT
from .screen import capture

STORE_PATH = ROOT / "runtime" / "elements.json"
_LOCK = threading.Lock()


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class ElementStore:
    """元素库持久化（单文件 JSON，原子写）。"""

    def __init__(self, path: Path = STORE_PATH):
        self.path = Path(path)

    def _read(self) -> List[Dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def list(self) -> List[Dict[str, Any]]:
        with _LOCK:
            return self._read()

    def get(self, eid: str) -> Optional[Dict[str, Any]]:
        for e in self.list():
            if e.get("id") == eid:
                return e
        return None

    def add(self, item: Dict[str, Any]) -> Dict[str, Any]:
        with _LOCK:
            data = self._read()
            eid = item.get("id") or ("el_" + uuid.uuid4().hex[:10])
            item = dict(item)
            item["id"] = eid
            item.setdefault("created", time.strftime("%Y-%m-%d %H:%M:%S"))
            item.setdefault("hits", 0)
            data.append(item)
            _atomic_write(self.path, json.dumps(data, ensure_ascii=False, indent=2))
            return item

    def touch(self, eid: str) -> None:
        with _LOCK:
            data = self._read()
            for e in data:
                if e.get("id") == eid:
                    e["hits"] = int(e.get("hits") or 0) + 1
                    e["last_used"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    break
            _atomic_write(self.path, json.dumps(data, ensure_ascii=False, indent=2))

    def delete(self, eid: str) -> bool:
        with _LOCK:
            data = self._read()
            keep = [e for e in data if e.get("id") != eid]
            if len(keep) == len(data):
                return False
            _atomic_write(self.path, json.dumps(keep, ensure_ascii=False, indent=2))
            return True


def _safe(fn, default=""):
    try:
        v = fn()
        return v if v is not None else default
    except Exception:
        return default


def _rect_tuple(c) -> Optional[Tuple[int, int, int, int]]:
    try:
        r = c.BoundingRectangle
        return int(r.left), int(r.top), int(r.right), int(r.bottom)
    except Exception:
        return None


def _top_window(c):
    try:
        top = c.GetTopLevelControl()
        if top:
            return top
    except Exception:
        pass
    cur = c
    for _ in range(20):
        try:
            p = cur.GetParentControl()
        except Exception:
            p = None
        if not p:
            return cur
        cur = p
    return cur


def probe_element(x: int, y: int, box: Optional[Tuple[int, int, int, int]] = None) -> Dict[str, Any]:
    """读取屏幕坐标处的 UIA 控件，失败时返回坐标元素。"""
    info: Dict[str, Any] = {
        "name": "",
        "automation_id": "",
        "class_name": "",
        "control_type": "",
        "value": "",
        "rect": list(box or (x, y, x, y)),
        "anchor": [int(x), int(y)],
        "source": "coord",
        "window": {},
        "index": 0,
    }
    try:
        import uiautomation as auto
        c = auto.ControlFromPoint(int(x), int(y))
        if c is None:
            raise RuntimeError("no control")
        r = _rect_tuple(c)
        if r:
            info["rect"] = [r[0], r[1], r[2], r[3]]
        info["name"] = str(_safe(lambda: c.Name, "") or "")
        info["automation_id"] = str(_safe(lambda: c.AutomationId, "") or "")
        info["class_name"] = str(_safe(lambda: c.ClassName, "") or "")
        info["control_type"] = str(_safe(lambda: c.ControlTypeName, "") or "")
        try:
            info["value"] = str(c.GetValuePattern().GetValue() or "")
        except Exception:
            pass
        top = _top_window(c)
        info["window"] = {
            "title": str(_safe(lambda: top.Name, "") or ""),
            "handle": int(_safe(lambda: top.NativeWindowHandle, 0) or 0),
            "class_name": str(_safe(lambda: top.ClassName, "") or ""),
        }
        # 只保留有效字段，避免把空值写进选择器
        info["selector"] = {
            "name": info["name"],
            "automation_id": info["automation_id"],
            "class_name": info["class_name"],
            "control_type": info["control_type"],
            "rect": info["rect"],
            "index": 0,
        }
        info["source"] = "uia" if (info["name"] or info["automation_id"] or info["class_name"]) else "coord"
    except Exception:
        info["selector"] = {"rect": info["rect"], "anchor": info["anchor"], "index": 0}
    return info


def make_element(info: Dict[str, Any], name: str = "") -> Dict[str, Any]:
    label = (name or info.get("name") or info.get("value") or "").strip()
    if not label:
        label = f"坐标元素 ({info['rect'][0]},{info['rect'][1]})"
    return {
        "id": "el_" + uuid.uuid4().hex[:10],
        "name": label[:60],
        "source": info.get("source") or "coord",
        "selector": info.get("selector") or {},
        "window": info.get("window") or {},
        "rect": info.get("rect") or [0, 0, 0, 0],
        "anchor": info.get("anchor") or [0, 0],
        "hits": 1,
    }


def start_pick(app, on_picked=None):
    """最小化主窗口 → 截全屏 → 全屏框选 → 回调元素。"""
    try:
        app.iconify()
    except Exception:
        pass
    app.after(650, lambda: _open_overlay(app, on_picked))


def make_web_element(info: Dict[str, Any]) -> Dict[str, Any]:
    text = str(info.get("text") or info.get("aria_label") or info.get("placeholder") or "").strip()
    label = text or f"网页 {info.get('tag') or '元素'}"
    sel = {k: info.get(k) for k in
           ("css", "css_path", "xpath", "text", "tag", "role", "name", "type",
            "placeholder", "aria_label", "id", "class_name", "url")}
    r = info.get("rect") or [0, 0, 0, 0]
    rect = [int(r[0]), int(r[1]), int(r[0]) + int(r[2]), int(r[1]) + int(r[3])]
    return {
        "id": "el_" + uuid.uuid4().hex[:10],
        "name": label[:60],
        "source": "web",
        "selector": sel,
        "window": {"title": str(info.get("title") or ""), "url": str(info.get("url") or "")},
        "rect": rect,
        "anchor": [rect[0], rect[1]],
        "hits": 1,
    }


def start_web_pick(app, on_picked=None):
    """在内置浏览器里点选网页元素，写入元素库并同步选择器仓库。"""
    import threading

    def work():
        try:
            from .browser import browser
            r = browser().pick_element(timeout=120)
            if not r.get("ok"):
                def failed():
                    app.deiconify()
                    app.lift()
                    app.log("网页拾取失败：" + str(r.get("error") or r), "error")
                app.after(0, failed)
                return
            item = make_web_element(r)
            saved = ElementStore().add(item)

            def done():
                try:
                    from .selector_store import get_store
                    get_store().ensure_from_element(saved)
                except Exception:
                    pass
                app.deiconify()
                app.lift()
                app.log(f"已拾取网页元素：{saved['name']}（{r.get('tag')}）", "ok")
                if on_picked:
                    on_picked(saved)
            app.after(0, done)
        except Exception as e:
            app.after(0, lambda: app.log(f"网页拾取异常：{e}", "error"))

    try:
        app.iconify()
    except Exception:
        pass
    threading.Thread(target=work, daemon=True, name="xiaoying-web-pick").start()


def web_click_step_params(item: Dict[str, Any]) -> Dict[str, Any]:
    sel = item.get("selector") or {}
    return {
        "selector_ref": item.get("id") or "",
        "selector": sel.get("css") or sel.get("css_path") or "",
        "text": "" if (sel.get("css") or sel.get("css_path")) else (sel.get("text") or ""),
        "index": 0,
        "url": (item.get("window") or {}).get("url") or "",
    }


def web_input_step_params(item: Dict[str, Any], text: str = "") -> Dict[str, Any]:
    sel = item.get("selector") or {}
    return {
        "selector_ref": item.get("id") or "",
        "selector": sel.get("css") or sel.get("css_path") or "",
        "label": sel.get("aria_label") or sel.get("placeholder") or sel.get("text") or "",
        "value": text,
        "clear": "True",
        "submit": "False",
        "url": (item.get("window") or {}).get("url") or "",
    }


def _open_overlay(app, on_picked):
    import tkinter as tk
    from PIL import ImageTk
    from . import theme

    C = theme.C
    try:
        shot = capture()
    except Exception as e:
        app.deiconify()
        app.log(f"拾取失败：截图异常 {e}", "error")
        return

    win = tk.Toplevel(app)
    win.overrideredirect(True)
    win.attributes("-topmost", True)
    try:
        win.attributes("-alpha", 0.92)
    except Exception:
        pass
    win.configure(bg="#111111")
    win.geometry(f"{shot.width}x{shot.height}{shot.left:+d}{shot.top:+d}")

    canvas = tk.Canvas(win, width=shot.width, height=shot.height, bg="#111111",
                       highlightthickness=0, cursor="crosshair")
    canvas.pack(fill="both", expand=True)
    photo = ImageTk.PhotoImage(shot.image)
    canvas.create_image(0, 0, image=photo, anchor="nw")
    canvas.photo = photo  # 防止被 GC

    bar_w = min(760, shot.width - 20)
    canvas.create_rectangle((shot.width - bar_w) // 2, 8, (shot.width + bar_w) // 2, 48,
                            fill="#111827", outline="#22c55e", width=2)
    canvas.create_text(shot.width // 2, 28,
                       text="拖拽框选目标控件 · 单击选点 · Esc / 右键取消",
                       fill="#e5f7ea", font=("Microsoft YaHei", 12, "bold"))

    state = {"x": 0, "y": 0, "rect": None}
    guide = {"h": None, "v": None}

    def restore():
        try:
            win.destroy()
        except Exception:
            pass
        try:
            app.deiconify()
            app.lift()
        except Exception:
            pass

    def on_press(e):
        state["x"], state["y"] = e.x, e.y
        if state["rect"]:
            canvas.delete(state["rect"])
        state["rect"] = canvas.create_rectangle(e.x, e.y, e.x, e.y,
                                                outline="#ff4d4f", width=3, fill="")

    def on_drag(e):
        if state["rect"]:
            canvas.coords(state["rect"], state["x"], state["y"], e.x, e.y)

    def finish(e):
        x1, y1 = min(state["x"], e.x), min(state["y"], e.y)
        x2, y2 = max(state["x"], e.x), max(state["y"], e.y)
        if x2 - x1 < 6 or y2 - y1 < 6:
            x1, y1 = e.x - 8, e.y - 8
            x2, y2 = e.x + 8, e.y + 8
        sx1, sy1 = shot.left + x1, shot.top + y1
        sx2, sy2 = shot.left + x2, shot.top + y2
        cx, cy = (sx1 + sx2) // 2, (sy1 + sy2) // 2

        # 先恢复主窗口，避免拾取结果被遮住
        restore()
        try:
            info = probe_element(cx, cy, (sx1, sy1, sx2, sy2))
            item = make_element(info)
            item["rect"] = [sx1, sy1, sx2, sy2]
            item["anchor"] = [cx, cy]
            if info.get("source") == "uia" and info.get("name"):
                item["name"] = info["name"][:60]
            elif info.get("value"):
                item["name"] = str(info["value"])[:60]
            store = ElementStore()
            saved = store.add(item)
            try:
                from .selector_store import get_store
                get_store().ensure_from_element(saved)
            except Exception:
                pass
            app.log(f"已拾取：{saved['name']}（{saved['source']}）", "ok")
            if on_picked:
                on_picked(saved)
        except Exception as ex:
            app.log(f"拾取失败：{ex}", "error")

    canvas.bind("<ButtonPress-1>", on_press)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", finish)
    canvas.bind("<Button-3>", lambda e: restore())
    win.bind("<Escape>", lambda e: restore())
    win.focus_force()
    try:
        canvas.focus_set()
    except Exception:
        pass


def selector_for_step(item: Dict[str, Any]) -> Dict[str, Any]:
    """把元素库条目变成 yingdao_run 需要的 element 参数。"""
    sel = dict(item.get("selector") or {})
    sel["rect"] = item.get("rect") or sel.get("rect") or []
    sel["anchor"] = item.get("anchor") or sel.get("anchor") or []
    sel.setdefault("index", 0)
    return sel


def click_step_params(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "block": "win32.element.click",
        "selector_ref": item.get("id") or "",
        "window": item.get("window") or {},
        "element": selector_for_step(item),
        "clicks": "click",
        "button": "left",
        "keys": "null",
        "delay_after": 0.2,
        "anchor_type": "center",
        "offset_x": 0,
        "offset_y": 0,
        "move_mouse": "True",
        "simulate": "True",
        "timeout": 10,
    }


def input_step_params(item: Dict[str, Any], text: str = "") -> Dict[str, Any]:
    return {
        "block": "win32.element.input",
        "selector_ref": item.get("id") or "",
        "window": item.get("window") or {},
        "element": selector_for_step(item),
        "text": text,
        "append": "False",
        "simulate": "True",
        "save_to_clipboard": "False",
        "input_type": "automatic",
        "contains_hotkey": "False",
        "force_ime_ENG": "False",
        "send_key_delay": 20,
        "delay_after": 0.2,
        "click_before_input": "True",
        "anchor_type": "center",
        "offset_x": 0,
        "offset_y": 0,
        "timeout": 10,
    }


def coord_click_params(item: Dict[str, Any], text: str = "") -> Dict[str, Any]:
    rect = item.get("rect") or [0, 0, 0, 0]
    x, y = (int(rect[0]) + int(rect[2])) // 2, (int(rect[1]) + int(rect[3])) // 2
    if item.get("source") == "ocr" and text:
        return {"type": "click_text", "text": text}
    return {"type": "click_at", "x": x, "y": y, "button": "left", "double": "False"}
