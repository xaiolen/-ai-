# -*- coding: utf-8 -*-
"""小莹悬浮对话框：置顶小窗，发一句话就回答/执行。

主界面和这个窗口共用 `app.handle_chat_text()`，所以：
- 「你好」「今天星期几」走聊天；
- 「打开浏览器」「查抖音热榜」「把这条发微信」走执行层；
- 「把流程加一步」仍然走画布建议卡片。

视觉：常驻一颗玻璃球；点开是一块带厚度的磨砂玻璃面板（见 glass.py），
窗口用 -transparentcolor 抠掉四角，看起来就是一块悬空的玻璃。
"""
from __future__ import annotations

import time
import tkinter as tk
from tkinter import font as tkfont

from . import glass, theme

BG = "#EDF0F4"
CARD = "#F6F7F9"
TEXT = "#12171C"
SUB = "#5A6672"
ACCENT = "#2C343C"
LINE = "#D5DBE2"

# 抠图色：桌面透明只需要一个不存在的颜色
_CUT = "#010203"


try:
    import ctypes
    from ctypes import wintypes

    class _BMIH(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                    ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                    ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    class _BLEND(ctypes.Structure):
        _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                    ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]
except Exception:  # 非 Windows
    _BMIH = None
    _BLEND = None


class ChatBall(tk.Toplevel):
    """桌面常驻小球：只做拖拽 + 右键菜单，左键点了不再弹聊天框。"""

    SIZE = 124

    def __init__(self, app, on_open_chat, on_open_workbench=None, on_close_chat=None):
        super().__init__(app)
        self.app = app
        self._on_open = on_open_chat
        self._on_workbench = on_open_workbench
        self._on_close_chat = on_close_chat or (lambda: None)
        self._drag = None
        self._moved = 0
        try:
            fam = tkfont.nametofont("TkDefaultFont").actual("family")
        except Exception:
            fam = "Microsoft YaHei UI"
        self.fam = fam

        self.title("小莹")
        self.overrideredirect(True)
        self.configure(bg=_CUT, highlightthickness=0, bd=0)
        try:
            self.wm_attributes("-topmost", True)
        except Exception:
            pass
        # 先用分层窗口（能画真正的半透明白阴影）；不行再退回 Tk 的单色抠图
        self._layered = False
        try:
            self.update_idletasks()
            self._layered = bool(self._setup_layered())
        except Exception:
            self._layered = False
        if not self._layered:
            try:
                self.wm_attributes("-transparentcolor", _CUT)
            except Exception:
                pass

        pos = None
        try:
            pos = ((self.app.cfg.get("ui") or {}).get("ball_pos") or None)
        except Exception:
            pos = None
        if pos and len(pos) >= 2:
            x, y = self._clamp(pos[0], pos[1])
        else:
            sw = self.winfo_screenwidth()
            sh = self.winfo_screenheight()
            x, y = self._clamp(max(20, sw - 116), max(80, sh - self.SIZE - 96))
        self.geometry(f"{self.SIZE}x{self.SIZE}+{x}+{y}")

        self.cv = tk.Canvas(self, width=self.SIZE, height=self.SIZE,
                            bg=_CUT, highlightthickness=0, bd=0,
                            cursor="hand2")
        self.cv.pack(fill="both", expand=True)
        self._ph = {}
        self._init_anim()

        self.cv.bind("<ButtonPress-1>", self._press)
        self.cv.bind("<B1-Motion>", self._motion)
        self.cv.bind("<ButtonRelease-1>", self._release)
        self.cv.bind("<Enter>", self._hover_in)
        self.cv.bind("<Leave>", self._hover_out)
        self.cv.bind("<Button-3>", self._menu)
        self._click_through()
        # 主窗默认是收起来的，球必须自己显式上图，否则会挂在不显示的父窗下面
        try:
            self.deiconify()
            self.lift()
            self.attributes("-topmost", True)
            self.update_idletasks()
        except Exception:
            pass
        self._anim_job = None
        self._clock_key = f"ball{id(self)}"
        try:
            from .frame_clock import clock_for
            self._clock = clock_for(self)
            self._clock.subscribe(self._clock_key, self._anim_tick, fps=90,
                                  alive=self._ball_alive)
            self._anim_tick()          # 立刻画第一帧，别让球一开始是个黑方块
        except Exception:
            self._anim_job = self.after(self._FRAME_MS, self._anim_tick)
        self.bind("<Destroy>", self._on_destroy, add="+")

    # ------------------------------------------------------------ 动画状态机
    def _init_anim(self) -> None:
        import random
        self._gaze = [0.0, 0.0]
        self._expr = "idle"
        self._hover = False
        self._blink = 0.0
        self._blink_phase = 0
        self._blink_t0 = 0.0
        self._next_blink = time.time() + random.uniform(2.5, 5.0)
        self._last_move = time.time()
        self._last_mouse = None
        self._playful_until = 0.0
        self._playful_t0 = 0.0
        self._next_playful = time.time() + random.uniform(7.0, 13.0)
        self._bounce = 0.0
        self._anim_job = None
        self._FRAME_MS = 60

    @staticmethod
    def _cursor_pos():
        try:
            import ctypes
            from ctypes import wintypes
            u = ctypes.windll.user32
            pt = wintypes.POINT()
            if u.GetCursorPos(ctypes.byref(pt)):
                return pt.x, pt.y
        except Exception:
            pass
        return None

    def _update_mouse(self) -> None:
        now = time.time()
        pos = self._cursor_pos()
        if pos is None:
            return
        if self._last_mouse is not None:
            dx = pos[0] - self._last_mouse[0]
            dy = pos[1] - self._last_mouse[1]
            if dx * dx + dy * dy > 4.0:
                self._last_move = now
                # 鼠标一动就退出嬉闹/犯困，回到跟随状态
                if self._playful_until > now:
                    self._playful_until = 0.0
        self._last_mouse = pos

        # 球心（屏幕坐标）→ 鼠标相对方向，归一化到 -1..1
        try:
            cx = self.winfo_rootx() + self.SIZE / 2.0
            cy = self.winfo_rooty() + self.SIZE / 2.0
            rx = (pos[0] - cx) / (self.SIZE * 1.2)
            ry = (pos[1] - cy) / (self.SIZE * 1.2)
            rx = max(-1.0, min(1.0, rx))
            ry = max(-1.0, min(1.0, ry))
        except Exception:
            rx, ry = 0.0, 0.0

        now_idle = now - self._last_move
        if now_idle > 10.0:
            # 犯困时眼神收回，不一直盯着鼠标
            rx, ry = 0.0, 0.0
        # 平滑跟随，避免瞳孔瞬移；按真实帧间隔收敛，60fps 与低帧率手感一致
        import math as _m
        dt = max(0.008, min(0.2, now - getattr(self, "_last_gaze_t", now - 0.016)))
        self._last_gaze_t = now
        k = 1.0 - _m.exp(-dt * 5.5)
        self._gaze[0] += (rx - self._gaze[0]) * k
        self._gaze[1] += (ry - self._gaze[1]) * k

    def _update_state(self) -> None:
        import random
        now = time.time()
        idle_sec = now - self._last_move

        # 随机嬉闹：隔一段时间冒一次头，跳一小段时间
        if self._playful_until > now:
            self._expr = "playful"
            phase = (now - self._playful_t0) / 2.5
            self._bounce = phase % 1.0
        else:
            self._bounce = 0.0
            if now >= self._next_playful and idle_sec > 2.0:
                self._expr = "playful"
                self._playful_t0 = now
                self._playful_until = now + 2.5
                self._next_playful = now + random.uniform(9.0, 16.0)
            elif idle_sec > 10.0:
                self._expr = "sleepy"
            else:
                self._expr = "idle"

        # 眨眼：一个短促的 0→1→0 弧线
        if self._blink_phase == 0 and now >= self._next_blink:
            self._blink_phase = 1
            self._blink_t0 = now
        if self._blink_phase == 1:
            p = (now - self._blink_t0) / 0.07
            self._blink = min(1.0, p)
            if p >= 1.0:
                self._blink_phase = 2
        elif self._blink_phase == 2:
            p = (now - self._blink_t0) / 0.09
            self._blink = max(0.0, 1.0 - p)
            if p >= 1.0:
                self._blink_phase = 0
                self._blink = 0.0
                self._next_blink = now + random.uniform(3.0, 6.0)

    def _ball_alive(self) -> bool:
        """球被最小化/藏起来/收进后台时，帧钟直接跳过它，不白算。"""
        try:
            if not self.winfo_exists():
                return False
            return bool(self.winfo_ismapped() or self.state() == "normal")
        except Exception:
            return False

    def _on_destroy(self, event=None) -> None:
        if event is not None and getattr(event, "widget", None) is not self:
            return
        try:
            clk = getattr(self, "_clock", None)
            if clk is not None:
                clk.unsubscribe(getattr(self, "_clock_key", ""))
        except Exception:
            pass
        if self._anim_job:
            try:
                self.after_cancel(self._anim_job)
            except Exception:
                pass
            self._anim_job = None

    def _anim_tick(self) -> None:
        """一帧：跟随鼠标 → 更新状态 → 有变化才重绘。由帧钟按 60fps 调起。"""
        if self._anim_job is not None:      # 兜底路径（没有帧钟时）才自己续帧
            self._anim_job = None
            self._anim_job = self.after(self._FRAME_MS, self._anim_tick)
        try:
            if not self.winfo_exists():
                return
            self._update_mouse()
            self._update_state()
            self._paint_frame()
        except Exception:
            pass

    def _menu(self, _event=None) -> None:
        """右键球：弹一个小菜单（打开/关闭对话框 · 打开工作台）。

        球自己是 WS_EX_NOACTIVATE 的镂空窗，直接 tk.Menu 弹会被"点在空气里"，
        所以这里用自带的可激活小窗自己画菜单，点哪儿都稳。
        """
        try:
            BallMenu(self, self._open_chat, self._close_chat, self._open_workbench)
        except Exception as e:
            from . import app_log
            app_log.record("warn", "悬浮球", e)
            self._open_workbench()

    def _close_chat(self) -> None:
        try:
            self._on_close_chat()
        except Exception:
            pass

    def _open_workbench(self) -> None:
        if not self._on_workbench:
            return
        try:
            self._on_workbench()
        except Exception as e:
            from . import app_log
            app_log.record("warn", "悬浮球", e)

    def _open_chat(self) -> None:
        try:
            self._on_open()
        except Exception as e:
            from . import app_log
            app_log.record("warn", "悬浮球", e)

    def _click_through(self) -> None:
        """不抢焦点、不当普通窗口；点击仍由 Ball 自己的绑定接收。

        注意：不要再补 WS_EX_LAYERED——Tk 的 -transparentcolor 已经设好了，
        重新 SetWindowLong 会把色键清掉，整个球直接变成全透明（看不见也点不到）。
        """
        try:
            import ctypes
            from ctypes import wintypes
            u = ctypes.windll.user32
            hwnd = u.GetParent(self.winfo_id()) or self.winfo_id()
            GWL_EXSTYLE = -20
            WS_EX_NOACTIVATE = 0x08000000
            WS_EX_TOOLWINDOW = 0x00000080
            cur = u.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)
            u.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE,
                             cur | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        except Exception:
            pass


    # ---------------------------------------------------- 分层窗口（半透明白阴影）
    def _setup_layered(self) -> bool:
        """把窗口切成 per-pixel alpha 分层窗：球外那圈白柔光才能真正半透明地压在桌面上。"""
        if _BMIH is None:
            return False
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        g = ctypes.windll.gdi32
        hwnd = u.GetParent(self.winfo_id()) or self.winfo_id()
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        WS_EX_NOACTIVATE = 0x08000000
        WS_EX_TOOLWINDOW = 0x00000080
        cur = u.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)
        u.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE,
                         cur | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        self._hwnd = hwnd
        self._screen_dc = u.GetDC(None)
        self._mem_dc = g.CreateCompatibleDC(self._screen_dc)
        bmi = _BMIH()
        bmi.biSize = ctypes.sizeof(_BMIH)
        bmi.biWidth = self.SIZE
        bmi.biHeight = -self.SIZE         # 负数 = 自上而下，跟 PIL 的行序一致
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0             # BI_RGB
        bits = ctypes.c_void_p()
        self._bits = bits
        self._dib = g.CreateDIBSection(self._mem_dc, ctypes.byref(bmi), 0,
                                       ctypes.byref(bits), None, 0)
        if not self._dib:
            return False
        g.SelectObject(self._mem_dc, self._dib)
        self._blend = _BLEND(0, 0, 255, 1)   # AC_SRC_OVER + AC_SRC_ALPHA
        self._dib_size = self.SIZE * self.SIZE * 4
        self._size_pt = wintypes.POINT(self.SIZE, self.SIZE)
        self._src_pt = wintypes.POINT(0, 0)
        return True

    def _push_layered(self, im) -> bool:
        """把 RGBA 帧直接贴到分层窗（预乘 alpha 后 UpdateLayeredWindow）。"""
        try:
            import ctypes
            import numpy as np
            arr = np.array(im.convert("RGBA"), dtype=np.uint16)
            # DIB 是 BGRA 顺序，PIL 给的是 RGBA：先换 R/B，否则蓝球会变成橙球
            arr[:, :, [0, 2]] = arr[:, :, [2, 0]]
            a = arr[:, :, 3] / 255.0
            arr[:, :, :3] = (arr[:, :, :3] * a[:, :, None]).astype(np.uint16)
            data = arr.astype(np.uint8).tobytes()
            ctypes.memmove(self._bits, data, min(len(data), self._dib_size))
            ok = ctypes.windll.user32.UpdateLayeredWindow(
                self._hwnd, self._screen_dc, None, ctypes.byref(self._size_pt),
                self._mem_dc, ctypes.byref(self._src_pt), 0,
                ctypes.byref(self._blend), 2)   # ULW_ALPHA
            return bool(ok)
        except Exception:
            return False

    def _paint_frame(self) -> None:
        """按当前状态渲染一帧（球体缓存 + 表情层合成，见 ball_art.py）。"""
        cv = self.cv
        s = self.SIZE
        # 状态没变就不重绘：待机时绝大多数帧完全一样，白白合成 + 上传位图很吃 CPU
        sig = (self._hover, round(float(self._gaze[0]), 2), round(float(self._gaze[1]), 2),
               self._expr, round(float(self._blink), 2), round(float(self._bounce), 2))
        if sig == getattr(self, "_last_sig", None):
            return
        self._last_sig = sig
        try:
            from . import ball_art
            if getattr(self, "_layered", False):
                rgba = ball_art.render_rgba(
                    s, hover=self._hover, gaze=self._gaze, expr=self._expr,
                    blink=self._blink, bounce=self._bounce)
                if rgba is not None and self._push_layered(rgba):
                    return
                # 分层失败：退回画布，并把抠图色补上，别留一个白方块
                self._layered = False
                try:
                    self.wm_attributes("-transparentcolor", _CUT)
                except Exception:
                    pass
            from PIL import ImageTk
            im = ball_art.render_frame(
                s, hover=self._hover, gaze=self._gaze, expr=self._expr,
                blink=self._blink, bounce=self._bounce)
            if im is None:
                raise RuntimeError("render failed")
            self._ph_img = ImageTk.PhotoImage(im)
            # 复用同一个画布图元，只换图：delete("all")+create 每帧重建会闪也会卡
            if getattr(self, "_ball_item", None) is None:
                try:
                    cv.delete("all")
                except Exception:
                    pass
                self._ball_item = cv.create_image(s / 2, s / 2, image=self._ph_img,
                                                  anchor="center")
            else:
                cv.itemconfigure(self._ball_item, image=self._ph_img)
            return
        except Exception:
            pass
        # 兜底：Pillow 不可用时画个纯色圆，保证球一定看得见
        self._ball_item = None
        cv.delete("all")
        cv.create_oval(4, 4, s - 4, s - 4, fill="#2E8CF8", outline="#0C55AE", width=2)

    def _paint(self, hover: bool = False) -> None:
        """兼容旧调用：直接静态画一帧。"""
        self._hover = hover
        self._paint_frame()


    # ---------------------------------------------------- 位置：记住 + 越界纠正
    def _virtual_screen(self):
        """整块虚拟桌面（多屏）范围；拿不到就退回主屏。"""
        try:
            import ctypes
            u = ctypes.windll.user32
            x, y = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
            w, h = u.GetSystemMetrics(78), u.GetSystemMetrics(79)
            if w > 0 and h > 0:
                return x, y, w, h
        except Exception:
            pass
        return 0, 0, self.winfo_screenwidth(), self.winfo_screenheight()

    def _clamp(self, x, y):
        """球必须完整落在某个屏幕里：拔掉副屏后不会跑到看不见的地方。"""
        vx, vy, vw, vh = self._virtual_screen()
        x = min(max(int(x), vx + 2), vx + vw - self.SIZE - 2)
        y = min(max(int(y), vy + 2), vy + vh - self.SIZE - 2)
        return x, y

    def _remember_pos(self) -> None:
        """拖完就写回 config.json，下次开机还在原地。"""
        try:
            pos = [self.winfo_x(), self.winfo_y()]
            ui = self.app.cfg.setdefault("ui", {})
            if list(ui.get("ball_pos") or []) == pos:
                return
            ui["ball_pos"] = pos
            from .config import save_config
            save_config(self.app.cfg)
        except Exception:
            pass

    def _press(self, event) -> None:
        self._drag = (self.winfo_x() - event.x_root,
                      self.winfo_y() - event.y_root)
        self._drag_from = (event.x_root, event.y_root)
        self._moved = 0

    def _motion(self, event) -> None:
        if not self._drag:
            return
        # 有些情况下按下后窗口收不到松开事件（比如同时有别的窗口抢走鼠标），
        # _drag 会残留，下一次移动就把球甩到别处。这里先确认左键还真的按着。
        if not (getattr(event, "state", 0) & 0x0100):
            self._drag = None
            return
        # 点击时鼠标会有几像素抖动（本机实测到过 7px），不设阈值球会自己跑位、
        # 还会把“点一下”误判成“拖动”。超过 8px 才算真的要拖。
        fx, fy = self._drag_from
        if abs(event.x_root - fx) + abs(event.y_root - fy) < 8:
            return
        nx = event.x_root + self._drag[0]
        ny = event.y_root + self._drag[1]
        self.geometry(f"+{nx}+{ny}")
        self._moved += 1

    def _release(self, event) -> None:
        """左键松开：只结束拖动，不再弹聊天框（聊天框走右键菜单）。"""
        self._drag = None
        # 原地轻点一下 = 被戳了一下，给个 >< 反应
        fx, fy = getattr(self, "_drag_from", (event.x_root, event.y_root))
        if abs(event.x_root - fx) + abs(event.y_root - fy) < 8:
            self._poke()
            self._open_chat()
            return
        # 真拖动过：纠正越界并记住位置
        try:
            nx, ny = self._clamp(self.winfo_x(), self.winfo_y())
            self.geometry(f"+{nx}+{ny}")
        except Exception:
            pass
        self._remember_pos()

    def _poke(self) -> None:
        """被点/被悬停：挤一下眼（><），一秒后自己回到常态。"""
        import time as _t
        now = _t.time()
        if now - self._last_move > 10.0:
            self._last_move = now
        self._playful_t0 = now
        self._playful_until = now + 1.1
        self._expr = "playful"

    def _hover_in(self, _e) -> None:
        self._hover = True
        if not self._drag:
            self._poke()

    def _hover_out(self, _e) -> None:
        self._hover = False


