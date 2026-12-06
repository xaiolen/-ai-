# -*- coding: utf-8 -*-
"""运行资源（models / ollama / webview2 / playwright）的**非阻塞**后台补齐。

以前这件事在 run.py 里同步做：没资源就弹一个模态进度窗，窗口关掉之前主界面
根本不出现。首装或重装后要盯着 5.3GB 下载看半小时——这是“打开就卡住”的
最大来源。

现在改成：
- 主界面先起，用户马上能用（不依赖模型的页面照旧）；
- 补齐放在后台线程里跑，主线程只用一个小的非模态提示窗显示进度；
- 提示窗随时可关，下载继续；下次启动断点续传；
- 全部成功后自动收起，不打扰。
"""
from __future__ import annotations

import queue
import threading
import time
import traceback

from . import app_log, remote_assets

_RESOURCE_IDS = ("py", "models", "ollama", "ollama_models", "webview2", "playwright")


def _missing() -> list:
    try:
        from .config import load_config
        cfg = load_config()
        if not (cfg.get("remote_assets") or {}).get("enabled", True):
            return []
        return remote_assets.missing_packages(cfg)
    except Exception as exc:
        app_log.warn("资源体检", exc)
        return []


def start(app, delay_ms: int = 900) -> None:
    """界面起来之后调用：延迟一点再体检，避免和首屏渲染抢 CPU。"""
    def _kick() -> None:
        # 体检要联网拉资源清单（GitHub 被墙时三个候选地址会一直连到超时），
        # 以前这一步是在 Tk 主线程的 after 回调里跑的：socket.connect 一堵，
        # 界面整个假死十几秒，hang_watchdog 记成"主线程疑似卡死 6s"。
        # 现在只在线程里探，探完再回主线程画面板。
        try:
            threading.Thread(target=_probe, args=(app,),
                             name="asset-probe", daemon=True).start()
        except Exception as exc:
            app_log.warn("资源体检线程", exc)

    try:
        app.after(delay_ms, _kick)
    except Exception as exc:
        app_log.warn("资源补齐调度", exc)


def _probe(app) -> None:
    """工作线程：只做联网/磁盘判断，不碰任何 Tk 控件。"""
    miss = _missing()
    try:
        app.after(0, lambda: _boot(app, miss))
    except Exception:
        pass


def _boot(app, miss=None) -> None:
    if miss is None:
        miss = _missing()
    if not miss:
        return
    # 先看盘够不够：5.3GB 资源下到一半失败，报错是一串 WinError，用户根本看不懂，
    # 还会留下一堆残片让下次续传重新校验。空间不够就直接说清楚，不下手。
    try:
        need = remote_assets.total_bytes(miss)
        free = _free_bytes()
        if free and free < need * 1.15:
            _notice(app,
                    "这台机器的磁盘空间不够放运行资源",
                    f"还差 {_gb(need)} 运行资源要下载，本盘只剩 {_gb(free)} 可用。\n\n"
                    "挑一个：\n"
                    "· 清理本安装盘（临时文件、回收站、旧安装包），腾出 6 GB 以上；\n"
                    "· 或者把资源目录改到空间大的盘（设置 → 运行资源）。\n\n"
                    "现在先跳过下载，其余功能不受影响。")
            try:
                app.log("运行资源未下载：磁盘可用不足 " + _gb(free), "warn")
            except Exception:
                pass
            return
    except Exception as exc:
        app_log.warn("资源磁盘预检", exc)
    try:
        _Panel(app, miss)
    except Exception as exc:
        app_log.warn("资源补齐面板", exc)


def _gb(n: float) -> str:
    try:
        return f"{n / 1073741824:.1f} GB"
    except Exception:
        return "?"


def _free_bytes() -> int:
    """安装盘（代码所在的盘）剩余空间。"""
    try:
        import shutil
        from .config import ROOT
        return int(shutil.disk_usage(str(ROOT)).free)
    except Exception:
        try:
            import shutil
            import os
            return int(shutil.disk_usage(os.getcwd()).free)
        except Exception:
            return 0


def _notice(app, title: str, body: str) -> None:
    """非模态说明窗：不挡主界面，看完自己关或手动关。"""
    import tkinter as tk
    win = tk.Toplevel(app)
    win.title("小莹 AI")
    try:
        win.transient(app)
    except Exception:
        pass
    win.geometry("560x230")
    win.resizable(False, False)
    win.configure(bg="#ffffff")
    tk.Label(win, text=title, bg="#ffffff", fg="#1a1a1a", anchor="w",
             font=("Microsoft YaHei UI", 11, "bold")).pack(fill="x", padx=18, pady=(16, 6))
    tk.Label(win, text=body, bg="#ffffff", fg="#444444", anchor="w", justify="left",
             font=("Microsoft YaHei UI", 9)).pack(fill="both", expand=True, padx=18)
    tk.Button(win, text="知道了", bd=0, bg="#f2f4f6", fg="#333333",
              activebackground="#e6e9ec", font=("Microsoft YaHei UI", 9),
              command=win.destroy).pack(anchor="e", padx=18, pady=(4, 14))


