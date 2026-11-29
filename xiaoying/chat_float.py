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
