# -*- coding: utf-8 -*-
"""调度中心可视化窗口：作业队列、定时计划、运行历史、取消/重试/启停。"""
from __future__ import annotations

import json
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Dict, Optional

from . import theme
from .config import ROOT

STATE_CN = {
    "pending": "排队中",
    "running": "运行中",
    "cancelling": "取消中",
    "done": "成功",
    "failed": "失败",
    "cancelled": "已取消",
}


def _fmt_time(s: str, with_date: bool = False) -> str:
    try:
        s = str(s or "")
        if "T" in s:
            return s.replace("T", " ")[5:19] if not with_date else s.replace("T", " ")[:19]
        return s
    except Exception:
        return str(s or "")


def _duration(job: Dict[str, Any]) -> str:
    try:
        if not job.get("started"):
            return "-"
        from datetime import datetime
        a = datetime.fromisoformat(str(job["started"]))
        b = datetime.fromisoformat(str(job["finished"])) if job.get("finished") else datetime.now()
        sec = max(0, int((b - a).total_seconds()))
        return f"{sec//60}m{sec%60:02d}s" if sec >= 60 else f"{sec}s"
    except Exception:
        return "-"


class _SchedView:
    """调度中心里共享的控件与回调。

    原来这些都靠 453 行函数里的闭包互相抓，谁也说不清某个控件在哪建、谁先谁后；
    现在集中放一个容器，各段只认这个容器，不再靠"闭包穿透"。
    """

    def __init__(self, app, C, win):
        self.app = app
        self.C = C
        self.win = win
        self.stat_lbls: Dict[str, tk.Label] = {}
        self.state_lbl = None
        self.status_lbl = None
        self.auto_var = None
        self.jtree = None
        self.jdetail = None
        self.stree = None
        self.atree = None
        self.adetail = None
        self.refresh = lambda: None
        self.show_job = lambda _e=None: None
        self.show_approval = lambda _e=None: None


def _sched_head(app, C, win):
    """标题行：调度中心 + worker/API 状态（状态文案由 refresh 填）。"""
    head = tk.Frame(win, bg=C["bg"])
    head.pack(fill="x", padx=16, pady=(12, 4))
    tk.Label(head, text="调度中心", bg=C["bg"], fg=C["text"],
             font=(app.th["family"], 16, "bold")).pack(side="left")
    state_lbl = tk.Label(head, text="", bg=C["bg"], fg=C["sub"],
                         font=(app.th["family"], 9))
    state_lbl.pack(side="left", padx=12)
    return state_lbl


def _sched_stats(app, C, body):
    """顶部统计条：排队/运行/成功/失败/取消 + 重试次数 + 高风险开关。"""
    stats = tk.Frame(body, bg=C["panel"])
    stats.pack(fill="x", pady=(0, 6))
    stat_lbls: Dict[str, tk.Label] = {}
    for key, title, color in (("pending", "排队", C["sub"]), ("running", "运行", C["accent"]),
                              ("done", "成功", C["ok"]), ("failed", "失败", C["err"]),
                              ("cancelled", "取消", C["warn"])):
        cell = tk.Frame(stats, bg=C["panel"])
        cell.pack(side="left", padx=(10, 18), pady=6)
        tk.Label(cell, text=title, bg=C["panel"], fg=C["sub"],
                 font=(app.th["family"], 8)).pack(anchor="w")
        l = tk.Label(cell, text="0", bg=C["panel"], fg=color,
                     font=(app.th["family"], 15, "bold"))
        l.pack(anchor="w")
        stat_lbls[key] = l
    tk.Label(stats, text="自动重试次数", bg=C["panel"], fg=C["sub"],
             font=(app.th["family"], 8)).pack(side="left", padx=(10, 4))
    retries_var = tk.IntVar(value=int(app.cfg.get("opencore", {}).get("retries", 0) or 0))
    tk.Spinbox(stats, from_=0, to=5, width=4, textvariable=retries_var,
               bg=C["panel2"], fg=C["text"], relief="flat", bd=0).pack(side="left")
    allow_high_var = tk.BooleanVar(value=False)
    tk.Checkbutton(stats, text="允许高风险动作（支付/删除/发送等，慎用）",
                   variable=allow_high_var, bg=C["panel"], fg=C["warn"],
                   selectcolor=C["panel2"], activebackground=C["panel"],
                   activeforeground=C["text"],
                   font=(app.th["family"], 8)).pack(side="left", padx=(14, 0))
    return stat_lbls, retries_var, allow_high_var


