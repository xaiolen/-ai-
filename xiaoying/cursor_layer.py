# -*- coding: utf-8 -*-
"""屏幕上可见的光标层（多光标 agent 演示效果）。

用户要的三件事，全部在这里实现：

1. **前端可见**：不靠系统鼠标，用一层无边框透明窗口把"箭头光标"画在屏幕上，
   盖在小莹窗口之上，鼠标真指针不受影响（窗口整体点击穿透）。
2. **干活有目的性**：不随机乱飞。每次 `fan()` 都把一批真实 UI 坐标（按钮、
   图表、表格行）当目标，光标从聚集点出发、各自奔向自己的目标，到位后闪一下
   落点光环（等于"我点了这里"），所以看起来是在按顺序操作界面。
3. **不干时收拢到一个点**：任务结束后所有光标缩回锚点、合并成一只，
   只剩一点点呼吸式微动。

用法（在 UI 里）：
    from .cursor_layer import cursor_layer
    cursor_layer.attach(root)                       # 一次性，失败也只是不显示
    cursor_layer.fan(pts, purpose="采集")            # pts = 屏幕坐标 [(x,y), ...]
    cursor_layer.idle()                             # 收工归位
"""
from __future__ import annotations

import math
import os
import random
import threading
import time
import tkinter as tk
from typing import List, Optional, Sequence, Tuple

# 标准箭头指针轮廓（以热点尖端为原点，向右下展开），造型对齐系统原生指针：
# 尖三角 + 尾部缺口，不用那种单薄的三角鳍。
_ARROW = (
    (0.0, 0.0), (0.0, 16.6), (4.6, 13.4), (7.4, 19.8), (10.8, 18.2),
    (7.9, 12.0), (13.2, 11.6),
)
_PALETTE = ("#2F80ED", "#9B51E0", "#27AE60", "#F29900", "#EB5757",
            "#56CCF2", "#FF6B9D", "#6C5CE7", "#1ABC9C", "#E8B44A")
_OUTLINE = "#0E1522"
_TICK_MS = 28


class _Cursor:
    __slots__ = ("x", "y", "vx", "vy", "tx", "ty", "color", "trail",
                 "ripple", "k", "damp", "scale", "slot", "done_at", "delay")

    def __init__(self, slot: int) -> None:
        self.x = 0.0
        self.y = 0.0
        self.vx = 0.0
        self.vy = 0.0
        self.tx = 0.0
        self.ty = 0.0
        self.color = _PALETTE[slot % len(_PALETTE)]
        self.trail: List[Tuple[float, float]] = []
        self.ripple = 0.0        # 落点光环进度 0..1，0 表示没有
        self.k = 0.0105          # 弹簧刚度（越大越"灵敏"）
        self.damp = 0.80
        self.scale = 1.0
        self.slot = slot
        self.done_at = 0.0
        self.delay = 0.0


