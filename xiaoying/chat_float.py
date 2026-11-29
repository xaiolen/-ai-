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

import tkinter as tk
from tkinter import font as tkfont

from . import glass, theme

BG = "#C6D5D9"
CARD = "#D9E4E7"
TEXT = "#18262D"
SUB = "#3E535B"
ACCENT = "#2E6E84"
LINE = "#AEBFC6"

# 抠图色：桌面透明只需要一个不存在的颜色
_CUT = "#010203"


class ChatBall(tk.Toplevel):
    """桌面常驻小球：默认就是它，点一下弹出聊天框，可拖到任意位置。"""

    SIZE = 96

    def __init__(self, app, on_open_chat, on_open_workbench=None):
        super().__init__(app)
        self.app = app
        self._on_open = on_open_chat
        self._on_workbench = on_open_workbench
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
            self.wm_attributes("-transparentcolor", _CUT)
            self.wm_attributes("-topmost", True)
        except Exception:
            pass

        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        x = max(20, sw - 116)
        y = max(80, int(sh * 0.55))
        self.geometry(f"{self.SIZE}x{self.SIZE}+{x}+{y}")

        self.cv = tk.Canvas(self, width=self.SIZE, height=self.SIZE,
                            bg=_CUT, highlightthickness=0, bd=0,
                            cursor="hand2")
        self.cv.pack(fill="both", expand=True)
        self._ph = {}
        self._paint()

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

    def _menu(self, _event) -> None:
        """右键球：直接进工作台。

        不要在这里弹菜单：球是 WS_EX_NOACTIVATE + 镂空窗口，弹出来的子窗口
        收不到稳定的鼠标事件（点上去像点在空气里），实测会“点了没反应”。
        球上只保留这一个动作，其余入口（对话、退出）都在工作台和聊天框里。
        """
        try:
            from . import app_log
            app_log.record("info", "悬浮球", "右键→打开工作台")
        except Exception:
            pass
        self._open_workbench()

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

    def _paint(self, hover: bool = False) -> None:
        """蓝色胶体小球（对着参考逐帧 1:1 复刻，见 ball_art.py）。

        用 Pillow 一次性渲染成图再贴到 canvas 上：渐变、描边、柔光都能做，
        canvas 画圆是硬色块，出不来参考那种通透感。
        """
        cv = self.cv
        cv.delete("all")
        s = self.SIZE
        try:
            from PIL import ImageTk
            from . import ball_art
            im = ball_art.render(s, hover=hover)
            if im is None:
                raise RuntimeError("render failed")
            self._ph_img = ImageTk.PhotoImage(im)
            cv.create_image(s / 2, s / 2, image=self._ph_img, anchor="center")
            return
        except Exception:
            pass
        # 兜底：Pillow 不可用时画个纯色圆，保证球一定看得见
        cv.create_oval(4, 4, s - 4, s - 4, fill="#2E8CF8", outline="#0C55AE", width=2)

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
        """松开时按“总位移”判断：原地点击开聊天框，拖过就只是移动。"""
        fx, fy = getattr(self, "_drag_from", (event.x_root, event.y_root))
        dist = abs(event.x_root - fx) + abs(event.y_root - fy)
        self._drag = None
        if dist < 8:
            try:
                self._on_open()
            except Exception as e:
                from . import app_log
                app_log.record("warn", "悬浮球", e)

    def _hover_in(self, _e) -> None:
        self._paint(hover=True)

    def _hover_out(self, _e) -> None:
        self._paint(hover=False)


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
