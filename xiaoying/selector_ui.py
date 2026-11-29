# -*- coding: utf-8 -*-
"""选择器仓库窗口：多候选、健康度、验证/自愈、重置优先级。"""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from . import theme


def open_window(app) -> tk.Toplevel:
    C = theme.C
    st = app.selector_store
    win = tk.Toplevel(app)
    win.title("选择器仓库 · 多候选定位与自愈")
    win.configure(bg=C["bg"])
    win.geometry("1160x680")
    win.minsize(980, 580)

    head = tk.Frame(win, bg=C["bg"])
    head.pack(fill="x", padx=14, pady=(12, 4))
    tk.Label(head, text="选择器仓库", bg=C["bg"], fg=C["text"],
             font=(app.th["family"], 13, "bold")).pack(side="left")
    tk.Label(head, text="一个元素多套定位；首选失效自动尝试次选，成功候选自动升为首选",
             bg=C["bg"], fg=C["sub"], font=(app.th["family"], 8)).pack(side="left", padx=10)

    bar = tk.Frame(win, bg=C["bg"])
    bar.pack(fill="x", padx=14, pady=(0, 6))
    app._btn(bar, "刷新", lambda: refresh(True), kind="ghost", small=True).pack(side="left", padx=3)
    app._btn(bar, "验证/自愈", lambda: verify(), kind="primary", small=True).pack(side="left", padx=3)
    app._btn(bar, "网页拾取", lambda: _web_pick(), kind="ghost", small=True).pack(side="left", padx=3)
    app._btn(bar, "重置优先级", lambda: reset(), kind="ghost", small=True).pack(side="left", padx=3)
    app._btn(bar, "删除选择器", lambda: delete(), kind="warn", small=True).pack(side="left", padx=3)
    status = tk.Label(bar, text="", bg=C["bg"], fg=C["sub"], font=(app.th["family"], 8))
    status.pack(side="left", padx=12)

    body = tk.PanedWindow(win, orient="vertical", bg=C["bg"], sashwidth=6, bd=0)
    body.pack(fill="both", expand=True, padx=14, pady=(0, 12))

    top = tk.Frame(body, bg=C["panel"])
    body.add(top, minsize=260)
    tree = ttk.Treeview(top, columns=("name", "health", "pref", "cands", "ok", "fail", "last"),
                        show="headings", height=9)
    for c, w, t in (("name", 360, "元素"), ("health", 90, "健康度"), ("pref", 140, "当前首选"),
                    ("cands", 65, "候选"), ("ok", 60, "成功"), ("fail", 60, "失败"),
                    ("last", 150, "最后使用")):
        tree.heading(c, text=t)
        tree.column(c, width=w, anchor="w" if c in ("name", "pref", "last") else "center")
    tree.tag_configure("healed", foreground=C["ok"])
    tree.tag_configure("degraded", foreground=C["err"])
    tree.tag_configure("new", foreground=C["sub"])
    tree.pack(fill="both", expand=True, padx=8, pady=8)

    bottom = tk.Frame(body, bg=C["panel"])
    body.add(bottom, minsize=260)
    tk.Label(bottom, text="候选顺序（验证成功后自动重排；坐标候选永远最后兜底）",
             bg=C["panel"], fg=C["sub"], font=(app.th["family"], 8)).pack(anchor="w", padx=8, pady=(6, 2))
    ctree = ttk.Treeview(bottom, columns=("order", "kind", "desc", "ok", "fail", "last"),
                         show="headings", height=6)
    for c, w, t in (("order", 55, "顺序"), ("kind", 70, "类型"), ("desc", 760, "定位条件"),
                    ("ok", 60, "成功"), ("fail", 60, "失败"), ("last", 140, "最后成功")):
        ctree.heading(c, text=t)
        ctree.column(c, width=w, anchor="w" if c in ("desc", "last") else "center")
    ctree.pack(fill="both", expand=True, padx=8, pady=(0, 8))

    def selected():
        sel = tree.selection()
        if not sel:
            return None
        return st.get(sel[0])

    def refresh(keep=True, note=""):
        tree.delete(*tree.get_children())
        sel_id = tree.selection()[0] if tree.selection() else ""
        for s in st.list():
            hid = str(s.get("health") or "new")
            health = {"healthy": "健康", "healed": "已自愈", "degraded": "失效", "new": "待验证"}.get(hid, hid)
            pref = ""
            for c in s.get("candidates") or []:
                if c.get("id") == s.get("preferred"):
                    pref = str(c.get("kind") or "") + " / " + str(c.get("id") or "")
                    break
            tree.insert("", "end", iid=s.get("id"), tags=("" if hid == "healthy" else hid,),
                        values=(s.get("name"), health, pref, len(s.get("candidates") or []),
                                s.get("ok") or 0, s.get("fail") or 0, s.get("last_ok") or "-"))
        if sel_id and tree.exists(sel_id):
            tree.selection_set(sel_id)
        elif tree.get_children():
            tree.selection_set(tree.get_children()[0])
        show_candidates()
        if note:
            status.configure(text=note, fg=C["ok"])

    def show_candidates(_e=None):
        ctree.delete(*ctree.get_children())
        s = selected()
        if not s:
            return
        pref = s.get("preferred") or ""
        for i, c in enumerate(st.ordered(s.get("id")), start=1):
            desc = {k: c.get(k) for k in ("name", "automation_id", "class_name", "control_type",
                                         "css", "xpath", "tag", "text", "role", "value",
                                         "rect", "anchor", "index") if c.get(k) not in (None, "", 0)}
            label = str(desc)
            if len(label) > 160:
                label = label[:160] + "…"
            if c.get("id") == pref:
                label = "★ " + label
            ctree.insert("", "end", values=(i, c.get("kind"), label,
                                           c.get("ok") or 0, c.get("fail") or 0,
                                           c.get("last_ok") or "-"))

    def _web_pick():
        from . import element_picker as ep

        def picked(item):
            win.after(0, lambda: refresh(True, f"已拾取网页元素：{item.get('name')}"))

        ep.start_web_pick(app, picked)

    def verify():
        s = selected()
        if not s:
            messagebox.showinfo("选择器仓库", "先选中一个选择器", parent=win)
            return
        try:
            ref = s.get("id")
            if s.get("source") == "web":
                from .ops_std import web_locate
                r = web_locate({"selector_ref": ref})
                if not r.get("ok"):
                    raise RuntimeError(r.get("message") or "全部网页候选失效")
                refresh(True, f"网页定位成功：{r.get('via')} {r.get('detail') or ''}")
                app.log(f"网页选择器自愈验证成功：{s.get('name')}", "ok")
                return
            from .yingdao_exec import _ctrl
            c = _ctrl({"window": s.get("window") or {}, "selector_ref": ref,
                       "element": {}})
            r = c.BoundingRectangle
            refresh(True, f"定位成功：{c.Name or c.ClassName} [{r.left},{r.top},{r.right},{r.bottom}]")
            app.log(f"选择器自愈验证成功：{s.get('name')}", "ok")
        except Exception as e:
            refresh(True)
            status.configure(text=f"全部候选失效：{e}", fg=C["err"])
            app.log(f"选择器自愈验证失败：{s.get('name')} {e}", "error")

    def reset():
        s = selected()
        if not s:
            return
        st.reset(s.get("id"))
        refresh(True, "已重置成功/失败计数和首选顺序")

    def delete():
        s = selected()
        if not s:
            return
        if not messagebox.askyesno("删除选择器", f"只删除选择器仓库条目「{s.get('name')}」？\n"
                                               "元素库里的元素不会被删除。", parent=win):
            return
        st.delete(s.get("id"))
        refresh(True, "已删除选择器")

    tree.bind("<<TreeviewSelect>>", show_candidates)
    refresh()
    return win