class CursorLayer:
    """透明覆盖窗 + 光标物理动画。任何异常都静默降级，绝不影响主程序。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._win: Optional[tk.Toplevel] = None
        self._cv: Optional[tk.Canvas] = None
        self._root: Optional[tk.Misc] = None
        self._cursors: List[_Cursor] = []
        self._rng = random.Random(20261129)
        self._job = None
        self._phase = "off"        # off / idle / active
        self._last_active = 0.0
        self._idle_after = 2.4     # 多久没活干就收拢
        self._anchor = (0, 0)      # 屏幕坐标，收拢点
        self._origin = (0, 0)      # 覆盖窗左上角（屏幕坐标）
        self._size = (1, 1)
        self._enabled = True
        self._count = 8
        self._purpose = ""
        self._visible = True
        self._root_box = None
        self._queue: List[Tuple[float, float]] = []
        self._queued_at = 0.0

    # ------------------------------------------------------------------ 建窗
    def attach(self, root: tk.Misc, count: int = 8) -> bool:
        """建透明覆盖窗。返回是否成功；失败只记状态，不抛异常。"""
        with self._lock:
            if not self._enabled:
                return False
            if self._win is not None:
                try:
                    if self._win.winfo_exists():
                        self._sync_geometry()
                        return True
                except Exception:
                    pass
            try:
                r = root.winfo_toplevel()
                w = tk.Toplevel(r)
                self._win = w
                w.overrideredirect(True)
                w.configure(bg="#010203", highlightthickness=0, bd=0)
                try:
                    w.wm_attributes("-transparentcolor", "#010203")
                except Exception:
                    pass
                try:
                    w.wm_attributes("-topmost", True)
                except Exception:
                    pass
                self._cv = tk.Canvas(w, bg="#010203", highlightthickness=0, bd=0)
                self._cv.pack(fill="both", expand=True)
                self._root = r
                self._count = max(1, min(12, int(count or 8)))
                self._build_cursors()
                self._sync_geometry()
                self._click_through(w)
                w.update_idletasks()
                for c in self._cursors:
                    c.x = c.tx = float(self._anchor[0])
                    c.y = c.ty = float(self._anchor[1])
                self._phase = "idle"
                self._paint()
                self._schedule()
                return True
            except Exception:
                self._win = None
                self._cv = None
                return False

    def _click_through(self, win: tk.Toplevel) -> None:
        """extern style: 透明穿透 + 不抢焦点 + 工具窗，保证不挡真鼠标点击。"""
        try:
            import ctypes
            from ctypes import wintypes
            u = ctypes.windll.user32
            hwnd = u.GetParent(win.winfo_id()) or win.winfo_id()
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            WS_EX_NOACTIVATE = 0x08000000
            WS_EX_TOOLWINDOW = 0x00000080
            cur = u.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)
            u.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE,
                             cur | WS_EX_LAYERED | WS_EX_TRANSPARENT
                             | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        except Exception:
            pass

    def _build_cursors(self) -> None:
        self._cursors = [_Cursor(i) for i in range(self._count)]
        # 弹簧随机化，让同一批目标也有先后快慢，看起来像多只独立 agent
        for c in self._cursors:
            c.k = self._rng.uniform(0.017, 0.026)
            c.damp = self._rng.uniform(0.78, 0.84)
            c.scale = self._rng.uniform(0.86, 1.06)
            c.trail = []

    def detach(self) -> None:
        with self._lock:
            if self._job is not None:
                try:
                    self._win.after_cancel(self._job)
                except Exception:
                    pass
                self._job = None
            if self._win is not None:
                try:
                    self._win.destroy()
                except Exception:
                    pass
            self._win = None
            self._cv = None
            self._phase = "off"

    def set_visible(self, visible: bool) -> None:
        """主窗口失焦时藏起来，别让箭头浮到别的软件上去。"""
        with self._lock:
            self._visible = bool(visible)
            self._sync_shown()

    # ------------------------------------------------------------------ 几何
    def _sync_geometry(self) -> None:
        """覆盖窗贴合主窗口（外扩 40px，给散开留空间）。窗口没动就直接返回。"""
        try:
            r = self._root
            if r is None:
                return
            if not r.winfo_viewable():
                # 最小化/隐藏时把覆盖层也藏起来，别在桌面上留下一串箭头
                if self._win is not None and self._win.winfo_viewable():
                    self._win.withdraw()
                return
            box = (r.winfo_rootx(), r.winfo_rooty(),
                   r.winfo_width(), r.winfo_height())
            if box == getattr(self, "_root_box", None) and self._win is not None:
                return
            self._root_box = box
            x = box[0] - 40
            y = box[1] - 40
            w = max(320, box[2] + 80)
            h = max(240, box[3] + 80)
            self._origin = (x, y)
            self._size = (w, h)
            self._anchor = (x + int(w * 0.5), y + int(h * 0.62))
            self._win.geometry(f"{w}x{h}+{x}+{y}")
            self._sync_shown()
        except Exception:
            pass

    def _sync_shown(self) -> None:
        try:
            w = self._win
            if w is not None and self._visible and not w.winfo_viewable():
                w.deiconify()
                w.lift()
            elif w is not None and not self._visible and w.winfo_viewable():
                w.withdraw()
        except Exception:
            pass

    def _to_canvas(self, sx: float, sy: float) -> Tuple[float, float]:
        return sx - self._origin[0], sy - self._origin[1]

    # ------------------------------------------------------------------ 触发
    def fan(self, points: Sequence[Tuple[float, float]], purpose: str = "",
            hold: float = 1.6) -> None:
        """把一批屏幕坐标当目标，光标散开去各自的目标。"""
        with self._lock:
            if not self._enabled or self._win is None:
                return
            pts = [(float(p[0]), float(p[1])) for p in points if p]
            if not pts:
                return
            self._sync_geometry()
            self._purpose = purpose
            self._phase = "active"
            self._last_active = time.time()
            n = len(self._cursors)
            # 目标不够就按顺序补，够就轮转取；每只加一点偏移避免完全重叠
            for i, c in enumerate(self._cursors):
                tx, ty = pts[i % len(pts)]
                jx = self._rng.uniform(-7.0, 7.0)
                jy = self._rng.uniform(-5.0, 5.0)
                c.tx, c.ty = tx + jx, ty + jy
                c.delay = 0.0
                c.ripple = 0.0
                c.done_at = 0.0
            self._paint()
            self._schedule()

    def burst(self, point: Tuple[float, float], n: int = 4,
              purpose: str = "") -> None:
        """围绕一个点散开再收回（适合"刷新了一下"这种小动作）。"""
        cx, cy = float(point[0]), float(point[1])
        pts = []
        for k in range(max(1, n)):
            a = math.radians(-90 + k * (360.0 / max(1, n)))
            pts.append((cx + math.cos(a) * 34.0, cy + math.sin(a) * 22.0))
        self.fan(pts, purpose=purpose)

    def idle(self, hard: bool = False) -> None:
        """收工：全部缩回锚点合成一只。"""
        with self._lock:
            if self._win is None:
                return
            self._sync_geometry()
            ax, ay = self._anchor
            for c in self._cursors:
                c.tx = float(ax)
                c.ty = float(ay)
                c.ripple = 0.0
            self._phase = "idle"
            self._last_active = 0.0
            if hard:
                for c in self._cursors:
                    c.x = c.tx
                    c.y = c.ty
                    c.vx = c.vy = 0.0
                    c.trail = []
            self._paint()
            self._schedule()

    @property
    def active(self) -> bool:
        return self._phase == "active"

    def attached(self) -> bool:
        try:
            return self._win is not None and self._win.winfo_exists()
        except Exception:
            return False

    # ------------------------------------------------------------------ 动画
    def _schedule(self) -> None:
        if self._win is None:
            return
        if self._job is not None:
            return
        try:
            self._job = self._win.after(_TICK_MS, self._tick)
        except Exception:
            self._job = None

    def _tick(self) -> None:
        self._job = None
        if self._win is None:
            return
        try:
            if not self._win.winfo_exists():
                return
        except Exception:
            self._win = None
            return
        try:
            self._sync_geometry()
        except Exception:
            pass
        dt = _TICK_MS / 1000.0
        settled = True
        for c in self._cursors:
            dx = c.tx - c.x
            dy = c.ty - c.y
            dist = math.hypot(dx, dy)
            if dist > 0.6:
                settled = False
                c.vx += dx * c.k
                c.vy += dy * c.k
                c.vx *= c.damp
                c.vy *= c.damp
                # 限速，别一帧飞过半个屏幕（灵敏度高但看得清轨迹）
                sp = math.hypot(c.vx, c.vy)
                cap = 18.0
                if sp > cap:
                    c.vx *= cap / sp
                    c.vy *= cap / sp
                c.x += c.vx
                c.y += c.vy
                if c.trail and math.hypot(c.x - c.trail[-1][0],
                                          c.y - c.trail[-1][1]) < 2.0:
                    pass
                else:
                    c.trail.append((c.x, c.y))
                    if len(c.trail) > 5:
                        c.trail.pop(0)
            else:
                c.x, c.y = c.tx, c.ty
                c.vx = c.vy = 0.0
                if self._phase == "active":
                    if c.done_at <= 0.0:
                        c.done_at = time.time()
                        c.ripple = 0.001     # 到位闪一下落点
                    else:
                        c.ripple = 0.0
            if c.ripple > 0.0:
                c.ripple += dt * 2.6
                if c.ripple >= 1.0:
                    c.ripple = 0.0
        # 空闲太久 -> 收拢
        if (self._phase == "active" and settled and self._last_active
                and time.time() - self._last_active > self._idle_after):
            self._phase = "idle"
            ax, ay = self._anchor
            for c in self._cursors:
                c.tx, c.ty = float(ax), float(ay)
        # 收拢到底：全部钉死在锚点，真正叠成一个箭头（不再弹簧残留几像素抖动）
        if self._phase == "idle":
            ax, ay = self._anchor
            if all(abs(c.x - ax) < 5.0 and abs(c.y - ay) < 5.0 for c in self._cursors):
                for c in self._cursors:
                    c.x = c.tx = float(ax)
                    c.y = c.ty = float(ay)
                    c.vx = c.vy = 0.0
                    c.trail = []
                settled = True
        self._paint()
        gap = _TICK_MS if (self._phase == "active" or not settled) else 120
        try:
            self._job = self._win.after(gap, self._tick)
        except Exception:
            self._job = None

    # ------------------------------------------------------------------ 绘制
    def _paint(self) -> None:
        cv = self._cv
        if cv is None:
            return
        try:
            cv.delete("all")
        except Exception:
            return
        ax, ay = self._to_canvas(*self._anchor)
        coalesced = self._phase == "idle" and all(
            abs(c.x - self._anchor[0]) < 1.6 and abs(c.y - self._anchor[1]) < 1.6
            for c in self._cursors)
        # 收拢态：只画一只（其余已经叠在同一点，画了也看不出来，还省开销）
        draw_list = self._cursors[:1] if coalesced else self._cursors
        for c in draw_list:
            cx, cy = self._to_canvas(c.x, c.y)
            # 拖尾：几段渐弱的短线，强调"从哪飞过来"
            if len(c.trail) >= 2:
                for i in range(len(c.trail) - 1):
                    x1, y1 = self._to_canvas(*c.trail[i])
                    x2, y2 = self._to_canvas(*c.trail[i + 1])
                    if math.hypot(x2 - x1, y2 - y1) < 3.0:
                        continue
                    st = ("gray12", "gray25", "gray50", "gray75")[
                        max(0, min(3, i + len(c.trail) - 5))]
                    cv.create_line(x1, y1, x2, y2, fill=c.color, width=1,
                                   stipple=st)
            # 落点光环
            if c.ripple > 0.0:
                rr = 3.0 + c.ripple * 15.0
                st = "gray50" if c.ripple < 0.5 else "gray25"
                cv.create_oval(cx - rr, cy - rr, cx + rr, cy + rr,
                               outline=c.color, width=2, stipple=st)
            # 箭头本体：先垫一层淡阴影，再画彩色主体 + 深色描边，任何背景上都立得住
            s = 1.55 * c.scale
            if coalesced:
                s *= 1.12
            body = [(cx + px * s, cy + py * s) for px, py in _ARROW]
            shadow = [(cx + px * s + 2.2, cy + py * s + 3.0) for px, py in _ARROW]
            cv.create_polygon(shadow, fill="#0B1220", outline="", stipple="gray12")
            cv.create_polygon(body, fill=c.color, outline=_OUTLINE, width=1.4)
        if coalesced:
            # 收拢点上加一层很淡的呼吸光，表明"待命中"
            beat = 0.5 + 0.5 * math.sin(time.time() * 1.6)
            rr = 7.0 + beat * 3.0
            cv.create_oval(ax - rr, ay - rr, ax + rr, ay + rr,
                           outline="#0A84FF", width=1, stipple="gray25")


cursor_layer = CursorLayer()