def _sched_jobs_tab(app, C, nb):
    """「作业队列」页：工具栏 + 作业表 + 结果详情框。"""
    jf = tk.Frame(nb, bg=C["panel"])
    nb.add(jf, text="作业队列")
    jbar = tk.Frame(jf, bg=C["panel"])
    jbar.pack(fill="x", padx=8, pady=6)
    jdetail = tk.Text(jf, height=7, bg=C["panel2"], fg=C["sub"], relief="flat", bd=0,
                      font=("Consolas", 9), wrap="word")
    jtree = ttk.Treeview(jf, columns=("created", "name", "state", "attempt", "duration", "alert"),
                         show="headings", height=10)
    for c, w, t in (("created", 95, "时间"), ("name", 280, "作业"), ("state", 75, "状态"),
                    ("attempt", 55, "尝试"), ("duration", 70, "耗时"), ("alert", 360, "结果 / 告警")):
        jtree.heading(c, text=t)
        jtree.column(c, width=w, anchor="w")
    jtree.tag_configure("done", foreground=C["ok"])
    jtree.tag_configure("failed", foreground=C["err"])
    jtree.tag_configure("running", foreground=C["accent"])
    jtree.tag_configure("pending", foreground=C["sub"])
    jtree.tag_configure("cancelled", foreground=C["warn"])
    jtree.pack(fill="both", expand=True, padx=8, pady=(0, 4))
    jdetail.pack(fill="x", padx=8, pady=(0, 8))
    return jbar, jtree, jdetail


def _sched_plans_tab(app, C, nb):
    """「定时计划」页：工具栏 + 计划表。"""
    sf = tk.Frame(nb, bg=C["panel"])
    nb.add(sf, text="定时计划")
    sbar = tk.Frame(sf, bg=C["panel"])
    sbar.pack(fill="x", padx=8, pady=6)
    stree = ttk.Treeview(sf, columns=("name", "file", "every", "next", "enabled", "last", "alert"),
                         show="headings", height=12)
    for c, w, t in (("name", 220, "计划名称"), ("file", 250, "流程"), ("every", 70, "间隔"),
                    ("next", 95, "下次运行"), ("enabled", 65, "状态"),
                    ("last", 95, "上次运行"), ("alert", 260, "上次结果")):
        stree.heading(c, text=t)
        stree.column(c, width=w, anchor="w")
    stree.tag_configure("off", foreground=C["sub"])
    stree.pack(fill="both", expand=True, padx=8, pady=(0, 8))
    return sbar, stree


def _sched_approvals_tab(app, C, nb):
    """「高风险审批」页：工具栏 + 审批表 + 提示详情框。"""
    af = tk.Frame(nb, bg=C["panel"])
    nb.add(af, text="高风险审批")
    abar = tk.Frame(af, bg=C["panel"])
    abar.pack(fill="x", padx=8, pady=6)
    atree = ttk.Treeview(af, columns=("created", "job", "step", "risk", "status"),
                         show="headings", height=7)
    for c, w, t in (("created", 140, "时间"), ("job", 240, "作业"), ("step", 330, "步骤"),
                    ("risk", 70, "风险"), ("status", 90, "状态")):
        atree.heading(c, text=t)
        atree.column(c, width=w, anchor="w" if c in ("job", "step") else "center")
    atree.tag_configure("pending", foreground=C["warn"])
    atree.tag_configure("approved", foreground=C["ok"])
    atree.tag_configure("rejected", foreground=C["err"])
    atree.pack(fill="both", expand=True, padx=8, pady=(0, 4))
    adetail = tk.Text(af, height=5, bg=C["panel2"], fg=C["sub"], relief="flat", bd=0,
                      font=("Consolas", 9), wrap="word")
    adetail.pack(fill="x", padx=8, pady=(0, 8))
    return abar, atree, adetail


