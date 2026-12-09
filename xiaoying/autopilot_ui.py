# -*- coding: utf-8 -*-
"""自主模式对话框：任务、目标、步数、停止与虚拟电脑启动。"""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import messagebox
from typing import Any, Dict

from . import theme
from .autopilot import Autopilot
from .config import ROOT, save_config
from .desktop import (HostTarget, WindowTarget, launch_hyperv, launch_sandbox,
                      probe, write_sandbox_config)


class AutopilotDialog:
    def __init__(self, app):
        self.app = app
        self.cfg = app.cfg
        self.stop_event = threading.Event()
        self.running = False

        C = theme.C
        self.win = tk.Toplevel(app)
        self.win.title("自主模式 · 让 AI 连续操作屏幕")
        self.win.configure(bg=C["bg"])
        sw = int(self.win.winfo_screenwidth() or 1280)
        sh = int(self.win.winfo_screenheight() or 800)
        w, h = min(760, max(560, sw - 60)), min(680, max(520, sh - 100))
        self.win.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 2)}")
        self.win.transient(app)
        self.win.grab_set()

        self._build()

    def _build(self) -> None:
        C = theme.C
        fam = self.app.th["family"]
        pad = {"padx": 18, "pady": 5}

        tk.Label(self.win, text="任务目标（一行一个，按顺序执行）", bg=C["bg"], fg=C["sub"],
                 font=(fam, 9)).pack(anchor="w", **pad)
        self.goal = tk.Text(self.win, height=5, bg=C["panel2"], fg=C["text"], relief="flat",
                            insertbackground=C["text"], font=(fam, 10), wrap="word")
        self.goal.pack(fill="x", padx=18, pady=(0, 8), ipady=4)
        self.goal.insert("1.0", "打开记事本，输入「小莹自主模式测试」，保存到桌面。")

        row = tk.Frame(self.win, bg=C["bg"])
        row.pack(fill="x", padx=18, pady=4)
        tk.Label(row, text="最多步数", bg=C["bg"], fg=C["sub"], font=(fam, 9)).pack(side="left")
        self.steps = tk.StringVar(value=str((self.cfg.get("autopilot") or {}).get("max_steps", 20)))
        tk.Spinbox(row, from_=1, to=60, textvariable=self.steps, width=5, relief="flat",
                   bg=C["panel2"], fg=C["text"], font=(fam, 9)).pack(side="left", padx=(6, 18))
        tk.Label(row, text="最多秒数", bg=C["bg"], fg=C["sub"], font=(fam, 9)).pack(side="left")
        self.seconds = tk.StringVar(value=str((self.cfg.get("autopilot") or {}).get("max_seconds", 600)))
        tk.Spinbox(row, from_=30, to=3600, increment=30, textvariable=self.seconds, width=7,
                   relief="flat", bg=C["panel2"], fg=C["text"], font=(fam, 9)).pack(side="left", padx=6)
        self.allow_sensitive = tk.BooleanVar(value=bool((self.cfg.get("autopilot") or {}).get("allow_sensitive", False)))
        tk.Checkbutton(row, text="允许不可逆动作", variable=self.allow_sensitive, bg=C["bg"], fg=C["sub"],
                       activebackground=C["bg"], selectcolor=C["panel2"],
                       font=(fam, 8)).pack(side="right")
        self.use_minimind = tk.BooleanVar(value=bool((self.cfg.get("minimind") or {}).get("enabled", False)))
        tk.Checkbutton(row, text="MiniMind 小脑", variable=self.use_minimind, bg=C["bg"], fg=C["sub"],
                       activebackground=C["bg"], selectcolor=C["panel2"],
                       font=(fam, 8)).pack(side="right", padx=(0, 10))

        tk.Label(self.win, text="操作目标", bg=C["bg"], fg=C["sub"], font=(fam, 9)).pack(anchor="w", padx=18, pady=(8, 2))
        self.target_mode = tk.StringVar(value=str((self.cfg.get("autopilot") or {}).get("target", "host")))
        trow = tk.Frame(self.win, bg=C["bg"])
        trow.pack(fill="x", padx=18)
        for val, text in (("host", "本机整屏"), ("window", "指定窗口"),
                          ("sandbox", "Windows 沙盒"), ("hyperv", "Hyper-V / vmconnect")):
            tk.Radiobutton(trow, text=text, value=val, variable=self.target_mode, bg=C["bg"],
                           fg=C["text"], activebackground=C["bg"], selectcolor=C["panel2"],
                           font=(fam, 9), command=self._sync_target).pack(side="left", padx=(0, 14))

        self.title_row = tk.Frame(self.win, bg=C["bg"])
        self.title_row.pack(fill="x", padx=18, pady=4)
        tk.Label(self.title_row, text="窗口标题包含", bg=C["bg"], fg=C["sub"], font=(fam, 9)).pack(side="left")
        self.window_title = tk.StringVar(value=str((self.cfg.get("autopilot") or {}).get("window_title", "")))
        tk.Entry(self.title_row, textvariable=self.window_title, bg=C["panel2"], fg=C["text"],
                 relief="flat", insertbackground=C["text"], font=(fam, 9)).pack(side="left", fill="x",
                                                                                  expand=True, padx=8, ipady=3)

        self.vm_row = tk.Frame(self.win, bg=C["bg"])
        self.vm_row.pack(fill="x", padx=18, pady=4)
        tk.Label(self.vm_row, text="Hyper-V 虚拟机名", bg=C["bg"], fg=C["sub"], font=(fam, 9)).pack(side="left")
        self.vm_name = tk.StringVar(value=str(((self.cfg.get("autopilot") or {}).get("hyperv") or {}).get("vm_name", "")))
        tk.Entry(self.vm_row, textvariable=self.vm_name, bg=C["panel2"], fg=C["text"], relief="flat",
                 insertbackground=C["text"], font=(fam, 9)).pack(side="left", fill="x", expand=True, padx=8, ipady=3)

        cap = probe()
        text = ("能力：Windows 沙盒 %s ｜ Hyper-V 控制台 %s ｜ RDP 客户端 %s\n"
                "边界：只操作目标窗口/屏幕；支付、提交、删除、发送等动作默认暂停；Esc 或 Ctrl+Alt+Q 立即停止。") % (
            "可用" if cap.get("sandbox") else "不可用",
            "可用" if cap.get("hyperv_console") else "不可用",
            "可用" if cap.get("rdp_client") else "不可用")
        self.cap_lbl = tk.Label(self.win, text=text, bg=C["bg"], fg=C["warn"], justify="left",
                                wraplength=700, font=(fam, 8))
        self.cap_lbl.pack(anchor="w", padx=18, pady=(6, 2))

        self.status = tk.Label(self.win, text="就绪", bg=C["bg"], fg=C["sub"], justify="left",
                               wraplength=700, font=(fam, 9))
        self.status.pack(anchor="w", padx=18, pady=(4, 2))

        btns = tk.Frame(self.win, bg=C["bg"])
        btns.pack(fill="x", padx=18, pady=12)
        self.btn_launch = self.app._btn(btns, "启动虚拟电脑", self._launch_vm, kind="ghost")
        self.btn_launch.pack(side="left")
        self.btn_stop = self.app._btn(btns, "■ 停止", self.stop, kind="danger")
        self.btn_stop.pack(side="right", padx=6)
        self.btn_start = self.app._btn(btns, "▶ 开始自主执行", self.start, kind="primary")
        self.btn_start.pack(side="right", padx=6)
        self.btn_close = self.app._btn(btns, "关闭", self._close, kind="ghost")
        self.btn_close.pack(side="right", padx=6)
        self.btn_stop.configure(state="disabled")

        self._sync_target()

    # ------------------------------------------------------------ 目标
    def _sync_target(self) -> None:
        mode = self.target_mode.get()
        state = "normal" if mode == "window" else "disabled"
        for child in self.title_row.winfo_children():
            if isinstance(child, tk.Entry):
                child.configure(state=state)
        vm_state = "normal" if mode == "hyperv" else "disabled"
        for child in self.vm_row.winfo_children():
            if isinstance(child, tk.Entry):
                child.configure(state=vm_state)
        if mode == "sandbox":
            self.window_title.set(str((self.cfg.get("autopilot") or {}).get("sandbox", {}).get("wait_title", "Windows Sandbox")))
        self.btn_launch.configure(state="normal" if mode in ("sandbox", "hyperv") else "disabled")

    def _launch_vm(self) -> None:
        mode = self.target_mode.get()
        try:
            if mode == "sandbox":
                a = self.cfg.get("autopilot") or {}
                sf = str((a.get("sandbox") or {}).get("shared_folder") or (ROOT / "runtime" / "shared"))
                wsb = write_sandbox_config(ROOT / "runtime" / "sandbox.wsb", sf,
                                           memory_mb=int((a.get("sandbox") or {}).get("memory_mb", 4096)),
                                           networking=bool((a.get("sandbox") or {}).get("networking", False)))
                r = launch_sandbox(wsb)
                if not r.get("ok"):
                    messagebox.showwarning("沙盒未启动", r.get("error") or "启动失败", parent=self.win)
                    return
                self.window_title.set("Windows Sandbox")
                self.status.configure(text=f"Windows Sandbox 已启动：{wsb}", fg=theme.C["ok"])
            elif mode == "hyperv":
                name = self.vm_name.get().strip()
                if not name:
                    messagebox.showinfo("缺少虚拟机名", "先填写 Hyper-V 虚拟机名", parent=self.win)
                    return
                r = launch_hyperv(name)
                if not r.get("ok"):
                    messagebox.showwarning("虚拟机未启动", r.get("error") or "启动失败", parent=self.win)
                    return
                self.window_title.set(name)
                self.status.configure(text=f"vmconnect 已启动：{name}", fg=theme.C["ok"])
        except Exception as e:
            messagebox.showerror("启动失败", str(e), parent=self.win)

    # ------------------------------------------------------------ 运行
    def _goals(self) -> list[str]:
        text = self.goal.get("1.0", "end").strip()
        return [x.strip() for x in text.splitlines() if x.strip()]

    def start(self) -> None:
        if self.running:
            return
        goals = self._goals()
        if not goals:
            messagebox.showinfo("缺少任务", "先写任务目标", parent=self.win)
            return
        if not getattr(self.app.llm, "ready", False) and not self.use_minimind.get():
            messagebox.showwarning("模型未就绪", "先到设置页切换到 B8/B16/B24 或 cloud，或勾选 MiniMind 小脑。", parent=self.win)
            return
        if self.allow_sensitive.get():
            ok = messagebox.askyesno(
                "确认放开不可逆动作",
                "你将允许自动点击支付/提交订单/删除/发送等按钮。\n"
                "建议先在小窗口或沙盒里试跑；确认继续？",
                parent=self.win)
            if not ok:
                self.allow_sensitive.set(False)
                return
        mode = self.target_mode.get()
        title = self.window_title.get().strip()
        if mode in ("window", "sandbox", "hyperv") and not title:
            messagebox.showinfo("缺少窗口", "先填写目标窗口标题，或点「启动虚拟电脑」。", parent=self.win)
            return

        # 保存到配置（只写用户自己的 config.json，运行时才发生）
        a = self.cfg.setdefault("autopilot", {})
        a["target"] = mode
        a["window_title"] = title
        a["max_steps"] = int(float(self.steps.get() or 20))
        a["max_seconds"] = int(float(self.seconds.get() or 600))
        a["allow_sensitive"] = bool(self.allow_sensitive.get())
        mm = self.cfg.setdefault("minimind", {})
        mm["enabled"] = bool(self.use_minimind.get())
        mm["prefer"] = False
        try:
            save_config(self.cfg)
        except Exception:
            pass

        target = HostTarget() if mode == "host" else WindowTarget(title=title, mode=mode)
        from .rpa_engine import HybridDesktopEngine
        engine = HybridDesktopEngine(log=lambda m, l="info": self.app.log(m, l))
        ap = Autopilot(self.cfg, llm=self.app.llm, engine=engine,
                       target=target, stop_event=self.stop_event,
                       log=lambda m, l="info": self.app.log(m, l),
                       on_event=self._event, root=ROOT)
        self.running = True
        self.stop_event.clear()
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.status.configure(text=f"运行中：{len(goals)} 个任务 · 目标 {mode}", fg=theme.C["ok"])
        threading.Thread(target=self._worker, args=(ap, goals), name="autopilot-worker", daemon=True).start()

    def _worker(self, ap: Autopilot, goals: list[str]) -> None:
        result = ap.run_queue(goals, max_steps=int(float(self.steps.get() or 20)),
                             max_seconds=int(float(self.seconds.get() or 600)),
                             allow_sensitive=bool(self.allow_sensitive.get()))
        self.running = False
        self.app.after(0, lambda: self._done(result))

    def _done(self, result: Dict[str, Any]) -> None:
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        msg = f"结束：{result.get('status')}，任务 {len(result.get('tasks') or [])} 个"
        self.status.configure(text=msg, fg=theme.C["ok"] if result.get("ok") else theme.C["warn"])
        self.app.log("自主模式：" + msg, "ok" if result.get("ok") else "warn")
        if result.get("status") == "ask" and not result.get("ok"):
            self.app.after(0, lambda: messagebox.showwarning(
                "需要人工确认", str(result.get("message") or "当前动作需要确认后继续"), parent=self.win))
        elif result.get("status") == "error" and not result.get("ok"):
            self.app.after(0, lambda: messagebox.showwarning(
                "自主执行失败", str(result.get("message") or "检查模型/端点后重试"), parent=self.win))

    def _event(self, event: Dict[str, Any]) -> None:
        # 事件已由 Autopilot 写入日志；这里只更新状态标签
        if event.get("event") == "step":
            self.app.after(0, lambda: self.status.configure(
                text=f"第 {event.get('step')} 步 · {event.get('action')} · 画面变化 {event.get('changed')}",
                fg=theme.C["sub"]))

    def stop(self) -> None:
        self.stop_event.set()
        self.status.configure(text="正在停止…（Esc / Ctrl+Alt+Q 也可以）", fg=theme.C["warn"])

    def _close(self) -> None:
        self.stop_event.set()
        self.win.destroy()