class BallMenu(tk.Toplevel):
    """球的右键菜单：自绘小玻璃板，点哪儿都稳（不用 tk.Menu）。

    三行：打开对话框 / 关闭对话框 / 打开工作台。点完自动关，点别处也自动关。
    """

    def __init__(self, ball, on_open_chat, on_close_chat, on_workbench):
        super().__init__(ball)
        self._ball = ball
        self._on_open = on_open_chat
        self._on_close = on_close_chat
        self._on_wb = on_workbench
        self._rows = (("打开对话框", self._do_open),
                      ("关闭对话框", self._do_close),
                      ("打开工作台", self._do_wb))
        self.W = 168
        self.H = 18 + len(self._rows) * 34
        self.overrideredirect(True)
        self.configure(bg=_CUT, highlightthickness=0, bd=0)
        try:
            self.wm_attributes("-transparentcolor", _CUT)
            self.wm_attributes("-topmost", True)
        except Exception:
            pass

        # 贴着球右下角弹，超出屏幕就翻到球的左上
        bx, by = ball.winfo_rootx(), ball.winfo_rooty()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        x = min(max(8, bx + ball.SIZE - 12), sw - self.W - 8)
        y = by + ball.SIZE - 24
        if y + self.H > sh - 8:
            y = max(8, by - self.H + 24)
        self.geometry(f"{self.W}x{self.H}+{x}+{y}")

        self.cv = tk.Canvas(self, width=self.W, height=self.H, bg=_CUT,
                            highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)
        self._draw()
        self.cv.bind("<Button-1>", self._click)
        self.cv.bind("<Motion>", self._hover)
        self.bind("<FocusOut>", lambda _e: self.destroy())
        self.after(20, self._grab)
        self.after(6000, self.destroy)

    def _grab(self):
        try:
            self.focus_force()
            self.lift()
        except Exception:
            pass

    def _draw(self, hot: int = -1):
        cv = self.cv
        cv.delete("all")
        try:
            img, pad = glass.panel(self.W - 12, self.H - 12, 14, theme.C["panel"],
                                   gloss=0.36, shadow=10)
            self._glass = glass.photo(img)
            cv.create_image(6 - pad, 6 - pad, anchor="nw", image=self._glass)
        except Exception:
            cv.configure(bg=theme.C["panel"])
        top = 9
        for i, (label, _fn) in enumerate(self._rows):
            y = top + i * 34
            if i == hot:
                cv.create_rectangle(10, y, self.W - 10, y + 32,
                                    fill=theme.C["chip"], outline="")
            cv.create_text(22, y + 16, text=label, anchor="w",
                           fill=theme.C["text"], font=(self._ball.fam, 10))

    def _hover(self, e):
        idx = (e.y - 9) // 34
        if 0 <= idx < len(self._rows):
            self._draw(int(idx))
        else:
            self._draw(-1)

    def _click(self, e):
        idx = (e.y - 9) // 34
        if 0 <= idx < len(self._rows):
            fn = self._rows[int(idx)][1]
            self.destroy()
            fn()
        else:
            self.destroy()

    def _do_open(self):
        try:
            self._on_open()
        except Exception:
            pass

    def _do_close(self):
        try:
            self._on_close()
        except Exception:
            pass

    def _do_wb(self):
        try:
            self._on_wb()
        except Exception:
            pass