def _sched_footer(app, C, win):
    """底部状态条：先建不 pack。

    pack 顺序决定布局——这条必须最后 pack，否则会把中间的表格挤扁。
    但控件可以提前建好，好让上面各段闭包能拿到 status_lbl。
    """
    foot = tk.Frame(win, bg=C["bg"])
    status_lbl = tk.Label(foot, text="", bg=C["bg"], fg=C["sub"],
                          font=(app.th["family"], 9))
    status_lbl.pack(side="left")
    auto_var = tk.BooleanVar(value=True)
    return foot, status_lbl, auto_var


def _sched_show_job(view) -> None:
    sel = view.jtree.selection()
    if not sel:
        view.status_lbl.configure(text="先选中一个作业", fg=view.C["warn"])
        return
    job = view.app.oc.job(sel[0])
    if not job:
        return
    try:
        res = json.loads(job.get("result") or "{}")
    except Exception:
        res = {"raw": job.get("result")}
    text = (f"作业：{job.get('name')}    状态：{STATE_CN.get(job.get('state'), job.get('state'))}\n"
            f"流程：{job.get('workflow')}\n"
            f"创建：{_fmt_time(job.get('created'), True)}    开始：{_fmt_time(job.get('started'), True)}    "
            f"结束：{_fmt_time(job.get('finished'), True)}\n"
            f"告警：{job.get('alert') or '-'}\n")
    if isinstance(res, dict) and res.get("results"):
        for r in res["results"][:8]:
            text += f"  - {r.get('name') or r.get('step')}: {'OK' if r.get('ok') else 'FAIL'} {r.get('message','')}\n"
    else:
        text += json.dumps(res, ensure_ascii=False, indent=2)[:3000]
    view.jdetail.delete("1.0", "end")
    view.jdetail.insert("1.0", text)


def _sched_job_actions(view, jbar, jtree, jdetail, retries_var, allow_high_var):
    """作业页的动作：入队 / 取消 / 重试 / 删除 + 选中即看详情。"""
    app, C = view.app, view.C

    def _retries() -> int:
        try:
            return max(0, int(retries_var.get()))
        except Exception:
            return 0

    def enqueue_current():
        if not app.wf.path:
            app.act_save()
            if not app.wf.path:
                view.status_lbl.configure(text="当前流程还没保存，已取消入队", fg=C["warn"])
                return
        jid = app.oc.enqueue(app.wf.path, app.wf.name,
                             params={"allow_high_risk": bool(allow_high_var.get())},
                             retries=_retries())
        view.status_lbl.configure(text=f"已入队：{jid}", fg=C["ok"])
        view.refresh()

    def selected_job() -> Optional[Dict[str, Any]]:
        sel = jtree.selection()
        if not sel:
            view.status_lbl.configure(text="先选中一个作业", fg=C["warn"])
            return None
        return app.oc.job(sel[0])

    def job_cancel():
        job = selected_job()
        if job:
            r = app.oc.cancel_job(job["id"])
            view.status_lbl.configure(text=r.get("message", ""),
                                      fg=C["ok"] if r.get("ok") else C["err"])
            view.refresh()

    def job_retry():
        job = selected_job()
        if job:
            r = app.oc.retry_job(job["id"])
            view.status_lbl.configure(
                text=(f"已重试：{r.get('job_id')}" if r.get("ok") else r.get("message")),
                fg=C["ok"] if r.get("ok") else C["err"])
            view.refresh()

    def job_delete():
        job = selected_job()
        if job and messagebox.askyesno("删除作业", f"删除「{job['name']}」这条历史记录？"):
            r = app.oc.delete_job(job["id"])
            view.status_lbl.configure(text=("已删除" if r.get("ok") else r.get("message")),
                                      fg=C["ok"] if r.get("ok") else C["err"])
            view.refresh()

    def show_job(_e=None):
        _sched_show_job(view)

    view.show_job = show_job
    jtree.bind("<<TreeviewSelect>>", show_job)
    for text, cmd, kind in (("刷新", lambda: view.refresh(), "ghost"),
                            ("入队当前流程", enqueue_current, "primary"),
                            ("取消", job_cancel, "warn"), ("重试", job_retry, "ghost"),
                            ("删除", job_delete, "ghost")):
        _button(jbar, text, cmd, kind).pack(side="right", padx=3)


