"""影刀标准指令库窗口：346 条指令的检索、参数查看、执行接入。"""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Dict, List

from . import theme, yingdao_lib

_WIN: tk.Toplevel | None = None


def open_window(app) -> tk.Toplevel:
    """单例窗口；重复点击只聚焦，不重复创建。"""
    global _WIN
    if _WIN is not None:
        try:
            if _WIN.winfo_exists():
                _WIN.deiconify()
                _WIN.lift()
                _WIN.focus_force()
                return _WIN
        except Exception:
            _WIN = None
    _WIN = _YingdaoWindow(app)
    return _WIN


class _YingdaoWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        C = theme.C
        self.app = app
        self.rows: List[Dict[str, Any]] = []
        self._search_job = None
        self.title("影刀标准指令库 · shadowbot-6.4.14")
        self.geometry("1180x720")
        self.minsize(960, 560)
        self.configure(bg=C["bg"])
        try:
            self.transient(app)
            self.update_idletasks()
            x = app.winfo_rootx() + max(0, (app.winfo_width() - 1180) // 2)
            y = app.winfo_rooty() + max(0, (app.winfo_height() - 720) // 2)
            self.geometry(f"+{x}+{y}")
        except Exception:
            pass

        head = tk.Frame(self, bg=C["panel"])
        head.pack(fill="x", padx=14, pady=(12, 4))
        tk.Label(head, text="影刀指令库", bg=C["panel"], fg=C["text"],
                 font=(app.th["family"], 14, "bold")).pack(side="left")
        st = yingdao_lib.stats()
        tk.Label(head, text=f"{st['total']} 条 · {st['categories']} 分类 · 全部可执行",
                 bg=C["panel"], fg=C["sub"], font=(app.th["family"], 9)).pack(side="left", padx=(12, 0))
        tk.Label(head, text="官方元数据 / 参数校验 / 真实执行层", bg=C["panel"], fg=C["sub"],
                 font=(app.th["family"], 8)).pack(side="right")

        bar = tk.Frame(self, bg=C["panel"])
        bar.pack(fill="x", padx=14, pady=(0, 8))
        tk.Label(bar, text="⌕", bg=C["panel"], fg=C["sub"],
                 font=(app.th["family"], 11)).pack(side="left", padx=(0, 4))
        self.kw = tk.StringVar()
        ent = tk.Entry(bar, textvariable=self.kw, bg=C["panel2"], fg=C["text"], relief="flat",
                       insertbackground=C["text"], font=(app.th["family"], 10))
        ent.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
        ent.bind("<Return>", lambda e: self.refresh())
        self.kw.trace_add("write", lambda *a: self._schedule_refresh())
        ph = tk.Label(ent, text="搜索 ID / 名称 / 说明", bg=C["panel2"], fg=C["sub"],
                      font=(app.th["family"], 9), cursor="xterm")
        ph.place(x=4, rely=0.5, anchor="w")
        ph.bind("<Button-1>", lambda e: ent.focus_set())
        self.kw.trace_add("write", lambda *a: ph.place_forget() if self.kw.get().strip() else
                          ph.place(x=4, rely=0.5, anchor="w"))
        self.cat = tk.StringVar(value="全部分类")
        box = ttk.Combobox(bar, textvariable=self.cat, state="readonly", width=16,
                           values=["全部分类"] + yingdao_lib.categories())
        box.pack(side="left", padx=(0, 8))
        box.bind("<<ComboboxSelected>>", lambda e: self.refresh())
        app._btn(bar, "清空", lambda: (self.kw.set(""), self.cat.set("全部分类")), kind="ghost",
                 small=True).pack(side="left")

        body = tk.Frame(self, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        left = tk.Frame(body, bg=C["panel"])
        left.pack(side="left", fill="both", expand=True)
        cols = ("name", "cat", "state")
        self.tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("name", text="指令")
        self.tree.heading("cat", text="分类")
        self.tree.heading("state", text="执行")
        self.tree.column("name", width=360, anchor="w", stretch=True)
        self.tree.column("cat", width=110, anchor="w")
        self.tree.column("state", width=70, anchor="center")
        sb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._show_detail())
        self.tree.bind("<Double-1>", lambda e: self.insert())

        right = tk.Frame(body, bg=C["panel"], width=430)
        right.pack(side="right", fill="y", padx=(10, 0))
        right.pack_propagate(False)
        self.tip = tk.Label(right, text="选中一条指令查看参数", bg=C["panel"], fg=C["sub"],
                            font=(app.th["family"], 9), anchor="w")
        self.tip.pack(fill="x", padx=10, pady=(10, 4))
        self.detail = tk.Text(right, bg=C["panel2"], fg=C["text"], relief="flat", wrap="word",
                              font=(app.th["family"], 9), padx=10, pady=8, height=24)
        self.detail.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.detail.configure(state="disabled")
        self.btn_insert = app._btn(right, "插入当前流程", self.insert, kind="primary")
        self.btn_insert.pack(fill="x", padx=10, pady=(0, 6))
        self.btn_copy = app._btn(right, "复制指令ID", self.copy_id, kind="ghost", small=True)
        self.btn_copy.pack(fill="x", padx=10, pady=(0, 10))

        self.refresh()

    def _schedule_refresh(self) -> None:
        """搜索输入合并 150ms，连续打字不再每个字符重建整棵指令树。"""
        if self._search_job is not None:
            try:
                self.after_cancel(self._search_job)
            except Exception:
                pass
        self._search_job = self.after(150, self.refresh)

    def refresh(self):
        self._search_job = None
        kw = self.kw.get().strip()
        cat = self.cat.get()
        cat = "" if cat in ("", "全部分类") else cat
        self.rows = yingdao_lib.search(kw, cat)
        self.tree.delete(*self.tree.get_children())
        for b in self.rows:
            state = "可执行" if yingdao_lib.is_executable(b["id"]) else "缺失"
            self.tree.insert("", "end", iid=b["id"], values=(b.get("name"), b.get("category"), state))
        self.tip.configure(text=f"筛选结果 {len(self.rows)} 条")

    def _current(self) -> Dict[str, Any] | None:
        sel = self.tree.selection()
        if not sel:
            return None
        return yingdao_lib.get_block(sel[0])

    def _show_detail(self):
        b = self._current()
        if not b:
            return
        text = yingdao_lib.spec_text(b["id"])
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("1.0", text)
        self.detail.configure(state="disabled")
        if yingdao_lib.is_executable(b["id"]):
            target = yingdao_lib.bridge_target(b["id"]) or "yingdao_run"
            self.btn_insert.configure(state="normal", text=f"插入流程（{target}）")
        else:
            self.btn_insert.configure(state="disabled", text="执行器缺失")

    def copy_id(self):
        b = self._current()
        if not b:
            return
        self.clipboard_clear()
        self.clipboard_append(b["id"])
        self.tip.configure(text=f"已复制 {b['id']}")

    def insert(self):
        b = self._current()
        if not b:
            messagebox.showinfo("影刀指令库", "先选中一条指令", parent=self)
            return
        op_type, params, errs = yingdao_lib.to_step(b["id"])
        if op_type is None:
            messagebox.showinfo("执行器缺失",
                                (errs[0] if errs else "该指令未接入执行层")
                                + "\n\n未接入执行层的指令可先在左侧指令库查看参数规格。",
                                parent=self)
            return
        if errs:
            messagebox.showwarning("参数不通过", "\n".join(errs[:6]), parent=self)
            return
        before = len(self.app.wf.steps)
        self.app.add_step(op_type, params)
        after = len(self.app.wf.steps)
        if after > before:
            self.tip.configure(text=f"已插入：{b['name']} → {op_type}（参数面板补全）")
        else:
            self.tip.configure(text=f"未插入：{b['name']} 需要专用配置弹窗")