class FloatingChat(tk.Toplevel):
    """一块浮在桌面上的玻璃面板：圆角、亮边、外投影，内容都摆在板上。"""

    W, H = 440, 640

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("小莹 · 对话")
        self.configure(bg=_CUT)
        try:
            self.wm_attributes("-transparentcolor", _CUT)
        except Exception:
            self.configure(bg=BG)
        try:
            fam = tkfont.nametofont("TkDefaultFont").actual("family")
        except Exception:
            fam = "Microsoft YaHei UI"
        self.fam = fam
        sw = self.winfo_screenwidth()
        self.geometry(f"{self.W}x{self.H}+{max(20, sw - 470)}+64")
        self.minsize(380, 500)
        try:
            self.attributes("-topmost", True)
        except Exception:
            pass
        self._glass_img = None
        self._build()
        self.protocol("WM_DELETE_WINDOW", self.withdraw)
        self.after(60, self.input.focus_set)

    # -------------------------------------------------- 玻璃底
    def _canvas(self):
        self.cv = tk.Canvas(self, bg=_CUT, highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)
        self.cv.bind("<Configure>", self._repaint_glass, add="+")

    def _repaint_glass(self, _e=None):
        w = self.cv.winfo_width()
        h = self.cv.winfo_height()
        if w < 20 or h < 20 or getattr(self, "_gk", None) == (w, h):
            return
        img, pad = glass.panel(w - 16, h - 16, 26, theme.C["panel"], gloss=0.42, shadow=18)
        if img is None:
            return
        self._gk = (w, h)
        self._glass_img = glass.photo(img)
        self.cv.delete("glass")
        self.cv.create_image(8 - pad, 8 - pad, anchor="nw", image=self._glass_img,
                             tags="glass")
        self.cv.tag_lower("glass")

    def _build(self):
        if not glass._PIL_OK:
            self._build_plain()
            return
        self._canvas()
        self.columnconfigure(0, weight=1)
        # 头部
        head = tk.Frame(self.cv, bg=theme.C["panel"])
        self._head_id = self.cv.create_window(22, 20, anchor="nw", window=head, width=self.W - 60,
                                              height=34, tags="head")
        self._head = head
        dot = tk.Label(head, text="●", bg=theme.C["panel"], fg=theme.C["ok"],
                       font=(self.fam, 11))
        dot.pack(side="left", padx=(4, 6), pady=4)
        tk.Label(head, text="小莹", bg=theme.C["panel"], fg=TEXT,
                 font=(self.fam, 14, "bold")).pack(side="left", pady=4)
        tk.Label(head, text="对话框 · 玻璃版", bg=theme.C["panel"], fg=theme.C["sub"],
                 font=(self.fam, 8)).pack(side="left", padx=(10, 0), pady=6)
        tk.Button(head, text="×", command=self.withdraw, bg=theme.C["panel"], fg=theme.C["sub"],
                  activebackground=theme.C["panel2"], activeforeground=TEXT, bd=0,
                  font=(self.fam, 13), cursor="hand2").pack(side="right", padx=(4, 2))
        tk.Button(head, text="置顶", command=self._toggle_top, bg=theme.C["panel"], fg=theme.C["sub"],
                  activebackground=theme.C["panel2"], activeforeground=TEXT, bd=0,
                  font=(self.fam, 8), cursor="hand2").pack(side="right", padx=2)

        # 会话区（和面板同色，只有极淡的内凹感，不切出一块深色方块）
        self.chat = tk.Text(self.cv, bg=theme.C["panel"], fg=TEXT, bd=0, relief="flat",
                            font=(self.fam, 10), wrap="word", padx=18, pady=14,
                            state="disabled", spacing1=5, spacing3=5, cursor="arrow",
                            highlightthickness=0)
        self._chat_win = self.cv.create_window(22, 62, anchor="nw", window=self.chat,
                                               width=self.W - 60, height=self.H - 250, tags="chat")
        self.chat.tag_configure("user", foreground=theme.C["accent"], font=(self.fam, 10, "bold"))
        self.chat.tag_configure("bot", foreground=TEXT, font=(self.fam, 10))
        self.chat.tag_configure("sys", foreground=theme.C["sub"], font=(self.fam, 9))
        self._append_raw("小莹", "我在。要查数据、打开软件、操作屏幕，或者只是聊两句，直接发。")

        # 输入区：一块独立的小玻璃板
        self.box = tk.Frame(self.cv, bg=theme.C["panel"])
        self._box_win = self.cv.create_window(22, self.H - 176, anchor="nw", window=self.box,
                                              width=self.W - 60, height=152, tags="box")
        self.input = tk.Text(self.box, height=3, bg=theme.C["hover"], fg=TEXT, bd=0, relief="flat",
                             font=(self.fam, 10), wrap="word", padx=14, pady=10,
                             insertbackground=TEXT, highlightthickness=0)
        self.input.pack(fill="x", padx=8, pady=(8, 0))
        self.input.bind("<Return>", self._on_enter)
        self.input.bind("<Shift-Return>", lambda e: None)
        bottom = tk.Frame(self.box, bg=theme.C["hover"])
        bottom.pack(fill="x", padx=10, pady=(2, 8))
        tk.Label(bottom, text="Enter 发送 · Shift+Enter 换行", bg=theme.C["hover"],
                 fg=theme.C["sub"], font=(self.fam, 8)).pack(side="left")
        self.send_btn = glass.GlassButton(bottom, text="发送  ➤", command=self.send,
                                          kind="primary", font=(self.fam, 10, "bold"),
                                          padx=16, pady=6)
        self.send_btn.pack(side="right")

        self.cv.bind("<Configure>", self._relayout, add="+")

    def _relayout(self, _e=None):
        w = self.cv.winfo_width()
        h = self.cv.winfo_height()
        if w < 60 or h < 60 or getattr(self, "_lk", None) == (w, h):
            return
        self._lk = (w, h)
        try:
            self.cv.itemconfigure(self._head_id, width=w - 60)
            self.cv.coords(self._head_id, 22, 20)
            self.cv.itemconfigure(self._chat_win, width=w - 60, height=max(150, h - 260))
            self.cv.coords(self._chat_win, 22, 62)
            self.cv.itemconfigure(self._box_win, width=w - 60)
            self.cv.coords(self._box_win, 22, h - 176)
        except Exception:
            pass

    def _build_plain(self):
        """没有 PIL 时退回原来的分块布局，保证功能不丢。"""
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        head = tk.Frame(self, bg=theme.C["panel"], height=52)
        head.grid(row=0, column=0, sticky="ew")
        head.pack_propagate(False)
        tk.Label(head, text="小莹", bg=theme.C["panel"], fg=TEXT,
                 font=(self.fam, 14, "bold")).pack(side="left", padx=16)
        tk.Button(head, text="×", command=self.withdraw, bg=theme.C["panel"], fg=SUB,
                  bd=0, font=(self.fam, 13), cursor="hand2").pack(side="right", padx=10)
        self.chat = tk.Text(self, bg=theme.C["panel2"], fg=TEXT, bd=0, relief="flat",
                            font=(self.fam, 10), wrap="word", padx=16, pady=14,
                            state="disabled")
        self.chat.grid(row=1, column=0, sticky="nsew", padx=10, pady=(6, 6))
        box = tk.Frame(self, bg=theme.C["panel"])
        box.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 10))
        self.input = tk.Text(box, height=3, bg=theme.C["hover"], fg=TEXT, bd=0,
                             font=(self.fam, 10), wrap="word", padx=12, pady=10)
        self.input.pack(fill="x")
        self.input.bind("<Return>", self._on_enter)
        tk.Button(box, text="发送", command=self.send, bg=ACCENT, fg="#FFFFFF",
                  bd=0, padx=14, pady=6).pack(side="right", pady=6)
        self._append_raw("小莹", "我在。要查数据、打开软件、操作屏幕，或者只是聊两句，直接发。")

    def _toggle_top(self):
        try:
            on = bool(self.attributes("-topmost"))
            self.attributes("-topmost", not on)
        except Exception:
            pass

    def _on_enter(self, event):
        if event.state & 0x1:
            return None
        self.send()
        return "break"

    def _quick(self, text):
        self.input.delete("1.0", "end")
        self.input.insert("1.0", text)
        self.send()

    def send(self):
        text = self.input.get("1.0", "end").strip()
        if not text:
            return
        self.input.delete("1.0", "end")
        try:
            self.app.handle_chat_text(text)
        except Exception as e:
            self.append("sys", f"发送失败：{e}")

    def append(self, who, text):
        if who == "user":
            self._append_raw("你", text, "user")
        elif who == "sys":
            self._append_raw("", text, "sys")
        else:
            self._append_raw("小莹", text, "bot")

    def _append_raw(self, who, text, tag="bot"):
        self.chat.configure(state="normal")
        if who:
            self.chat.insert("end", f"\n{who}\n", "sys")
        self.chat.insert("end", f"{text}\n", tag)
        self.chat.see("end")
        self.chat.configure(state="disabled")