def _sched_show_approval(view) -> None:
    sel = view.atree.selection()
    if not sel:
        return
    ap = view.app.history.get_approval(sel[0])
    if not ap:
        return
    view.adetail.delete("1.0", "end")
    view.adetail.insert(
        "1.0", f"作业：{ap.get('job_name')} · 运行：{ap.get('run_id') or '-'}\n"
               f"步骤：第 {ap.get('step_index')} 步 {ap.get('step_name')}\n"
               f"状态：{ap.get('status')} · 决策：{ap.get('decided') or '-'} {ap.get('note') or ''}\n\n"
               f"{ap.get('prompt') or ''}")


def _sched_approval_actions(view, abar, atree, adetail):
    """审批页的动作：批准并续跑 / 拒绝；默认只放行这一步。"""
    app, C, win = view.app, view.C, view.win

    def show_approval(_e=None):
        _sched_show_approval(view)

    def selected_approval():
        sel = atree.selection()
        if not sel:
            view.status_lbl.configure(text="先选中一条待审批记录", fg=C["warn"])
            return None
        return app.history.get_approval(sel[0])

    def approve_selected():
        ap = selected_approval()
        if not ap:
            return
        if not messagebox.askyesno("批准高风险动作",
                                   f"批准「{ap.get('job_name')}」第 {ap.get('step_index')} 步 "
                                   f"{ap.get('step_name')}？\n\n批准后只放行这一步，并从失败步骤续跑。",
                                   parent=win):
            return
        r = app.oc.approve(ap["id"])
        view.status_lbl.configure(text=r.get("message") or "",
                                  fg=C["ok"] if r.get("ok") else C["err"])
        view.refresh()

    def reject_selected():
        ap = selected_approval()
        if not ap:
            return
        if not messagebox.askyesno("拒绝高风险动作",
                                   f"拒绝后该作业保持失败，不会执行这一步。\n\n拒绝审批 {ap.get('id')}？",
                                   parent=win):
            return
        r = app.oc.reject(ap["id"], "人工拒绝")
        view.status_lbl.configure(text="已拒绝" if r.get("ok") else (r.get("message") or ""),
                                 fg=C["warn"] if r.get("ok") else C["err"])
        view.refresh()

    view.show_approval = show_approval
    atree.bind("<<TreeviewSelect>>", show_approval)
    _button(abar, "刷新", lambda: view.refresh(), "ghost").pack(side="right", padx=3)
    _button(abar, "批准并续跑", approve_selected, "primary").pack(side="right", padx=3)
    _button(abar, "拒绝", reject_selected, "warn").pack(side="right", padx=3)
    tk.Label(abar, text="调度遇到支付/删除/提交等硬黑名单时，默认停在这里等人工批准",
             bg=C["panel"], fg=C["sub"], font=(app.th["family"], 8)).pack(side="left")


