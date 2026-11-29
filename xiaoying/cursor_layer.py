# -*- coding: utf-8 -*-
"""屏幕可见光标层（小莹代操作的"手"）。

造型：一只干净的白色小三角鼠标，尾部一截短尾朝内侧弯一下；
      没有拖尾、没有落点光圈、没有呼吸光/逆光——就是一只纯鼠标。

出场规则（v3.24.0 起）：
- 没开始选品时**完全不出现**，连待命点都不画；
- 点"开始选品"才显形，任务结束/停止/空闲后自动收起并隐藏窗口；
- 数量 1~10 只由 mouse_swarm 按任务规模算好，调 set_count() 生效。

运动：每段位移走一条轻微的贝塞尔弧线（不是直线拉过去），
      easeInOutCubic 先加速后减速，收尾不飘、不回弹；刷新 10ms 一帧。
      像素落点就是真实控件坐标，点击由 human_click 在这同一坐标上完成。

用法：
    from .cursor_layer import cursor_layer
    cursor_layer.attach(root)                # 一次性，失败也只是不显示
    cursor_layer.set_count(3)                # 1~10 只
    cursor_layer.fan(pts, purpose="采集")     # pts = 屏幕坐标 [(x,y), ...]
    cursor_layer.task_point(x, y)            # 后台线程也可安全调用
    cursor_layer.idle()                      # 收工归位并隐藏
"""
from __future__ import annotations

import math
import os
import random
import threading
import time
import tkinter as tk
from collections import deque
from typing import Deque, List, Optional, Sequence, Tuple

# 三角 + 内弯短尾轮廓（单位坐标：尖端 = 热点 (0,0)，高度 1.0，宽度约 0.64）
# 经典箭头鼠标：尖端在左上，右侧斜边一条直线，腰部一收，尾部短棒略微往中间（左）弯；
# 只有一个描边，没有光晕、没有拖尾、没有落点光圈。
_SHAPE: Tuple[Tuple[float, float], ...] = (
    (0.000, 0.000),
    (0.000, 0.740),
    (0.155, 0.575),
    (0.245, 0.885),
    (0.375, 0.815),
    (0.285, 0.505),
    (0.545, 0.505),
)
_H = 30.0                       # 光标像素尺度（实际高约 26px，宽约 16px）
_FILL = "#F7FBFF"
_EDGE = "#1B2733"
_TICK_MS = 10                   # 运动中帧间隔（约 100fps）
_IDLE_TICK_MS = 120             # 待命时低频跑，只做几何跟随
_STAGGER = 0.040                # 多只光标依次出发的间隔（秒）
_SPEED = 620.0                  # 基准速度 px/s：偏慢一点，看得清走位
_DUR_MIN = 0.180
_DUR_MAX = 0.460
_HOLD = 0.42                    # 到位后停一下，让人看清"点在这里"
_HIDE_AFTER = 2.6               # 空闲这么久就把整层收起来（不留在页面上）
_BEND_RATIO = 0.16              # 弧线弯曲程度（相对距离）
_BEND_MAX = 46.0
_BEND_MIN = 5.0


def _ease_in_out_cubic(t: float) -> float:
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    if t < 0.5:
        return 4.0 * t * t * t
    return 1.0 - pow(-2.0 * t + 2.0, 3) / 2.0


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


def _virtual_screen(root: tk.Misc) -> Tuple[int, int, int, int]:
    """取整个虚拟桌面（含多屏）的 (x, y, w, h)；取不到就用主屏。"""
    try:
        import ctypes
        u = ctypes.windll.user32
        x = int(u.GetSystemMetrics(76))     # SM_XVIRTUALSCREEN
        y = int(u.GetSystemMetrics(77))     # SM_YVIRTUALSCREEN
        w = int(u.GetSystemMetrics(78))     # SM_CXVIRTUALSCREEN
        h = int(u.GetSystemMetrics(79))     # SM_CYVIRTUALSCREEN
        if w > 0 and h > 0:
            return x, y, w, h
    except Exception:
        pass
    try:
        return 0, 0, int(root.winfo_screenwidth()), int(root.winfo_screenheight())
    except Exception:
        return 0, 0, 1920, 1080


