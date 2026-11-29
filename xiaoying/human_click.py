# -*- coding: utf-8 -*-
"""真人鼠标点击桥（把"隐藏式 DOM 点击"换成"看得见的鼠标走位 + 真点击"）。

做三件事：
1. 问内置浏览器宿主要坐标：`geom`（WebView2 控件的屏幕矩形 + 系统 DPI）、
   `probe`（目标元素在视口里的 CSS 坐标，会先 scrollIntoView）。
2. 把 CSS 坐标换算成物理屏幕坐标（考虑窗口位置 / 缩放 / DPI）。
3. 先让屏幕光标层（cursor_layer）看得见地飞过去，再让系统物理光标
   分两段带缓动地移到位、真点一下；点不到/坐标不合理就返回 False，
   调用方回落原来那套 DOM 点击，绝不因为"要好看"而点错。

配置（config.json）：
    "swarm": {"human_click": true, "click_scale": 0}    # click_scale=0 表示按 DPI 自动算
"""
from __future__ import annotations

import random
import threading
import time
from typing import Any, Dict, Optional, Tuple

from .browser import browser
from .config import load_config
from .cursor_layer import cursor_layer
from .input import pg

_CFG_LOCK = threading.Lock()
_CFG_CACHE: Tuple[float, Dict[str, Any]] = (0.0, {})
_GEOM_LOCK = threading.Lock()
_GEOM_CACHE: Tuple[float, Dict[str, Any]] = (0.0, {})

_GEOM_TTL = 1.5          # 窗口位置缓存，避免每次点击都问一遍宿主
_CFG_TTL = 2.0

# 两次走位的时间（秒）：看得出"手在移动"，又不至于拖慢采集
_SEG1 = 0.16
_SEG2 = 0.18
_CLICK_GAP = 0.05


def _cfg() -> Dict[str, Any]:
    global _CFG_CACHE
    now = time.time()
    if now - _CFG_CACHE[0] < _CFG_TTL and _CFG_CACHE[1]:
        return _CFG_CACHE[1]
    with _CFG_LOCK:
        if now - _CFG_CACHE[0] < _CFG_TTL and _CFG_CACHE[1]:
            return _CFG_CACHE[1]
        try:
            raw = load_config() or {}
        except Exception:
            raw = {}
        sw = dict(raw.get("swarm") or {})
        _CFG_CACHE = (now, sw)
        return sw


def enabled() -> bool:
    """真人点击开关，默认开；配置里写 false 就退回 DOM 点击。"""
    sw = _cfg()
    v = sw.get("human_click", True)
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "no", "off", "关")
    return bool(v)


def _geom() -> Dict[str, Any]:
    """WebView2 控件的屏幕矩形；1.5 秒内复用，窗口一动就立刻失效。"""
    global _GEOM_CACHE
    now = time.time()
    if now - _GEOM_CACHE[0] < _GEOM_TTL and _GEOM_CACHE[1]:
        return _GEOM_CACHE[1]
    with _GEOM_LOCK:
        if now - _GEOM_CACHE[0] < _GEOM_TTL and _GEOM_CACHE[1]:
            return _GEOM_CACHE[1]
        try:
            g = browser().geom() or {}
        except Exception:
            g = {}
        if g.get("ok"):
            _GEOM_CACHE = (now, g)
        return g


def invalidate() -> None:
    """窗口移动/缩放后由调用方清缓存。"""
    global _GEOM_CACHE
    _GEOM_CACHE = (0.0, {})


def screen_point(css_x: float, css_y: float, inner_w: float, inner_h: float) -> Optional[Tuple[int, int]]:
    """CSS 视口坐标 → 物理屏幕坐标；算不出来或越界返回 None。"""
    g = _geom()
    if not g.get("ok"):
        return None
    w = float(g.get("w") or 0)
    h = float(g.get("h") or 0)
    if w <= 2 or h <= 2 or inner_w <= 2 or inner_h <= 2:
        return None
    # 控件尺寸 / 视口尺寸 = 一个 CSS 像素在控件里占多少（含页面缩放）
    kx = w / float(inner_w)
    ky = h / float(inner_h)
    # DPI 换算：宿主进程是 DPI-unaware（坐标按 96dpi 算），主程序是 aware 的
    sw = _cfg()
    try:
        manual = float(sw.get("click_scale") or 0)
    except Exception:
        manual = 0.0
    k_dpi = manual if manual > 0 else (float(g.get("dpi") or 96) / 96.0)
    px = int(round(float(g.get("x") or 0) + css_x * kx * k_dpi))
    py = int(round(float(g.get("y") or 0) + css_y * ky * k_dpi))
    try:
        sw_px = int(pg().size()[0])
        sw_py = int(pg().size()[1])
    except Exception:
        sw_px, sw_py = 0, 0
    if sw_px and sw_py and (px < 0 or py < 0 or px > sw_px or py > sw_py):
        return None
    return px, py


def _move_and_click(px: int, py: int) -> bool:
    """看得见地走过去再真点击：两段缓动 + 微抖动，像人手的路径。"""
    py_g = pg()
    try:
        # 覆盖层先飞过去（它是被看见的那只手）
        cursor_layer.task_point(px, py)
        try:
            sx, sy = py_g.position()
        except Exception:
            sx, sy = px, py
        mx = sx + (px - sx) * 0.68 + random.uniform(-5.0, 5.0)
        my = sy + (py - sy) * 0.52 + random.uniform(-5.0, 5.0)
        py_g.moveTo(int(mx), int(my), duration=_SEG1, tween=py_g.easeInOutQuad)
        time.sleep(0.03)
        py_g.moveTo(int(px), int(py), duration=_SEG2, tween=py_g.easeInOutQuad)
        time.sleep(_CLICK_GAP)
        py_g.click()
        return True
    except Exception:
        return False


def click_css(css_x: float, css_y: float, inner_w: float, inner_h: float) -> bool:
    pt = screen_point(css_x, css_y, inner_w, inner_h)
    if not pt:
        return False
    return _move_and_click(pt[0], pt[1])


def click_target(text: str = "", selector: str = "", index: int = 0,
                 purpose: str = "") -> bool:
    """按文本/选择器找元素 → 真人点击；找不到返回 False 交调用方回落。"""
    if not enabled():
        return False
    try:
        pr = browser().probe(text=text, selector=selector, index=index) or {}
    except Exception:
        return False
    if not pr.get("ok"):
        return False
    if pr.get("reason"):
        return False
    try:
        ok = click_css(float(pr.get("x") or 0), float(pr.get("y") or 0),
                       float(pr.get("innerW") or 0), float(pr.get("innerH") or 0))
    except Exception:
        ok = False
    if ok and purpose:
        try:
            from .mouse_swarm import swarm
            with swarm().pointer(purpose) as p:
                p.record(f"真人点击「{pr.get('text') or text or selector}」")
        except Exception:
            pass
    return ok