def _sched_refresh(view) -> None:
    """把库里的作业/计划/审批刷到三张表上；开着自动刷新就 2.5 秒后再来一次。"""
    app, C, win = view.app, view.C, view.win
    stat_lbls, state_lbl, status_lbl = view.stat_lbls, view.state_lbl, view.status_lbl
    jtree, stree, atree = view.jtree, view.stree, view.atree
    auto_var = view.auto_var
    try:
        if not win.winfo_exists():
            return
        st = app.oc.stats()
        for k, l in stat_lbls.items():
            l.configure(text=str(st.get(k, 0)))
        state_lbl.configure(
            text=("worker 运行中" if app.oc.worker_alive else "worker 未启动")
                 + (" · API 已开" if getattr(app.oc, "_http", None) else " · API 未开"),
            fg=C["ok"] if app.oc.worker_alive else C["warn"])

        jtree.delete(*jtree.get_children())
        for j in app.oc.jobs(100):
            state = str(j.get("state") or "")
            tag = state if state in ("done", "failed", "running", "pending", "cancelled") else ""
            jtree.insert("", "end", iid=j["id"], tags=(tag,),
                         values=(_fmt_time(j.get("created")), j.get("name"),
                                 STATE_CN.get(state, state),
                                 f"{j.get('attempt') or 1}/{j.get('retries') or 0}",
                                 _duration(j), (j.get("alert") or "")[:80]))

        stree.delete(*stree.get_children())
        for s in app.oc.schedules():
            enabled = bool(s.get("enabled"))
            stree.insert("", "end", iid=s["id"], tags=("" if enabled else "off",),
                         values=(s.get("name") or Path(str(s["workflow"])).stem,
                                 Path(str(s["workflow"])).name,
                                 f"{s.get('every_minutes')} 分",
                                 _fmt_time(s.get("next_run")),
                                 "启用" if enabled else "停用",
                                 _fmt_time(s.get("last_run")),
                                 (s.get("last_state") or s.get("alert") or "-")[:60]))

        prev_ap = atree.selection()
        atree.delete(*atree.get_children())
        for ap in app.oc.approvals(None, 100):
            s = str(ap.get("status") or "")
            atree.insert("", "end", iid=ap["id"], tags=("pending" if s == "pending" else s,),
                         values=(_fmt_time(ap.get("created")), ap.get("job_name"),
                                 f"{ap.get('step_index')}. {ap.get('step_name')}",
                                 ap.get("risk"), {"pending": "待审批", "approved": "已批准",
                                                  "rejected": "已拒绝"}.get(s, s)))
        if prev_ap and prev_ap[0] in atree.get_children():
            atree.selection_set(prev_ap[0])
        elif not atree.selection() and atree.get_children():
            for iid in atree.get_children():
                if atree.item(iid, "tags") and "pending" in atree.item(iid, "tags"):
                    atree.selection_set(iid)
                    view.show_approval()
                    break
        if not jtree.selection() and jtree.get_children():
            jtree.selection_set(jtree.get_children()[0])
            view.show_job()
    except Exception as e:
        try:
            status_lbl.configure(text=f"刷新失败：{e}", fg=C["err"])
        except Exception:
            pass
    finally:
        if auto_var.get():
            try:
                win.after(2500, view.refresh)
            except Exception:
                pass


