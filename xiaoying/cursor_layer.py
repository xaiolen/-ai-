# -*- coding: utf-8 -*-
"""屏幕可见光标层（AI 代操作的"手"）。

造型：一个纯净的小三角箭头，尾部（屁股）带一段向下弯折的短尾。
      没有拖尾、没有落点光圈、没有呼吸光——就是一只干净的光标。

运动：不再是"软绵绵"的弹簧。改用定时精确补间（easeOutCubic），
      每一段位移都有明确起止点，落点就是真实控件坐标，
      多个目标按顺序接力传递，所以看起来是"有流程、按步骤点"，
      而且到位不飘、不回弹。刷新 12ms 一帧（约 83fps），只改坐标不重建图元。

用法（在 UI 里）：
    from .cursor_layer import cursor_layer
    cursor_layer.attach(root)                       # 一次性，失败也只是不显示
    cursor_layer.fan(pts, purpose="采集")            # pts = 屏幕坐标 [(x,y), ...]
    cursor_layer.idle()                             # 收工归位
"""
from __future__ import annotations

import math
import os
import threading
import time
import tkinter as tk
from typing import List, Optional, Sequence, Tuple

# 三角 + 弯尾轮廓（单位坐标：尖端 = 热点 (0,0)，向右下展开，y 最大值 1.0）
# 前缘一条直边 -> 收腰内凹 -> 尾巴向下带弧度 -> 尾端回勾 -> 右侧斜边回到尖端。
_SHAPE: Tuple[Tuple[float, float], ...] = (
    (0.000, 0.000),
    (0.030, 0.520),
    (0.230, 0.430),
    (0.275, 0.590),
    (0.315, 0.720),
    (0.335, 0.780),
    (0.455, 0.800),
    (0.425, 0.665),
    (0.385, 0.555),
    (0.335, 0.465),
    (0.760, 0.375),
)
_H = 25.0                       # 光标像素高度（尖端到尾巴最下端）
_FILL = "#F5FAFE"
_EDGE = "#16232B"
_TICK_MS = 16                   # 运动中帧间隔（≈60fps，比 83fps 省一成 CPU 且看不出差别）
_IDLE_TICK_MS = 420             # 待命时低频跑，只做几何跟随
_STAGGER = 0.035                # 多只光标依次出发的间隔（秒），形成流程感
_SPEED = 1250.0                 # 目标速度 px/s，用于换算单段补间时长
_DUR_MIN = 0.065
_DUR_MAX = 0.240
_HOLD = 0.55                    # 到位后停一下，让人看清落点


def _ease_out_cubic(t: float) -> float:
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return 1.0 - pow(1.0 - t, 3)


def _dbg(msg: str) -> None:
    """排查用：设 XY_CURSOR_DEBUG=1 才会写 runtime/logs/cursor_layer.log。"""
    if not os.environ.get("XY_CURSOR_DEBUG"):
        return
    try:
        d = os.path.join(os.getcwd(), "runtime", "logs")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "cursor_layer.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + str(msg) + "\n")
    except Exception:
        pass


class _Cursor:
    __slots__ = ("x", "y", "tx", "ty", "sx", "sy", "t0", "dur", "delay",
                 "moving", "scale", "body", "slot")

    def __init__(self, slot: int) -> None:
        self.x = 0.0
        self.y = 0.0
        self.tx = 0.0
        self.ty = 0.0
        self.sx = 0.0
        self.sy = 0.0
        self.t0 = 0.0
        self.dur = _DUR_MIN
        self.delay = 0.0
        self.moving = False
        self.scale = 1.0
        self.body = 0
        self.slot = slot


