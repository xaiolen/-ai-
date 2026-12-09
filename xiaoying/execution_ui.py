# -*- coding: utf-8 -*-
"""设置 · 执行节点（本地 / Windows / GitHub Actions）。"""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import ttk, messagebox
from typing import Any, Dict

from . import execution_nodes as en
from . import theme
from .config import save_config


def open_window(app) -> tk.Toplevel:
    C = theme.C
    cfg = app.cfg
    ec = en.merged(cfg)
    win = tk.Toplevel(app)
    win.title("执行节点 · 本地 / Windows / GitHub Actions")
    win.configure(bg=C["bg"])
    win.geometry("820x650")
    win.transient(app)
    win.grab_set()

    head = tk.Frame(win, bg=C["bg"])
    head.pack(fill="x", padx=16, pady=(14, 4))
    tk.Label(head, text="执行节点", bg=C["bg"], fg=C["text"],
             font=(app.th["family"], 13, "bold")).pack(side="left")
    tk.Label(head, text="一条流程只落一个节点；桌面/Office 强制 Windows，纯任务才上云",
             bg=C["bg"], fg=C["sub"], font=(app.th["family"], 8)).pack(side="left", padx=10)

    mode_var = tk.StringVar(value={"local": "本地", "auto": "自动路由", "windows": "Windows 节点",
                                   "cloud": "GitHub 云端"}.get(str(ec.get("mode")), "本地"))
    row = tk.Frame(win, bg=C["bg"])
    row.pack(fill="x", padx=16, pady=4)
    tk.Label(row, text="运行模式", bg=C["bg"], fg=C["sub"], font=(app.th["family"], 9)).pack(side="left")
    cb = ttk.Combobox(row, textvariable=mode_var, values=["本地", "自动路由", "Windows 节点", "GitHub 云端"],
                      state="readonly", width=14, font=(app.th["family"], 9))
    cb.pack(side="left", padx=8)
    fallback = tk.BooleanVar(value=bool(ec.get("fallback_local", True)))
    tk.Checkbutton(row, text="节点不可用时回退本地", variable=fallback, bg=C["bg"], fg=C["sub"],
                   selectcolor=C["panel2"], activebackground=C["bg"],
                   font=(app.th["family"], 9)).pack(side="left", padx=12)

    # ---------------- Windows 节点 ----------------
    box1 = tk.LabelFrame(win, text=" Windows 节点（桌面 / Office / 看屏）", bg=C["bg"], fg=C["text"],
                         bd=1, relief="solid", font=(app.th["family"], 9, "bold"))
    box1.pack(fill="x", padx=16, pady=(10, 6))
    w = ec["windows"]
    win_on = tk.BooleanVar(value=bool(w.get("enabled")))
    win_url = tk.StringVar(value=str(w.get("url") or ""))
    win_tok = tk.StringVar(value=str(w.get("token") or ""))
    win_timeout = tk.StringVar(value=str(w.get("timeout") or 1800))
    win_verify = tk.BooleanVar(value=bool(w.get("tls_verify", True)))
    win_ca = tk.StringVar(value=str(w.get("tls_ca") or ""))
    win_sig = tk.BooleanVar(value=bool(w.get("require_signature", True)))
    tk.Checkbutton(box1, text="启用", variable=win_on, bg=C["bg"], fg=C["sub"],
                   selectcolor=C["panel2"], activebackground=C["bg"],
                   font=(app.th["family"], 9)).grid(row=0, column=0, sticky="w", padx=8, pady=4)
    tk.Label(box1, text="URL", bg=C["bg"], fg=C["sub"], font=(app.th["family"], 9)).grid(row=0, column=1, sticky="w")
    tk.Entry(box1, textvariable=win_url, bg=C["panel2"], fg=C["text"], relief="flat", width=46,
             insertbackground=C["text"], font=(app.th["family"], 9)).grid(row=0, column=2, sticky="w", padx=6, pady=4)
    tk.Label(box1, text="Token", bg=C["bg"], fg=C["sub"], font=(app.th["family"], 9)).grid(row=1, column=1, sticky="w")
    tk.Entry(box1, textvariable=win_tok, bg=C["panel2"], fg=C["text"], relief="flat", width=30, show="*",
             insertbackground=C["text"], font=(app.th["family"], 9)).grid(row=1, column=2, sticky="w", padx=6, pady=4)
    tk.Label(box1, text="超时(s)", bg=C["bg"], fg=C["sub"], font=(app.th["family"], 9)).grid(row=1, column=3, sticky="w")
    tk.Entry(box1, textvariable=win_timeout, bg=C["panel2"], fg=C["text"], relief="flat", width=8,
             insertbackground=C["text"], font=(app.th["family"], 9)).grid(row=1, column=4, sticky="w", padx=4)
    tk.Checkbutton(box1, text="HMAC 签名", variable=win_sig, bg=C["bg"], fg=C["sub"],
                   selectcolor=C["panel2"], activebackground=C["bg"],
                   font=(app.th["family"], 8)).grid(row=2, column=0, columnspan=2, sticky="w", padx=8)
    tk.Checkbutton(box1, text="校验 TLS 证书", variable=win_verify, bg=C["bg"], fg=C["sub"],
                   selectcolor=C["panel2"], activebackground=C["bg"],
                   font=(app.th["family"], 8)).grid(row=2, column=2, sticky="w", padx=4)
    tk.Label(box1, text="CA 文件", bg=C["bg"], fg=C["sub"], font=(app.th["family"], 8)).grid(
        row=2, column=3, sticky="w")
    tk.Entry(box1, textvariable=win_ca, bg=C["panel2"], fg=C["text"], relief="flat", width=22,
             insertbackground=C["text"], font=(app.th["family"], 8)).grid(
        row=2, column=4, sticky="w", padx=4)
    win_state = tk.Label(box1, text="", bg=C["bg"], fg=C["sub"], font=(app.th["family"], 8))
    win_state.grid(row=3, column=1, columnspan=4, sticky="w", pady=(0, 4))

    # ---------------- GitHub ----------------
    box2 = tk.LabelFrame(win, text=" GitHub Actions（纯数据 / 网页 / 报表）", bg=C["bg"], fg=C["text"],
                         bd=1, relief="solid", font=(app.th["family"], 9, "bold"))
    box2.pack(fill="x", padx=16, pady=6)
    g = ec["github"]
    gh_on = tk.BooleanVar(value=bool(g.get("enabled")))
    gh_repo = tk.StringVar(value=str(g.get("repo") or ""))
    gh_wf = tk.StringVar(value=str(g.get("workflow") or "xiaoying-task.yml"))
    gh_ref = tk.StringVar(value=str(g.get("ref") or "main"))
    gh_tok = tk.StringVar(value=str(g.get("token") or ""))
    tk.Checkbutton(box2, text="启用", variable=gh_on, bg=C["bg"], fg=C["sub"],
                   selectcolor=C["panel2"], activebackground=C["bg"],
                   font=(app.th["family"], 9)).grid(row=0, column=0, sticky="w", padx=8, pady=4)
    tk.Label(box2, text="仓库", bg=C["bg"], fg=C["sub"], font=(app.th["family"], 9)).grid(row=0, column=1, sticky="w")
    tk.Entry(box2, textvariable=gh_repo, bg=C["panel2"], fg=C["text"], relief="flat", width=28,
             insertbackground=C["text"], font=(app.th["family"], 9)).grid(row=0, column=2, sticky="w", padx=4, pady=4)
    tk.Label(box2, text="owner/repo，例如 me/xiaoying", bg=C["bg"], fg=C["sub"],
             font=(app.th["family"], 8)).grid(row=0, column=4, sticky="w")
    tk.Label(box2, text="工作流", bg=C["bg"], fg=C["sub"], font=(app.th["family"], 9)).grid(row=1, column=1, sticky="w")
    tk.Entry(box2, textvariable=gh_wf, bg=C["panel2"], fg=C["text"], relief="flat", width=26,
             insertbackground=C["text"], font=(app.th["family"], 9)).grid(row=1, column=2, sticky="w", padx=4, pady=4)
    tk.Label(box2, text="分支", bg=C["bg"], fg=C["sub"], font=(app.th["family"], 9)).grid(row=1, column=3, sticky="w")
    tk.Entry(box2, textvariable=gh_ref, bg=C["panel2"], fg=C["text"], relief="flat", width=9,
             insertbackground=C["text"], font=(app.th["family"], 9)).grid(row=1, column=4, sticky="w", padx=4)
    tk.Label(box2, text="Token", bg=C["bg"], fg=C["sub"], font=(app.th["family"], 9)).grid(row=2, column=1, sticky="w")
    tk.Entry(box2, textvariable=gh_tok, bg=C["panel2"], fg=C["text"], relief="flat", width=40, show="*",
             insertbackground=C["text"], font=(app.th["family"], 9)).grid(row=2, column=2, columnspan=2,
                                                                          sticky="w", padx=4, pady=4)
    tk.Label(box2, text="仓库需先推入本项目代码（xiaoying/、scripts/），不能只放 workflow",
             bg=C["bg"], fg=C["warn"], font=(app.th["family"], 8)).grid(
        row=3, column=1, columnspan=4, sticky="w", pady=(0, 2))
    gh_state = tk.Label(box2, text="", bg=C["bg"], fg=C["sub"], font=(app.th["family"], 8))
    gh_state.grid(row=4, column=1, columnspan=4, sticky="w", pady=(0, 4))

    # ---------------- 路由预览 ----------------
    box3 = tk.LabelFrame(win, text="当前流程路由预览", bg=C["bg"], fg=C["text"],
                         bd=1, relief="solid", font=(app.th["family"], 9, "bold"))
    box3.pack(fill="both", expand=True, padx=16, pady=6)
    preview = tk.Text(box3, height=8, bg=C["panel2"], fg=C["text"], relief="flat", wrap="word",
                      insertbackground=C["text"], font=(app.th["family"], 9))
    preview.pack(fill="both", expand=True, padx=8, pady=6)

    def refresh_preview():
        route = en.route_workflow(app.wf, config_now(), force={
            "本地": "local", "自动路由": "auto", "Windows 节点": "windows", "GitHub 云端": "cloud"}.get(mode_var.get()))
        text = (f"判定：{route.backend}\n原因：{route.reason}\n"
                f"步骤统计：Windows {route.counts.get('windows',0)} / 云端 {route.counts.get('cloud',0)} / 纯任务 {route.counts.get('pure',0)}\n"
                f"回退：{'是' if route.fallback else '否'}\n")
        if route.warnings:
            text += "告警：\n" + "\n".join("· " + w for w in route.warnings)
        preview.configure(state="normal")
        preview.delete("1.0", "end")
        preview.insert("1.0", text)
        preview.configure(state="disabled")

    def config_now() -> Dict[str, Any]:
        e = en.merged(cfg)
        e["mode"] = {"本地": "local", "自动路由": "auto", "Windows 节点": "windows",
                     "GitHub 云端": "cloud"}.get(mode_var.get(), "local")
        e["fallback_local"] = bool(fallback.get())
        e["windows"] = {"enabled": bool(win_on.get()), "url": win_url.get().strip(),
                        "token": win_tok.get().strip(), "timeout": _int(win_timeout.get(), 1800),
                        "poll_interval": 1.0,
                        "require_signature": bool(win_sig.get()),
                        "tls_verify": bool(win_verify.get()),
                        "tls_ca": win_ca.get().strip()}
        e["github"] = {"enabled": bool(gh_on.get()), "repo": gh_repo.get().strip(),
                       "workflow": gh_wf.get().strip() or "xiaoying-task.yml",
                       "ref": gh_ref.get().strip() or "main", "token": gh_tok.get().strip(),
                       "timeout": 1800, "artifact": "xiaoying-result"}
        return e

    def test_win():
        win_state.configure(text="测试中…", fg=C["warn"])
        def work():
            r = en.check_windows_node(config_now())
            def done():
                d = r.get("data", {}) or {}
                win_state.configure(text=(("✓ " + str(d.get("host") or "节点在线") +
                                           f" · TLS {'开' if d.get('tls') else '关'} · 签名 {d.get('signature','off')}")
                                          if r.get("ok") else ("✗ " + str(r.get("message") or r.get("status")))),
                                    fg=C["ok"] if r.get("ok") else C["err"])
            win.after(0, done)
        threading.Thread(target=work, name="node-check", daemon=True).start()

    def test_gh():
        gh_state.configure(text="测试中…", fg=C["warn"])
        def work():
            r = en.check_github(config_now())
            def done():
                gh_state.configure(text=("✓ 可访问，工作流 " + str(len(r.get("workflows") or [])) + " 个") if r.get("ok")
                                   else ("✗ " + str(r.get("message") or r.get("status"))),
                                   fg=C["ok"] if r.get("ok") else C["err"])
            win.after(0, done)
        threading.Thread(target=work, name="github-check", daemon=True).start()

    def save():
        cfg["execution"] = config_now()
        save_config(cfg)
        app.log("执行节点配置已保存", "ok")
        refresh_preview()
        messagebox.showinfo("执行节点", "已保存。运行流程时会按此路由。", parent=win)

    btnrow = tk.Frame(win, bg=C["bg"])
    btnrow.pack(fill="x", padx=16, pady=(0, 12))
    app._btn(btnrow, "测试 Windows", test_win, kind="ghost", small=True).pack(side="left", padx=4)
    app._btn(btnrow, "测试 GitHub", test_gh, kind="ghost", small=True).pack(side="left", padx=4)
    app._btn(btnrow, "刷新预览", refresh_preview, kind="ghost", small=True).pack(side="left", padx=4)
    app._btn(btnrow, "保存", save, kind="primary").pack(side="right", padx=4)
    app._btn(btnrow, "关闭", win.destroy, kind="ghost").pack(side="right", padx=4)

    cb.bind("<<ComboboxSelected>>", lambda e: refresh_preview())
    refresh_preview()
    return win


def _int(v, default):
    try:
        return int(float(v))
    except Exception:
        return default
