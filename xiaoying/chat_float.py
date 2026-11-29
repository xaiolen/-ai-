# -*- coding: utf-8 -*-
"""小莹悬浮对话框：置顶小窗，发一句话就回答/执行。

主界面和这个窗口共用 `app.handle_chat_text()`，所以：
- 「你好」「今天星期几」走聊天；
- 「打开浏览器」「查抖音热榜」「把这条发微信」走执行层；
- 「把流程加一步」仍然走画布建议卡片。
"""
from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont

BG = "#F5F7FB"
CARD = "#FFFFFF"
TEXT = "#1E2536"
SUB = "#5C6B86"
ACCENT = "#3E5C9E"
LINE = "#E6EAF0"

class ChatBall(tk.Toplevel):
    """桌面常驻白色悬浮小球：默认就是它，点一下弹出聊天框，可拖到任意位置。"""

    SIZE = 70

    def __init__(self, app, on_open_chat):
        super().__init__(app)
        self.app = app
        self._on_open = on_open_chat
        self._drag = None
        self._moved = 0
        try:
            fam = tkfont.nametofont("TkDefaultFont").actual("family")
        except Exception:
            fam = "Microsoft YaHei UI"
        self.fam = fam

        self.title("小莹")
        self.overrideredirect(True)
        self.configure(bg="#010203", highlightthickness=0, bd=0)
        try:
            self.wm_attributes("-transparentcolor", "#010203")
            self.wm_attributes("-topmost", True)
        except Exception:
            pass

        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        x = max(20, sw - 110)
        y = max(80, int(sh * 0.55))
        self.geometry(f"{self.SIZE}x{self.SIZE}+{x}+{y}")

        self.cv = tk.Canvas(self, width=self.SIZE, height=self.SIZE,
                            bg="#010203", highlightthickness=0, bd=0,
                            cursor="hand2")
        self.cv.pack(fill="both", expand=True)
        self._paint()

        self.cv.bind("<ButtonPress-1>", self._press)
        self.cv.bind("<B1-Motion>", self._motion)
        self.cv.bind("<ButtonRelease-1>", self._release)
        self.cv.bind("<Enter>", self._hover_in)
        self.cv.bind("<Leave>", self._hover_out)
        self._click_through()

    def _click_through(self) -> None:
        """不抢焦点、不当普通窗口；点击仍由 Ball 自己的绑定接收。"""
        try:
            import ctypes
            from ctypes import wintypes
            u = ctypes.windll.user32
            hwnd = u.GetParent(self.winfo_id()) or self.winfo_id()
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_NOACTIVATE = 0x08000000
            WS_EX_TOOLWINDOW = 0x00000080
            cur = u.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)
            u.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE,
                             cur | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        except Exception:
            pass

    def _paint(self, hover: bool = False) -> None:
        cv = self.cv
        cv.delete("all")
        s = self.SIZE
        cx, cy = s / 2.0, s / 2.0
        r = 26.0
        # 外圈柔光
        cv.create_oval(cx - r - 5, cy - r - 5, cx + r + 5, cy + r + 5,
                       fill="#010203", outline="#3E5C9E", width=1, stipple="gray12")
        # 白球主体
        body = "#FFFFFF" if not hover else "#EEF3FB"
        cv.create_oval(cx - r, cy - r, cx + r, cy + r,
                       fill=body, outline="#3E5C9E", width=2)
        # 高光
        cv.create_oval(cx - r + 6, cy - r + 5, cx - 4, cy - 4,
                       fill="#FFFFFF", outline="", stipple="gray25")
        cv.create_text(cx, cy + 1, text="莹", fill=ACCENT,
                       font=(self.fam, 15, "bold"))

    def _press(self, event) -> None:
        self._drag = (self.winfo_x() - event.x_root,
                      self.winfo_y() - event.y_root)
        self._moved = 0

    def _motion(self, event) -> None:
        if not self._drag:
            return
        nx = event.x_root + self._drag[0]
        ny = event.y_root + self._drag[1]
        self.geometry(f"+{nx}+{ny}")
        self._moved += 1

    def _release(self, _event) -> None:
        if self._moved < 4:
            try:
                self._on_open()
            except Exception:
                pass
        self._drag = None

    def _hover_in(self, _e) -> None:
        self._paint(hover=True)

    def _hover_out(self, _e) -> None:
        self._paint(hover=False)


class FloatingChat(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("小莹 · 对话")
        self.configure(bg=CARD)
        try:
            fam = tkfont.nametofont("TkDefaultFont").actual("family")
        except Exception:
            fam = "Microsoft YaHei UI"
        self.fam = fam
        sw = self.winfo_screenwidth()
        self.geometry(f"430x620+{max(20, sw - 460)}+70")
        self.minsize(360, 480)
        try:
            self.attributes("-topmost", True)
        except Exception:
            pass
        self._build()
        self.protocol("WM_DELETE_WINDOW", self.withdraw)
        self.after(60, self.input.focus_set)

    def _build(self):
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        head = tk.Frame(self, bg=BG, height=58)
        head.grid(row=0, column=0, sticky="ew")
        head.pack_propagate(False)
        dot = tk.Label(head, text="●", bg=BG, fg="#34D399",
                       font=(self.fam, 11))
        dot.pack(side="left", padx=(16, 6), pady=16)
        tk.Label(head, text="小莹", bg=BG, fg=TEXT,
                 font=(self.fam, 14, "bold")).pack(side="left", pady=16)
        tk.Button(head, text="×", command=self.withdraw, bg=BG, fg=SUB,
                  activebackground=BG, activeforeground=TEXT, bd=0,
                  font=(self.fam, 14), cursor="hand2").pack(side="right", padx=10)
        tk.Button(head, text="置顶", command=self._toggle_top, bg=BG, fg=SUB,
                  activebackground=BG, activeforeground=TEXT, bd=0,
                  font=(self.fam, 8), cursor="hand2").pack(side="right", padx=4)

        self.chat = tk.Text(self, bg="#F8FAFC", fg=TEXT, bd=0, relief="flat",
                            font=(self.fam, 10), wrap="word", padx=16, pady=14,
                            state="disabled", spacing1=4, spacing3=4, cursor="arrow")
        self.chat.grid(row=1, column=0, sticky="nsew", padx=10, pady=(8, 6))
        self.chat.tag_configure("user", foreground="#3730A3", font=(self.fam, 10, "bold"))
        self.chat.tag_configure("bot", foreground="#0F172A", font=(self.fam, 10))
        self.chat.tag_configure("sys", foreground="#667085", font=(self.fam, 9))
        self._append_raw("小莹", "我在。要查数据、打开软件、操作屏幕，或者只是聊两句，直接发。")

        box = tk.Frame(self, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        box.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 6))
        self.input = tk.Text(box, height=3, bg="#FFFFFF", fg=TEXT, bd=0, relief="flat",
                             font=(self.fam, 10), wrap="word", padx=12, pady=10,
                             insertbackground=TEXT)
        self.input.pack(fill="x")
        self.input.bind("<Return>", self._on_enter)
        self.input.bind("<Shift-Return>", lambda e: None)
        bottom = tk.Frame(box, bg="#FFFFFF")
        bottom.pack(fill="x", padx=10, pady=(0, 8))
        tk.Button(bottom, text="发送  ➤", command=self.send, bg=ACCENT, fg="#FFFFFF",
                  activebackground="#4338CA", activeforeground="#FFFFFF", bd=0,
                  font=(self.fam, 10, "bold"), padx=14, pady=6, cursor="hand2").pack(side="right")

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