class CursorLayer:
    """透明覆盖窗 + 精确补间动画。任何异常都静默降级，绝不影响主程序。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._win: Optional[tk.Toplevel] = None
        self._cv: Optional[tk.Canvas] = None
        self._root: Optional[tk.Misc] = None
        self._cursors: List[_Cursor] = []
        self._job = None
        self._phase = "off"        # off / idle / active
        self._last_active = 0.0
        self._anchor = (0, 0)
        self._origin = (0, 0)
        self._size = (1, 1)
        self._enabled = True
        self._count = 8
        self._purpose = ""
        # 默认不显示覆盖层：只有 AI 代操作演示（fan/burst）时才上图，
        # 平时桌面上不挂任何透明窗，从根上杜绝"点不到主窗口"。
        self._visible = False
        self._root_box = None
        self._pending: List[Tuple[float, float, float]] = []  # (x, y, delay)
        self._last_raise = 0.0
        self._done_at = 0.0
        self._hwnd = None
        self._ex_style_job = None
        self._hide_job = None
        self._ex_check = 0

    # ------------------------------------------------------------------ 建窗
    def attach(self, root: tk.Misc, count: int = 8) -> bool:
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
                # 注意：不要在这里用 wm_attributes("-topmost", True)。
                # Tk 切换 topmost 会按它自己维护的 exstyle 重写 GWL_EXSTYLE，
                # 把下面 Python 侧补的 TRANSPARENT / NOACTIVATE 位冲掉，
                # 覆盖窗就会变成"不穿透"，把主窗口的点击和拖动全吃掉。
                # 置顶一律走 Win32 SetWindowPos（见 _raise）。
                self._cv = tk.Canvas(w, bg="#010203", highlightthickness=0, bd=0)
                self._cv.pack(fill="both", expand=True)
                self._root = r
                self._count = max(1, min(12, int(count or 8)))
                self._build_cursors()
                self._sync_geometry()
                self._ensure_exstyle(w)
                self._win32_top(w)
                w.update_idletasks()
                for c in self._cursors:
                    c.x = c.tx = c.sx = float(self._anchor[0])
                    c.y = c.ty = c.sy = float(self._anchor[1])
                self._phase = "idle"
                self._paint()
                self._schedule()
                _dbg("attach ok size=%s origin=%s" % (self._size, self._origin))
                return True
            except Exception as exc:
                _dbg("attach fail %r" % (exc,))
                self._win = None
                self._cv = None
                return False

    # ------------------------------------------------------------------ Win32
    @staticmethod
    def _hwnd_of(win: tk.Toplevel):
        try:
            import ctypes
            from ctypes import wintypes
            u = ctypes.windll.user32
            return wintypes.HWND(u.GetParent(win.winfo_id()) or win.winfo_id())
        except Exception:
            return None

    def _ensure_exstyle(self, win: tk.Toplevel) -> None:
        """透明穿透 + 不抢焦点 + 工具窗，保证不挡真鼠标点击。

        必须在每一次可能改写 exstyle 的操作之后重新补位；Tk 的 topmost
        切换会清掉这些位（历史上就是这么把主窗口点击全吞掉的）。
        """
        try:
            import ctypes
            from ctypes import wintypes
            u = ctypes.windll.user32
            hwnd = self._hwnd_of(win)
            if not hwnd:
                return
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            WS_EX_NOACTIVATE = 0x08000000
            WS_EX_TOOLWINDOW = 0x00000080
            WANT = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
            cur = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if (cur & WANT) != WANT:
                u.SetWindowLongW(hwnd, GWL_EXSTYLE, cur | WANT)
                # 改完 exstyle 必须带 FRAMECHANGED，系统才会重算窗口外观/命中测试
                SWP_NOMOVE = 0x0002
                SWP_NOSIZE = 0x0001
                SWP_NOACTIVATE = 0x0010
                SWP_FRAMECHANGED = 0x0020
                u.SetWindowPos(hwnd, None, 0, 0, 0, 0,
                               SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED)
        except Exception:
            pass

    def _win32_top(self, win: tk.Toplevel) -> None:
        """用 Win32 把自己排到 topmost 组最前；不经过 Tk 的 topmost 属性切换。"""
        try:
            import ctypes
            from ctypes import wintypes
            u = ctypes.windll.user32
            hwnd = self._hwnd_of(win)
            if not hwnd:
                return
            HWND_TOPMOST = -1
            SWP_NOMOVE = 0x0002
            SWP_NOSIZE = 0x0001
            SWP_NOACTIVATE = 0x0010
            u.SetWindowPos(hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0,
                           SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        except Exception:
            pass

    def _build_cursors(self) -> None:
        self._cursors = [_Cursor(i) for i in range(self._count)]
        cv = self._cv
        if cv is None:
            return
        # 图元只建一次，之后每帧只改坐标（不再 delete/create，帧率高也不卡）
        for c in self._cursors:
            c.body = cv.create_polygon(0, 0, 1, 0, 2, 0, fill=_FILL,
                                       outline=_EDGE, width=1.2)

    def detach(self) -> None:
        with self._lock:
            if self._job is not None:
                try:
                    self._win.after_cancel(self._job)
                except Exception:
                    pass
                self._job = None
            if self._hide_job is not None:
                try:
                    self._win.after_cancel(self._hide_job)
                except Exception:
                    pass
                self._hide_job = None
            if self._win is not None:
                try:
                    self._win.destroy()
                except Exception:
                    pass
            self._win = None
            self._cv = None
            self._phase = "off"

    def set_visible(self, visible: bool) -> None:
        with self._lock:
            self._visible = bool(visible)
            _dbg("set_visible %s" % visible)
            self._sync_shown()

    # ------------------------------------------------------------------ 几何
    def _sync_geometry(self) -> None:
        try:
            r = self._root
            if r is None:
                return
            if not r.winfo_viewable():
                if self._win is not None and self._win.winfo_viewable():
                    self._win.withdraw()
                return
            box = (r.winfo_rootx(), r.winfo_rooty(),
                   r.winfo_width(), r.winfo_height())
            if box == self._root_box and self._win is not None:
                return
            self._root_box = box
            # 只比客户区大 12px 做描边余量，不再外扩 40px 把主窗口标题栏
            # 也盖进去（标题栏被盖住就没法拖窗口了）。
            pad = 12
            x = box[0] - pad
            y = box[1] - pad
            w = max(320, box[2] + pad * 2)
            h = max(240, box[3] + pad * 2)
            self._origin = (x, y)
            self._size = (w, h)
            # 待命点放在窗口右下角内侧，不压住正文和表格
            self._anchor = (x + w - 92, y + h - 96)
            self._win.geometry(f"{w}x{h}+{x}+{y}")
            self._sync_shown()
        except Exception:
            pass

    def _sync_shown(self) -> None:
        try:
            w = self._win
            if w is not None and self._visible and not w.winfo_viewable():
                w.deiconify()
                self._ensure_exstyle(w)
                self._win32_top(w)
                w.lift()
            elif w is not None and not self._visible and w.winfo_viewable():
                w.withdraw()
        except Exception:
            pass

    def _raise(self) -> None:
        """贴回最顶层：全程 Win32，不碰 Tk 的 -topmost 属性（避免被重写 exstyle）。"""
        try:
            w = self._win
            if w is None:
                return
            self._ensure_exstyle(w)
            self._win32_top(w)
            w.lift()
            _dbg("raise win32 ok")
        except Exception as exc:
            _dbg("raise fail %r" % (exc,))

    def _to_canvas(self, sx: float, sy: float) -> Tuple[float, float]:
        return sx - self._origin[0], sy - self._origin[1]

    # ------------------------------------------------------------------ 触发
    def fan(self, points: Sequence[Tuple[float, float]], purpose: str = "",
            hold: float = 1.6) -> None:
        """一批屏幕坐标 = 一批真实控件。光标依次接力跑完，像在按流程点。"""
        with self._lock:
            if not self._enabled or self._win is None:
                return
            pts = [(float(p[0]), float(p[1])) for p in points if p]
            if not pts:
                return
            self._sync_geometry()
            self._purpose = purpose
            # AI 出手时才把覆盖层显出来；平时它是 withdraw 的，不挡任何点击
            self._visible = True
            self._sync_shown()
            _dbg("fan %d pts %s" % (len(pts), pts[:3]))
            self._phase = "active"
            self._last_active = time.time()
            self._pending = [(p[0], p[1], 0.0) for p in pts]
            self._done_at = 0.0
            now = time.time()
            for i, c in enumerate(self._cursors):
                self._dispatch(c, now + i * _STAGGER)
            self._sync_shown()
            self._raise()
            self._paint()
            self._schedule()

    def _dispatch(self, c: _Cursor, launch_at: float) -> bool:
        """给自己派下一个目标：起点就是当前位置，时长按距离换算，落点精确。"""
        if not self._pending:
            return False
        tx, ty = self._pending.pop(0)[:2]
        c.sx, c.sy = c.x, c.y
        c.tx, c.ty = tx, ty
        dist = math.hypot(tx - c.sx, ty - c.sy)
        c.dur = max(_DUR_MIN, min(_DUR_MAX, dist / _SPEED))
        c.delay = max(0.0, launch_at - time.time())
        c.t0 = time.time() + c.delay
        c.moving = True
        return True

    def burst(self, point: Tuple[float, float], n: int = 4,
              purpose: str = "") -> None:
        """围绕一个点散开再收回（"刷新了一下"这种小动作）。"""
        cx, cy = float(point[0]), float(point[1])
        pts = []
        for k in range(max(1, n)):
            a = math.radians(-90 + k * (360.0 / max(1, n)))
            pts.append((cx + math.cos(a) * 30.0, cy + math.sin(a) * 20.0))
        self.fan(pts, purpose=purpose)

    def idle(self, hard: bool = False) -> None:
        """收工：全部回到待命点，只留一只，干净的三角，没有光圈。"""
        with self._lock:
            if self._win is None:
                return
            self._sync_geometry()
            ax, ay = self._anchor
            self._pending = []
            self._done_at = 0.0
            now = time.time()
            for i, c in enumerate(self._cursors):
                c.sx, c.sy = c.x, c.y
                c.tx, c.ty = float(ax), float(ay)
                dist = math.hypot(c.tx - c.sx, c.ty - c.sy)
                c.dur = max(_DUR_MIN, min(_DUR_MAX, dist / _SPEED))
                c.delay = 0.0
                c.t0 = now + i * 0.02
                c.moving = True
                if hard:
                    c.x = c.sx = c.tx
                    c.y = c.sy = c.ty
                    c.moving = False
            self._phase = "idle"
            self._last_active = 0.0
            self._paint()
            self._schedule()
            # 收工后短暂停留再把覆盖层 withdraw，避免一直压在主窗口上
            try:
                if self._hide_job is not None:
                    self._win.after_cancel(self._hide_job)
            except Exception:
                pass
            if hard:
                self._visible = False
                self._sync_shown()
            else:
                try:
                    self._hide_job = self._win.after(1400, self._hide_now)
                except Exception:
                    self._hide_job = None

    def _hide_now(self) -> None:
        self._hide_job = None
        with self._lock:
            if self._phase != "active":
                self._visible = False
                self._sync_shown()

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
        if self._win is None or self._job is not None:
            return
        moving = any(c.moving for c in self._cursors)
        gap = _TICK_MS if moving else _IDLE_TICK_MS
        try:
            self._job = self._win.after(gap, self._tick)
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
        now = time.time()
        # 周期性补回穿透位：防止被系统/其他窗口消息意外清掉 exstyle
        self._ex_check += 1
        if self._ex_check >= 20:
            self._ex_check = 0
            self._ensure_exstyle(self._win)
        if self._phase == 'active' and now - self._last_raise > 0.3:
            self._last_raise = now
            self._raise()
        moving = False
        for c in self._cursors:
            if not c.moving:
                continue
            if now < c.t0:
                moving = True
                continue
            p = (now - c.t0) / c.dur if c.dur > 0 else 1.0
            if p >= 1.0:
                # 到位：钉死在目标坐标（准确性优先，不回弹、不飘）
                c.x, c.y = c.tx, c.ty
                c.moving = False
                if self._phase == "active" and self._pending:
                    if self._dispatch(c, time.time() + _STAGGER):
                        moving = True
                        continue
            else:
                e = _ease_out_cubic(p)
                c.x = c.sx + (c.tx - c.sx) * e
                c.y = c.sy + (c.ty - c.sy) * e
                moving = True
        if not moving and self._phase == "active":
            # 全部到位：先停 _HOLD 秒让人看清"点在这里"，再统一归位
            if not self._done_at:
                self._done_at = now
            if now - self._done_at >= _HOLD:
                self._done_at = 0.0
                self._phase = "idle"
                ax, ay = self._anchor
                for c in self._cursors:
                    c.sx, c.sy = c.x, c.y
                    c.tx, c.ty = float(ax), float(ay)
                    dist = math.hypot(c.tx - c.sx, c.ty - c.sy)
                    c.dur = max(_DUR_MIN, min(_DUR_MAX, dist / _SPEED))
                    c.t0 = now
                    c.moving = True
                moving = True
        self._paint()
        if moving:
            gap = _TICK_MS
        elif self._phase == "active":
            gap = 40
        else:
            gap = _IDLE_TICK_MS
        try:
            self._job = self._win.after(gap, self._tick)
        except Exception:
            self._job = None

    # ------------------------------------------------------------------ 绘制
    def _paint(self) -> None:
        cv = self._cv
        if cv is None:
            return
        ax, ay = self._anchor
        # 待命且全部叠在一起：只画第一只，其余隐藏
        coalesced = (self._phase != "active"
                     and all(abs(c.x - ax) < 0.8 and abs(c.y - ay) < 0.8
                             for c in self._cursors))
        try:
            for i, c in enumerate(self._cursors):
                if coalesced and i > 0:
                    cv.itemconfigure(c.body, state="hidden")
                    continue
                cx, cy = self._to_canvas(c.x, c.y)
                h = _H * c.scale
                pts = []
                for px, py in _SHAPE:
                    pts.append(cx + px * h)
                    pts.append(cy + py * h)
                cv.coords(c.body, *pts)
                cv.itemconfigure(c.body, state="normal")
        except Exception:
            return


cursor_layer = CursorLayer()