def _sched_schedule_dialog(view, edit: Optional[Dict[str, Any]] = None):
    """新增/编辑定时计划的小弹窗。"""
    app, C, win = view.app, view.C, view.win
    wf_values = [str(p) for p in sorted((ROOT / "workflows").glob("*.json"))]
    if app.wf.path and str(app.wf.path) not in wf_values:
        wf_values.insert(0, str(app.wf.path))
    if edit and str(edit.get("workflow")) not in wf_values:
        wf_values.insert(0, str(edit["workflow"]))
    d = tk.Toplevel(win)
    d.title("编辑计划" if edit else "新增计划")
    d.configure(bg=C["bg"])
    d.geometry("640x260")
    d.transient(win)
    frm = tk.Frame(d, bg=C["bg"])
    frm.pack(fill="both", expand=True, padx=16, pady=12)
    tk.Label(frm, text="计划名称", bg=C["bg"], fg=C["sub"]).grid(row=0, column=0, sticky="w", pady=5)
    name_v = tk.StringVar(value=(edit or {}).get("name") or "")
    tk.Entry(frm, textvariable=name_v, bg=C["panel2"], fg=C["text"], relief="flat", bd=0,
             insertbackground=C["text"]).grid(row=0, column=1, sticky="we", pady=5)
    tk.Label(frm, text="流程文件", bg=C["bg"], fg=C["sub"]).grid(row=1, column=0, sticky="w", pady=5)
    wf_v = tk.StringVar(value=(edit or {}).get("workflow") or (wf_values[0] if wf_values else ""))
    ttk.Combobox(frm, textvariable=wf_v, values=wf_values, state="readonly").grid(
        row=1, column=1, sticky="we", pady=5)
    tk.Label(frm, text="间隔（分钟）", bg=C["bg"], fg=C["sub"]).grid(row=2, column=0, sticky="w", pady=5)
    every_v = tk.IntVar(value=int((edit or {}).get("every_minutes") or 60))
    tk.Spinbox(frm, from_=1, to=10080, textvariable=every_v, bg=C["panel2"], fg=C["text"],
               relief="flat", bd=0).grid(row=2, column=1, sticky="w", pady=5)
    tk.Label(frm, text="失败重试", bg=C["bg"], fg=C["sub"]).grid(row=3, column=0, sticky="w", pady=5)
    retry_v = tk.IntVar(value=int((edit or {}).get("retries") or 0))
    tk.Spinbox(frm, from_=0, to=5, textvariable=retry_v, bg=C["panel2"], fg=C["text"],
               relief="flat", bd=0).grid(row=3, column=1, sticky="w", pady=5)
    enabled_v = tk.BooleanVar(value=bool((edit or {}).get("enabled", 1)))
    tk.Checkbutton(frm, text="启用", variable=enabled_v, bg=C["bg"], fg=C["sub"],
                   selectcolor=C["panel2"], activebackground=C["bg"], bd=0).grid(
        row=4, column=1, sticky="w", pady=5)
    try:
        ep = json.loads((edit or {}).get("params") or "{}")
    except Exception:
        ep = {}
    allow_v = tk.BooleanVar(value=bool(ep.get("allow_high_risk")))
    tk.Checkbutton(frm, text="允许高风险动作（支付/删除/发送等，慎用）", variable=allow_v,
                   bg=C["bg"], fg=C["warn"], selectcolor=C["panel2"],
                   activebackground=C["bg"], bd=0).grid(row=5, column=1, sticky="w", pady=5)
    frm.columnconfigure(1, weight=1)

    def save():
        wf = wf_v.get().strip()
        if not wf:
            view.status_lbl.configure(text="流程文件不能为空", fg=C["err"])
            return
        name = name_v.get().strip() or Path(wf).stem
        try:
            every = max(1, int(every_v.get()))
            retries = max(0, int(retry_v.get()))
        except Exception:
            view.status_lbl.configure(text="间隔/重试必须是数字", fg=C["err"])
            return
        params = {"allow_high_risk": bool(allow_v.get())}
        if edit:
            app.oc.update_schedule(edit["id"], every_minutes=every, enabled=enabled_v.get(),
                                   name=name, retries=retries, params=params)
            view.status_lbl.configure(text="计划已更新", fg=C["ok"])
        else:
            sid = app.oc.add_schedule(wf, every, name, retries=retries, params=params)
            if not enabled_v.get():
                app.oc.update_schedule(sid, enabled=False)
            view.status_lbl.configure(text=f"计划已新增：{sid}", fg=C["ok"])
        d.destroy()
        view.refresh()

    foot = tk.Frame(d, bg=C["bg"])
    foot.pack(fill="x", padx=16, pady=(0, 12))
    _button(foot, "保存", save, "primary").pack(side="right")
    _button(foot, "取消", d.destroy, "ghost").pack(side="right", padx=8)
    return d