class _Cursor:
    __slots__ = ("x", "y", "tx", "ty", "sx", "sy", "cx", "cy",
                 "t0", "dur", "moving", "scale", "body", "slot", "bend")

    def __init__(self, slot: int) -> None:
        self.x = 0.0
        self.y = 0.0
        self.tx = 0.0
        self.ty = 0.0
        self.sx = 0.0
        self.sy = 0.0
        self.cx = 0.0          # 贝塞尔控制点
        self.cy = 0.0
        self.t0 = 0.0
        self.dur = _DUR_MIN
        self.moving = False
        self.scale = 1.0
        self.body = 0
        self.slot = slot
        self.bend = 1.0


class CursorLayer:
    """全屏透明覆盖窗 + 精确补间动画。任何异常都静默降级，绝不影响主程序。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._win: Optional[tk.Toplevel] = None
        self._cv: Optional[tk.Canvas] = None
        self._root: Optional[tk.Misc] = None
        self._cursors: List[_Cursor] = []
        self._job = None
        self._phase = "off"          # off / idle / active
        self._anchor = (0, 0)
        self._origin = (0, 0)
        self._size = (1, 1)
        self._enabled = True
        self._count = 1
        self._purpose = ""
        self._visible = False        # 默认不可见：没开始干活就一只都不画
        self._root_box = None
        self._pending: List[Tuple[float, float]] = []
        self._last_active = 0.0
        self._last_raise = 0.0
        self._done_at = 0.0
        self._feed: Deque[Tuple[float, float]] = deque(maxlen=64)
        self._rr = 0
        self._want_show = False

    # ------------------------------------------------------------------ 建窗
    def attach(self, root: tk.Misc, count: int = 1) -> bool:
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
                sx, sy, sw, sh = _virtual_screen(r)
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
                self._origin = (sx, sy)
                self._size = (sw, sh)
                self._anchor = (sx + sw * 0.62, sy + sh * 0.58)
                self._count = max(1, min(10, int(count or 1)))
                self._build_cursors()
                self._write_geometry()
                self._click_through(w)
                w.update_idletasks()
                for c in self._cursors:
                    c.x = c.tx = c.sx = float(self._anchor[0])
                    c.y = c.ty = c.sy = float(self._anchor[1])
                self._phase = "idle"
                # 建好先藏起来：用户没点"开始选品"之前，页面上不应出现任何鼠标
                w.withdraw()
                self._paint()
                self._schedule()
                _dbg("attach ok size=%s origin=%s" % (self._size, self._origin))
                return True
            except Exception as exc:
                _dbg("attach fail %r" % (exc,))
                self._win = None
                self._cv = None
                return False

    def _write_geometry(self) -> None:
        try:
            w = self._win
            if w is None:
                return
            x, y = self._origin
            sw, sh = self._size
            w.geometry(f"{int(sw)}x{int(sh)}+{int(x)}+{int(y)}")
        except Exception:
            pass

    def _click_through(self, win: tk.Toplevel) -> None:
        """透明穿透 + 不抢焦点 + 工具窗，保证不挡真鼠标点击。"""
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
        self._cursors = [_Cursor(i) for i in range(max(1, self._count))]
        cv = self._cv
        if cv is None:
            return
        try:
            cv.delete("all")
        except Exception:
            pass
        # 图元只建一次，之后每帧只改坐标（不再 delete/create，帧率高也不卡）
        for c in self._cursors:
            c.body = cv.create_polygon(0, 0, 1, 0, 2, 0, fill=_FILL,
                                       outline=_EDGE, width=1.2)
            c.scale = 1.0

    def set_count(self, count: int) -> int:
        """改蜂群数量（1~10）；正在跑时也安全，只重建图元。"""
        with self._lock:
            n = max(1, min(10, int(count or 1)))
            self._count = n
            if self._win is None:
                return n
            was_active = self._phase == "active"
            self._build_cursors()
            ax, ay = self._anchor
            for c in self._cursors:
                c.x = c.tx = c.sx = float(ax)
                c.y = c.ty = c.sy = float(ay)
            self._phase = "active" if was_active else "idle"
            try:
                self._paint()
                self._sync_shown()
            except Exception:
                pass
            return n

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
        with self._lock:
            self._visible = bool(visible)
            _dbg("set_visible %s" % visible)
            self._sync_shown()

    def show(self) -> None:
        with self._lock:
            self._visible = True
            self._want_show = True
            self._last_active = time.time()
            self._sync_shown()

    def log(self, *args: Any, **kwargs: Any) -> None:
        """兼容旧调用点：记一条调试信息（不打眼，只进 _dbg）。"""
        if args:
            _dbg(str(args[0]) if len(args) == 1 else " ".join(str(a) for a in args))

    def hide(self) -> None:
        with self._lock:
            self._want_show = False
            if self._win is not None:
                try:
                    self._win.withdraw()
                except Exception:
                    pass
                self._phase = "off"

    # ------------------------------------------------------------------ 几何
    def _sync_geometry(self) -> None:
        try:
            r = self._root
            if r is None or self._win is None:
                return
            box = (r.winfo_rootx(), r.winfo_rooty(),
                   r.winfo_width(), r.winfo_height())
            if box != self._root_box:
                self._root_box = box
                # 待命点跟着主窗口右下角走，不压住正文和表格
                self._anchor = (box[0] + box[2] * 0.72, box[1] + box[3] * 0.55)
        except Exception:
            pass

    def _sync_shown(self) -> None:
        try:
            w = self._win
            if w is None:
                return
            if self._visible and self._want_show:
                if not w.winfo_viewable():
                    w.deiconify()
                    self._raise()
            elif w.winfo_viewable():
                w.withdraw()
        except Exception:
            pass

    def _raise(self) -> None:
        """贴回最顶层：主窗口/浏览器也是 topmost，光靠 lift() 会被盖住。"""
        try:
            w = self._win
            if w is None:
                return
            w.attributes("-topmost", False)
            w.attributes("-topmost", True)
            w.lift()
        except Exception:
            pass

    def _to_canvas(self, sx: float, sy: float) -> Tuple[float, float]:
        return sx - self._origin[0], sy - self._origin[1]

    # ------------------------------------------------------------------ 触发
    def fan(self, points: Sequence[Tuple[float, float]], purpose: str = "",
            hold: float = _HOLD) -> None:
        """一批屏幕坐标 = 一批真实控件。光标依次接力跑完，像在按流程点。"""
        with self._lock:
            if not self._enabled or self._win is None:
                return
            pts = [(float(p[0]), float(p[1])) for p in points if p]
            if not pts:
                return
            self._purpose = purpose
            self._visible = True
            self._want_show = True
            _dbg("fan %d pts %s" % (len(pts), pts[:3]))
            self._phase = "active"
            self._last_active = time.time()
            self._done_at = 0.0
            self._pending = list(pts)
            now = time.time()
            for i, c in enumerate(self._cursors):
                if not self._pending:
                    break
                self._start(c, now + i * _STAGGER, pop=True)
            self._sync_shown()
            self._raise()
            self._paint()
            self._schedule()

    def task_point(self, x: float, y: float) -> None:
        """后台线程安全：把"这一下要点哪"塞进队列，由 Tk 主线程动画过去。"""
        try:
            with self._lock:
                self._feed.append((float(x), float(y)))
        except Exception:
            pass

    def _start(self, c: _Cursor, launch_at: float, pop: bool = False) -> bool:
        if pop:
            if not self._pending:
                return False
            tx, ty = self._pending.pop(0)
        else:
            if not self._feed:
                return False
            tx, ty = self._feed.popleft()
        c.sx, c.sy = c.x, c.y
        c.tx, c.ty = tx, ty
        dist = math.hypot(tx - c.sx, ty - c.sy)
        c.dur = max(_DUR_MIN, min(_DUR_MAX, dist / _SPEED))
        # 一条轻微外弧：像人手带着鼠标过去，不是直线传送
        if dist > _BEND_MIN * 2:
            nx, ny = -(ty - c.sy), (tx - c.sx)
            nlen = math.hypot(nx, ny) or 1.0
            bend = max(_BEND_MIN, min(_BEND_MAX, dist * _BEND_RATIO))
            sign = -1.0 if random.random() < 0.5 else 1.0
            c.cx = (c.sx + tx) / 2 + nx / nlen * bend * sign
            c.cy = (c.sy + ty) / 2 + ny / nlen * bend * sign
        else:
            c.cx, c.cy = (c.sx + tx) / 2, (c.sy + ty) / 2
        c.t0 = max(launch_at, time.time())
        c.moving = True
        return True

    def burst(self, point: Tuple[float, float], n: int = 4,
              purpose: str = "") -> None:
        """围绕一个点散开再收回（"刷新了一下"这种小动作）。"""
        cx, cy = float(point[0]), float(point[1])
        pts = []
        for k in range(max(1, n)):
            a = math.radians(-90 + k * (360.0 / max(1, n)))
            pts.append((cx + math.cos(a) * 28.0, cy + math.sin(a) * 18.0))
        self.fan(pts, purpose=purpose)

    def idle(self, hard: bool = False) -> None:
        """收工：全部回到待命点，并把整层藏起来（页面上不留鼠标）。"""
        with self._lock:
            if self._win is None:
                return
            ax, ay = self._anchor
            self._pending = []
            self._feed.clear()
            self._done_at = 0.0
            now = time.time()
            for i, c in enumerate(self._cursors):
                c.sx, c.sy = c.x, c.y
                c.tx, c.ty = float(ax), float(ay)
                c.cx, c.cy = (c.sx + c.tx) / 2, (c.sy + c.ty) / 2
                dist = math.hypot(c.tx - c.sx, c.ty - c.sy)
                c.dur = max(_DUR_MIN, min(_DUR_MAX, dist / _SPEED))
                c.t0 = now + i * 0.02
                c.moving = (not hard) and dist > 2
                if hard:
                    c.x = c.sx = c.tx
                    c.y = c.sy = c.ty
            self._phase = "idle" if not hard else "off"
            self._last_active = 0.0
            if hard:
                self._want_show = False
            self._paint()
            self._sync_shown()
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
        if self._win is None or self._job is not None:
            return
        moving = any(c.moving for c in self._cursors)
        gap = _TICK_MS if (moving or self._feed) else _IDLE_TICK_MS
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
        # 后台线程投进来的点击点：分给空闲光标，一只接一只去
        if self._feed and self._visible:
            self._phase = "active"
            self._last_active = now
            self._want_show = True
            for c in [x for x in self._cursors if not x.moving]:
                if not self._start(c, now):
                    break
            self._sync_shown()
            self._raise()
        if self._phase == "active" and now - self._last_raise > 0.4:
            self._last_raise = now
            self._raise()
        moving = False
        for c in self._cursors:
            if not c.moving:
                continue
            p = (now - c.t0) / c.dur if c.dur > 0 else 1.0
            if p >= 1.0:
                c.x, c.y = c.tx, c.ty
                c.moving = False
                if self._phase == "active" and self._pending:
                    if self._start(c, time.time() + _STAGGER, pop=True):
                        moving = True
                        continue
            else:
                e = _ease_in_out_cubic(p)
                # 二次贝塞尔：起点 → 控制点 → 终点
                k = 1.0 - e
                c.x = k * k * c.sx + 2 * k * e * c.cx + e * e * c.tx
                c.y = k * k * c.sy + 2 * k * e * c.cy + e * e * c.ty
                moving = True
        if (not moving and self._phase == "active"
                and not self._pending and not self._feed):
            if not self._done_at:
                self._done_at = now
            if now - self._done_at >= _HOLD:
                self._done_at = 0.0
                self._phase = "idle"
                ax, ay = self._anchor
                for c in self._cursors:
                    c.sx, c.sy = c.x, c.y
                    c.tx, c.ty = float(ax), float(ay)
                    c.cx, c.cy = (c.sx + c.tx) / 2, (c.sy + c.ty) / 2
                    dist = math.hypot(c.tx - c.sx, c.ty - c.sy)
                    c.dur = max(_DUR_MIN, min(_DUR_MAX, dist / _SPEED))
                    c.t0 = now
                    c.moving = dist > 2
                moving = True
        # 空闲够久就整层藏掉：页面上不留任何鼠标
        if (self._phase == "idle" and not moving and self._want_show
                and now - self._last_active > _HIDE_AFTER):
            self._want_show = False
            try:
                self._win.withdraw()
            except Exception:
                pass
        self._paint()
        gap = _TICK_MS if (moving or self._feed) else _IDLE_TICK_MS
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