class _Panel:
    """非模态进度提示：不阻塞主窗口，不抢焦点，可随手关掉。"""

    def __init__(self, app, miss: list) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.app = app
        self.q: "queue.Queue" = queue.Queue()
        self.closed = False
        self.total = 0
        self.done = 0
        self._t0 = 0.0
        self._last = (0, 0.0, 0.0)

        self.win = tk.Toplevel(app)
        self.win.title("小莹 AI · 后台准备运行资源")
        try:
            self.win.transient(app)
        except Exception:
            pass
        self.win.geometry("520x150")
        self.win.configure(bg="#ffffff")
        self.win.resizable(False, False)

        names = "、".join(str(p.get("id")) for p in miss)
        need = remote_assets.human_size(remote_assets.total_bytes(miss))
        tk.Label(self.win, text=f"正在后台准备：{names}", bg="#ffffff",
                 font=("Microsoft YaHei UI", 10, "bold"), anchor="w").pack(
            fill="x", padx=16, pady=(12, 2))
        tk.Label(self.win, text=f"共约 {need}，下载期间界面可以正常使用；关掉本窗口不影响下载。",
                 bg="#ffffff", fg="#666666", anchor="w", font=("Microsoft YaHei UI", 9)).pack(
            fill="x", padx=16)

        self.bar = ttk.Progressbar(self.win, orient="horizontal", mode="determinate", maximum=100)
        self.bar.pack(fill="x", padx=16, pady=(10, 4))

        self.info = tk.Label(self.win, text="0%", bg="#ffffff", fg="#1a7f37",
                             font=("Microsoft YaHei UI", 11, "bold"), anchor="w")
        self.info.pack(fill="x", padx=16)
        self.tip = tk.Label(self.win, text="准备中…", bg="#ffffff", fg="#333333",
                            anchor="w", font=("Microsoft YaHei UI", 9))
        self.tip.pack(fill="x", padx=16)

        tk.Button(self.win, text="最小化到后台", bd=0, bg="#f2f4f6", fg="#333333",
                  activebackground="#e6e9ec", font=("Microsoft YaHei UI", 9),
                  command=self._close).pack(anchor="e", padx=16, pady=(6, 10))

        try:
            self.win.protocol("WM_DELETE_WINDOW", self._close)
        except Exception:
            pass

        threading.Thread(target=self._worker, name="asset-boot", daemon=True).start()
        self._t0 = time.time()
        self._poll()

    # ---- 后台下载 ----
    def _worker(self) -> None:
        try:
            from .config import load_config
            cfg = load_config()
            # 首屏阶段的补资源不能用默认 12 路分块并发：12 个线程同时抢网络和
            # 磁盘队列，界面一边画首屏一边等 IO，体感就是"刚装好一打开特别顿"。
            # 这里压到 4 路，下载总时长差别很小，但界面稳得多。
            try:
                node = dict(cfg.get("remote_assets") or {})
                node["workers"] = max(1, min(int(node.get("workers") or 4), 4))
                cfg = dict(cfg, remote_assets=node)
            except Exception:
                pass
            res = remote_assets.ensure(cfg, only=list(_RESOURCE_IDS),
                                       progress=lambda ev: self.q.put(("ev", ev)))
            self.q.put(("done", res))
        except Exception:
            self.q.put(("done", {"failed": [traceback.format_exc()[-600:]]}))

    def _close(self) -> None:
        self.closed = True
        try:
            self.win.destroy()
        except Exception:
            pass

    def _poll(self) -> None:
        if self.closed:
            return
        finished = False
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "ev":
                    self.total = payload.get("total") or self.total
                    self.done = payload.get("done") or self.done
                    msg = str(payload.get("msg") or "")
                    if msg:
                        self.tip.config(text=msg)
                    self._repaint()
                else:
                    failed = (payload or {}).get("failed") or []
                    finished = True
                    if failed:
                        self.tip.config(text="部分资源没下成功，可在设置里点「补取运行资源」重试")
                        self.info.config(text="未完成")
                        try:
                            self.app.log("运行资源未补齐：" + failed[0].splitlines()[-1], "warn")
                        except Exception:
                            pass
                        self.win.after(6000, self._close)
                    else:
                        self.bar["value"] = 100
                        self.info.config(text="全部就绪")
                        self.tip.config(text="资源已备好，界面能力全部可用")
                        self.win.after(1800, self._close)
                    break
        except queue.Empty:
            pass
        if finished:
            return
        self._repaint()
        try:
            self.win.after(200, self._poll)
        except Exception:
            pass

    def _repaint(self) -> None:
        total, done = self.total, self.done
        if not total:
            return
        pct = max(0.0, min(100.0, done * 100.0 / total))
        try:
            self.bar["value"] = pct
            now = time.time()
            d0, t0, r0 = self._last
            rate = 0.0
            if now - t0 >= 0.5:
                inst = (done - d0) / max(0.5, now - t0)
                rate = inst if r0 <= 0 else r0 * 0.6 + inst * 0.4
                self._last = (done, now, rate)
            else:
                rate = r0
                self._last = (done, t0, r0)
            speed = ""
            if rate > 0:
                speed = (f"{rate / 1024:.0f} KB/s" if rate < 1048576
                         else f"{rate / 1048576:.1f} MB/s")
            left = total - done
            eta = ""
            if rate > 8192 and left > 0:
                sec = left / rate
                eta = (f"剩余约 {int(sec)} 秒" if sec < 60
                       else f"剩余约 {int(sec // 60)} 分钟")
            self.info.config(
                text=f"{pct:.0f}%   {remote_assets.human_size(done)} / "
                     f"{remote_assets.human_size(total)}   {speed}   {eta}")
        except Exception:
            pass