def open_scheduler(app):
    """调度中心主窗：作业队列 / 定时计划 / 高风险审批。

    原来是一个 453 行的函数，控件、闭包、刷新、弹窗全挤在一起。现在分工是：
        外壳（窗口 + 页头 + 统计条 + 四个页签 + 底部条）
        动作（_sched_job_actions / _sched_approval_actions）
        刷新（_sched_refresh，2.5 秒轮询）
        弹窗（_sched_schedule_dialog）
    各段之间只通过 _SchedView 传控件，不再靠闭包互抓。
    """
    existing = getattr(app, "_scheduler_win", None)
    if existing is not None:
        try:
            if existing.winfo_exists():
                existing.lift()
                existing.focus_force()
                return existing
        except Exception:
            app._scheduler_win = None

    C = theme.C
    win = tk.Toplevel(app)
    app._scheduler_win = win
    win.title("小莹 · 调度中心")
    win.configure(bg=C["bg"])
    win.geometry("1120x720+60+40")
    win.minsize(900, 560)

    view = _SchedView(app, C, win)
    view.state_lbl = _sched_head(app, C, win)

    body = tk.Frame(win, bg=C["bg"])
    body.pack(fill="both", expand=True, padx=16, pady=4)

    view.stat_lbls, retries_var, allow_high_var = _sched_stats(app, C, body)

    # 底部条先建不 pack：pack 顺序留到最后，布局才跟原来一致
    foot, view.status_lbl, view.auto_var = _sched_footer(app, C, win)

    nb = ttk.Notebook(body)
    nb.pack(fill="both", expand=True)

    jbar, view.jtree, view.jdetail = _sched_jobs_tab(app, C, nb)
    _sched_job_actions(view, jbar, view.jtree, view.jdetail, retries_var, allow_high_var)

    sbar, view.stree = _sched_plans_tab(app, C, nb)

    abar, view.atree, view.adetail = _sched_approvals_tab(app, C, nb)
    _sched_approval_actions(view, abar, view.atree, view.adetail)

    def refresh():
        _sched_refresh(view)

    view.refresh = refresh

    def selected_schedule():
        sel = view.stree.selection()
        if not sel:
            view.status_lbl.configure(text="先选中一个计划", fg=C["warn"])
            return None
        return app.oc.schedule(sel[0])

    def schedule_dialog(edit: Optional[Dict[str, Any]] = None):
        return _sched_schedule_dialog(view, edit)

    def sched_toggle():
        s = selected_schedule()
        if s:
            app.oc.update_schedule(s["id"], enabled=not bool(s.get("enabled")))
            refresh()

    def sched_run():
        s = selected_schedule()
        if s:
            r = app.oc.run_schedule_now(s["id"])
            view.status_lbl.configure(
                text=(f"已入队：{r.get('job_id')}" if r.get("ok") else r.get("message")),
                fg=C["ok"] if r.get("ok") else C["err"])
            refresh()

    def sched_delete():
        s = selected_schedule()
        if s and messagebox.askyesno("删除计划", f"删除「{s.get('name')}」？"):
            app.oc.delete_schedule(s["id"])
            view.status_lbl.configure(text="计划已删除", fg=C["ok"])
            refresh()

    for text, cmd, kind in (("新增计划", lambda: schedule_dialog(None), "primary"),
                            ("编辑", lambda: selected_schedule() and schedule_dialog(selected_schedule()),
                             "ghost"),
                            ("启用/停用", sched_toggle, "ghost"), ("立即运行", sched_run, "accent"),
                            ("删除", sched_delete, "ghost")):
        _button(sbar, text, cmd, kind).pack(side="right", padx=3)

    def start_all():
        app.oc.start_http()
        app.oc.start_worker()
        view.status_lbl.configure(text="调度 worker 已启动", fg=C["ok"])
        refresh()

    def stop_all():
        app.oc.stop_worker()
        view.status_lbl.configure(text="已请求停止 worker（当前作业会尽快退出）", fg=C["warn"])
        refresh()

    def open_api():
        import webbrowser
        webbrowser.open(app.oc.url + "/api/health")

    # 底部条到这里才 pack：body 已占满，foot 落底不会把表格挤扁
    foot.pack(fill="x", padx=16, pady=(2, 10))
    for text, cmd, kind in (("关闭", win.destroy, "ghost"), ("启动调度", start_all, "primary"),
                            ("停止调度", stop_all, "warn"), ("打开 API", open_api, "ghost")):
        _button(foot, text, cmd, kind).pack(side="right", padx=4)
    tk.Checkbutton(foot, text="自动刷新", variable=view.auto_var, bg=C["bg"], fg=C["sub"],
                   selectcolor=C["panel2"], activebackground=C["bg"], bd=0).pack(side="right", padx=10)

    def on_close():
        try:
            app._scheduler_win = None
            win.destroy()
        except Exception:
            pass

    win.protocol("WM_DELETE_WINDOW", on_close)
    refresh()
    return win


def _button(parent, text, command, kind="ghost"):
    C = theme.C
    bg = {"primary": C["accent"], "accent": C["accent2"], "warn": C["warn"]}.get(kind, C["panel2"])
    fg = "#ffffff" if kind in ("primary", "accent", "warn") else C["text"]
    return tk.Button(parent, text=text, command=command, bg=bg, fg=fg, relief="flat", bd=0,
                     font=("Microsoft YaHei", 8, "bold" if kind in ("primary", "accent") else "normal"),
                     cursor="hand2", padx=8, pady=3)
