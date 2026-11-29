# -*- coding: utf-8 -*-
"""调试中心：断点、单步、变量查看/修改、持久化运行历史与续跑。"""
from __future__ import annotations

import json
import os
import tkinter as tk
from tkinter import ttk, messagebox
from typing import Any, Dict, List

from . import theme


def open_window(app) -> tk.Toplevel:
    C = theme.C
    win = tk.Toplevel(app)
    win.title("调试中心 · 断点 / 单步 / 变量 / 运行历史")
    win.configure(bg=C["bg"])
    win.geometry("1180x720")
    win.minsize(980, 620)
    win.transient(app)

    head = tk.Frame(win, bg=C["bg"])
    head.pack(fill="x", padx=14, pady=(12, 4))
    tk.Label(head, text="调试中心", bg=C["bg"], fg=C["text"],
             font=(app.th["family"], 13, "bold")).pack(side="left")
    tk.Label(head, text="双击步骤切换断点；暂停后可看/改变量，再继续或单步",
             bg=C["bg"], fg=C["sub"], font=(app.th["family"], 8)).pack(side="left", padx=10)

    bar = tk.Frame(win, bg=C["bg"])
    bar.pack(fill="x", padx=14, pady=(2, 4))
    app._btn(bar, "调试运行", lambda: app.act_run(debug=True), kind="primary", small=True).pack(side="left", padx=3)
    app._btn(bar, "暂停", app.debug_pause, kind="ghost", small=True).pack(side="left", padx=3)
    app._btn(bar, "单步", app.debug_step, kind="ghost", small=True).pack(side="left", padx=3)
    app._btn(bar, "继续", app.debug_resume, kind="ghost", small=True).pack(side="left", padx=3)
    app._btn(bar, "停止", app.debug_stop, kind="ghost", small=True).pack(side="left", padx=3)
    app._btn(bar, "刷新历史", lambda: refresh_history(True), kind="ghost", small=True).pack(side="left", padx=12)

    status = tk.Label(bar, text="就绪", bg=C["bg"], fg=C["sub"], font=(app.th["family"], 8))
    status.pack(side="left", padx=8)

    body = tk.PanedWindow(win, orient="horizontal", bg=C["bg"], sashwidth=6, bd=0)
    body.pack(fill="both", expand=True, padx=14, pady=4)

    left = tk.Frame(body, bg=C["panel"])
    body.add(left, minsize=600)
    tk.Label(left, text="当前流程步骤（双击断点）", bg=C["panel"], fg=C["sub"],
             font=(app.th["family"], 8)).pack(anchor="w", padx=8, pady=(6, 2))
    step_tree = ttk.Treeview(left, columns=("no", "bp", "name", "type", "status"),
                             show="headings", height=7)
    for c, w, t in (("no", 45, "步"), ("bp", 40, "断点"), ("name", 360, "名称"),
                    ("type", 110, "类型"), ("status", 110, "状态")):
        step_tree.heading(c, text=t)
        step_tree.column(c, width=w, anchor="w" if c == "name" else "center")
    step_tree.pack(fill="both", expand=True, padx=8, pady=(0, 4))

    right = tk.Frame(body, bg=C["panel"])
    body.add(right, minsize=320)
    tk.Label(right, text="当前变量（暂停时可改）", bg=C["panel"], fg=C["sub"],
             font=(app.th["family"], 8)).pack(anchor="w", padx=8, pady=(6, 2))
    vars_text = tk.Text(right, bg=C["panel2"], fg=C["text"], relief="flat", wrap="word",
                        font=(app.th["family"], 8), height=12)
    vars_text.pack(fill="both", expand=True, padx=8, pady=(0, 4))
    varrow = tk.Frame(right, bg=C["panel"])
    varrow.pack(fill="x", padx=8, pady=(0, 8))
    kvar = tk.StringVar()
    vvar = tk.StringVar()
    tk.Entry(varrow, textvariable=kvar, width=12, bg=C["panel2"], fg=C["text"], relief="flat",
             insertbackground=C["text"], font=(app.th["family"], 8)).pack(side="left", padx=2)
    tk.Entry(varrow, textvariable=vvar, width=20, bg=C["panel2"], fg=C["text"], relief="flat",
             insertbackground=C["text"], font=(app.th["family"], 8)).pack(side="left", padx=2)

    def set_var():
        k = kvar.get().strip()
        if not k:
            return
        raw = vvar.get()
        try:
            val = json.loads(raw)
        except Exception:
            val = raw
        app.debug.set_var(k, val)
        refresh_vars()
        status.configure(text=f"已写入变量 {k}", fg=C["ok"])

    def del_var():
        k = kvar.get().strip()
        if k:
            app.debug.delete_var(k)
            refresh_vars()

    app._btn(varrow, "写入", set_var, kind="primary", small=True).pack(side="left", padx=4)
    app._btn(varrow, "删除", del_var, kind="ghost", small=True).pack(side="left")

    hist = tk.LabelFrame(win, text="运行历史（持久化在 runtime/run_history.db）", bg=C["bg"],
                         fg=C["text"], bd=1, relief="solid", font=(app.th["family"], 9, "bold"))
    hist.pack(fill="both", expand=False, padx=14, pady=(4, 12))
    hbar = tk.Frame(hist, bg=C["bg"])
    hbar.pack(fill="x", padx=8, pady=(4, 2))
    tk.Label(hbar, text="选中失败记录可直接从失败步骤续跑", bg=C["bg"], fg=C["sub"],
             font=(app.th["family"], 8)).pack(side="left")
    app._btn(hbar, "从失败处续跑", lambda: resume_selected(), kind="primary", small=True).pack(side="right", padx=3)
    app._btn(hbar, "失败截图", lambda: open_failure_shot(), kind="ghost", small=True).pack(side="right", padx=3)

    def open_failure_shot():
        sel = hist_tree.selection()
        if not sel:
            messagebox.showinfo("失败截图", "先在运行历史里选中一条记录", parent=win)
            return
        rid = str(sel[0])
        path = ""
        try:
            for e in app.history.events(rid, 100):
                if str(e.get("status") or "") != "failed":
                    continue
                extra = e.get("extra") or {}
                if isinstance(extra, str):
                    try:
                        extra = json.loads(extra)
                    except Exception:
                        extra = {}
                path = str((extra.get("failure") or {}).get("path") or "")
                if not path:
                    path = str((extra.get("failure_screenshot") or ""))
                if path:
                    break
        except Exception:
            path = ""
        if not path or not os.path.exists(path):
            messagebox.showinfo("失败截图", "这条记录没有可用截图；新版本会在步骤最终失败时自动保存。",
                                parent=win)
            return
        try:
            os.startfile(path)
        except Exception as e:
            messagebox.showinfo("失败截图", f"截图路径：\n{path}\n\n打开失败：{e}", parent=win)

    hist_tree = ttk.Treeview(hist, columns=("time", "name", "status", "next", "seconds", "id"),
                             show="headings", height=4)
    for c, w, t in (("time", 140, "开始时间"), ("name", 280, "流程"), ("status", 80, "状态"),
                    ("next", 90, "下一步"), ("seconds", 70, "耗时(s)"), ("id", 110, "运行 ID")):
        hist_tree.heading(c, text=t)
        hist_tree.column(c, width=w, anchor="w" if c == "name" else "center")
    hist_tree.pack(fill="both", expand=True, padx=8, pady=(0, 8))

    def refresh_steps():
        step_tree.delete(*step_tree.get_children())
        bp = app.debug.step_ids()
        state = app.debug.state()
        for i, s in enumerate(app.wf.steps, start=1):
            mark = "●" if (s.id in bp or str(i) in bp) else ""
            st = ""
            if state.get("index_1") == i:
                st = "暂停" if state.get("paused") else ("当前" if state.get("event") == "step" else "")
            step_tree.insert("", "end", values=(i, mark, s.display(), s.type, st))

    def refresh_vars():
        state = app.debug.state()
        text = json.dumps(state.get("vars") or {}, ensure_ascii=False, indent=2, default=str)
        vars_text.configure(state="normal")
        vars_text.delete("1.0", "end")
        vars_text.insert("1.0", text)
        vars_text.configure(state="normal")

    def refresh_status():
        s = app.debug.state()
        if s.get("paused"):
            txt = f"已暂停 · 第 {s.get('index_1')} 步 · {s.get('step_name')}"
            fg = C["warn"]
        elif s.get("stopped"):
            txt, fg = "已停止", C["err"]
        elif s.get("enabled"):
            txt = f"调试运行中 · 第 {s.get('index_1')} 步"
            fg = C["ok"]
        else:
            txt, fg = "就绪（点“调试运行”开始）", C["sub"]
        status.configure(text=txt, fg=fg)

    def refresh_history(force=False):
        if not force and win.winfo_exists():
            pass
        try:
            rows = app.history.list(30)
        except Exception:
            rows = []
        hist_tree.delete(*hist_tree.get_children())
        for r in rows:
            hist_tree.insert("", "end", iid=str(r.get("id")),
                             values=(str(r.get("started") or "")[-19:], r.get("name"),
                                     r.get("status"), r.get("next_index"),
                                     round(float(r.get("seconds") or 0), 1), r.get("id")))

    def resume_selected():
        sel = hist_tree.selection()
        if not sel:
            messagebox.showinfo("续跑", "先在运行历史里选中一条失败记录", parent=win)
            return
        rid = str(sel[0])
        if not app.resume_run(rid):
            return

    def toggle_bp(event=None):
        sel = step_tree.selection()
        if not sel:
            return
        i = int(step_tree.item(sel[0], "values")[0]) - 1
        if 0 <= i < len(app.wf.steps):
            on = app.debug.store.toggle(app.wf, app.wf.steps[i].id)
            app.debug.breakpoints = app.debug.store.ids(app.wf)
            status.configure(text=("已设断点：第 %d 步" % (i + 1)) if on else ("已取消断点：第 %d 步" % (i + 1)),
                             fg=C["ok"] if on else C["sub"])
            refresh_steps()

    step_tree.bind("<Double-1>", toggle_bp)

    def tick():
        if not win.winfo_exists():
            return
        try:
            refresh_steps()
            refresh_vars()
            refresh_status()
        except Exception:
            pass
        win.after(500, tick)

    refresh_steps()
    refresh_vars()
    refresh_status()
    refresh_history(True)
    tick()
    return win
