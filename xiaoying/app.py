# -*- coding: utf-8 -*-
"""小莹选品助手 · 主窗口宿主。

本窗口只作为网页选品壳（selection_ui.Workbench）的父窗口与 mainloop 宿主：
承载配置、日志、体检/自检、店铺数据桥、关闭清理与壳动作回调。
旧 RPA Studio 三栏编排台（指令库 / 画布 / AI 助手 / 调度调试）已整体剥离。
"""
from __future__ import annotations

import contextlib
import os
import queue
import re
import sys
import threading
import time
import traceback
from tkinter import messagebox, ttk
import tkinter as tk
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import swallow
from . import theme, glass, activity, __version__
from .config import ROOT, load_config
from .instance_lock import InstanceLock

try:
    import doctor as _doctor  # 独立体检/崩溃兜底；只依赖标准库
except Exception:
    _doctor = None


def _write_crash(where: str, text: str) -> str:
    """未捕获异常落盘，用户不用看到一闪而过的控制台黑框。"""
    try:
        import datetime
        logdir = ROOT / "runtime" / "logs"
        logdir.mkdir(parents=True, exist_ok=True)
        path = logdir / "crash.log"
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"\n[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {where}\n{text}\n")
        try:
            if _doctor is not None:
                _doctor.report_crash(where, text)
        except Exception:
            pass
        return str(path)
    except Exception:
        return ""


APP_TITLE = f"小莹 · 智能工作台 v{__version__}"

# 档位的“人话”名称与适用硬件：下拉框只显示这些，不再暴露 A/B/B8 代号
PROFILE_TITLES = {
    "A": "轻量模式 · 无独显也能跑",
    "B": "标准独显 · 12GB 显存",
    "B8": "入门独显 · 8GB 显存 · 无独显兜底",
    "B16": "中高端双模型 · 16GB 显存",
    "B24": "旗舰双模型 · 24GB 显存以上",
    "cloud": "云端 API · 不占本机显存",
}
PROFILE_HARDWARE = {
    "A": "适合没有 NVIDIA 独显的电脑；靠 CPU 跑两个 GGUF 小模型，速度较慢但稳定。",
    "B": "适合 11GB 以上显存的 NVIDIA 显卡（3060 12G / 4070 / 5060 12G），单 7B 常驻。",
    "B8": "适合 8GB 显存的入门独显（RTX 5060 8G / 4060），也作为无独显电脑的 CPU 兜底档。",
    "B16": "适合 15GB 以上显存显卡（RTX 5060 Ti 16G / 4070 Ti Super）；3B 定位 + 7B 读屏。",
    "B24": "适合 22GB 及以上显存显卡（4090 / 3090 / 5090）；7B 单模型高分辨率读屏。",
    "cloud": "任何电脑都能用，但需要联网并填写云端 API Key；不消耗本机显存。",
}


class App(tk.Tk):
    # ------------------------------------------------------------ 初始化
    def __init__(self):
        super().__init__()
        # 第一件事：把 Windows 定时器精度提到 1ms。默认定时器精度 15.6ms，
        # 会让所有 after(11) 的动画被量化到 64 帧。必须在任何动画起跑之前调用。
        try:
            from . import pace
            pace.ensure_timer_resolution()
        except Exception:
            pass
        # 主窗口先隐藏，工作台（网页选品壳）准备好再上屏，避免启动白屏
        self.withdraw()
        self.update_idletasks()
        self._show_splash()
        # 启动前清理上一轮崩溃残留的小莹 python 进程，避免孤儿进程占锁、占库文件
        try:
            from .proc_util import cleanup_stale_self
            cleanup_stale_self(str(ROOT), self_pid=os.getpid())
        except Exception:
            pass
        self._instance_lock = InstanceLock()
        if not self._instance_lock.acquire() and os.environ.get("XIAOYING_ALLOW_MULTI") != "1":
            messagebox.showwarning("小莹已在运行", "检测到已经打开一个小莹实例。\n\n"
                                  "为避免两个窗口同时操作，本窗口将退出。")
            self._hide_splash(force=True)
            self.destroy()
            raise SystemExit(0)
        self.cfg = load_config()

        self._auto_sel = None
        self._last_crash_notice = 0.0
        self._log_buf: list = []
        self._log_flush_job = None
        self._log_see_job = None
        self._startup_checks_started = False
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.abort = threading.Event()
        self.running = False

        self.th = theme.apply(self)
        self.title(APP_TITLE)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(1460, max(1100, sw - 30)), min(920, max(660, sh - 80))
        self.geometry(f"{w}x{h}")
        self.minsize(min(1180, w), min(700, h))
        icon = ROOT / "assets" / "icon.png"
        if icon.exists():
            try:
                from PIL import Image, ImageTk
                self._icon = ImageTk.PhotoImage(Image.open(icon).resize((64, 64)))
                self.iconphoto(True, self._icon)
            except Exception:
                pass
        self._style_ttk()
        self._install_pace()

        self.gateway = None
        self.gateway_url = ""

        # 模型管理器（基座）：保留对象供关闭兜底 stop；不在启动时自动拉起/拉模型
        try:
            from .ollama_manager import OllamaManager
            self.ollama = OllamaManager(self.cfg, self.log)
        except Exception:
            self.ollama = None

        # 后台线程：缓存清理、启动自检、模型目录、日志修剪、选品库裁剪、店铺数据桥
        if not self._idle_work_off():
            threading.Thread(target=self._auto_clean_cache, name="cache-auto-clean",
                             daemon=True).start()
        self._banner()
        threading.Thread(target=self._startup_selfcheck, name="selfcheck-boot",
                         daemon=True).start()
        threading.Thread(target=self._refresh_model_catalog, name="model-catalog",
                         daemon=True).start()
        threading.Thread(target=self._trim_logs_boot, name="log-trim",
                         daemon=True).start()
        threading.Thread(target=self._prune_store_boot, name="store-prune",
                         daemon=True).start()
        threading.Thread(target=self._start_shop_ingest, name="shop-ingest",
                         daemon=True).start()

        try:
            from . import hang_watchdog
            hang_watchdog.start()
        except Exception:
            pass
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        # 全场统一的"用户在场"时钟：有输入就打时间戳，动画按它决定快跑还是慢跑
        try:
            activity.watch(self)
        except Exception:
            pass

    def _show_splash(self):
        """开屏动画已移除：启动不再播放引导动画，主窗直接进入工作台。"""
        self._splash = None
        self._tk_splash = None

    def _hide_splash(self, force: bool = False):
        """退出程序时用 force 立即收尾；正常就绪后直接显示工作台。"""
        self._splash = None
        self._tk_splash = None
        if force:
            return
        self._reveal_workbench()

    def _reveal_workbench(self, force_show: bool = False):
        wb = getattr(self, "_workbench", None)
        def _dbg(msg):
            try:
                p = Path(ROOT) / "runtime" / "logs" / "reveal.log"
                p.parent.mkdir(parents=True, exist_ok=True)
                with open(p, "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
            except Exception:
                pass
        _dbg(f"enter wb={wb!r}")
        if wb is None:
            return
        try:
            _dbg(f"exists={wb.winfo_exists()} state={wb.wm_state()}")
            if not wb.winfo_exists():
                return
            try:
                wb.attributes("-alpha", 0.0)
            except Exception:
                pass
            wb.deiconify()
            _dbg(f"deiconify state={wb.wm_state()}")
            wb.update_idletasks()
            _dbg("idletasks ok")
            def _fade_in():
                if getattr(wb, "_reveal_done", False):
                    return
                wb._reveal_done = True
                try:
                    if wb.winfo_exists():
                        wb.attributes("-alpha", 1.0)
                except Exception:
                    pass
            def _apply():
                try:
                    if wb.winfo_exists():
                        wb.attributes("-alpha", 1.0)
                except Exception:
                    pass
            try:
                wb.after(140, _apply)
            except Exception:
                _apply()
            wb._reveal_done = False
            wb._reveal_apply = _fade_in
            t_reveal = time.time()

            def _wait_paint():
                if getattr(wb, "_reveal_done", False):
                    return
                try:
                    if not wb.winfo_exists():
                        return
                except Exception:
                    return
                waited = time.time() - t_reveal
                has_web = getattr(wb, "_web_shell_state", None) is not None
                if waited >= 3.6:
                    _fade_in()
                    return
                if not has_web and waited >= 1.2:
                    _fade_in()
                    return
                try:
                    wb.after(60, _wait_paint)
                except Exception:
                    _fade_in()
            try:
                wb.after(60, _wait_paint)
            except Exception:
                _fade_in()
            wb.lift()
            _dbg("lifted state=" + str(wb.wm_state()))
            try:
                wb.attributes("-topmost", True)
                wb.after(1200, lambda: wb.attributes("-topmost", False))
            except Exception:
                pass
            wb.focus_force()
            _dbg("focus ok")
            self._apply_cursor_policy()
        except Exception as exc:
            _dbg(f"ERROR {exc!r}")
            pass

    def _on_close(self):
        # 点叉即退：主线程先 withdraw 隐藏，只做不阻塞的标志置位；
        # 阻塞的服务停止 / 线程 join / WebView2 释放 / 子进程清理全部丢后台 daemon 线程。
        try:
            self.withdraw()
        except Exception:
            pass
        try:
            self._hide_splash(force=True)
        except Exception:
            pass
        try:
            self.abort.set()
        except Exception:
            pass
        try:
            for _jattr in ("_log_flush_job", "_log_see_job"):
                _job = getattr(self, _jattr, None)
                if _job:
                    self.after_cancel(_job)
                    setattr(self, _jattr, None)
        except Exception:
            pass
        try:
            self._instance_lock.release()
        except Exception:
            pass

        def _close_bg():
            try:
                wb = getattr(self, "_workbench", None)
                if wb is not None:
                    try:
                        wb.stop_event.set()
                        if getattr(wb, "worker", None) and wb.worker.is_alive():
                            wb.worker.join(timeout=3)
                    except Exception:
                        pass
                # 兜底清理残留子进程（浏览器 host、选品线程派生进程等），排除当前主进程
                try:
                    from . import proc_util
                    proc_util.kill_root_tree(str(ROOT), None, self_pid=os.getpid())
                except Exception:
                    pass
                try:
                    if getattr(self, "gateway", None):
                        self.gateway.stop()
                except Exception:
                    pass
                try:
                    from .browser import browser
                    browser().close()
                except Exception:
                    pass
                try:
                    if getattr(self, "ollama", None):
                        self.ollama.stop()
                except Exception:
                    pass
                # 优雅释放 WebView2 宿主与帧钟
                try:
                    if wb is not None:
                        from . import web_shell
                        web_shell.shutdown(wb)
                except Exception:
                    pass
                try:
                    from .frame_clock import shutdown_all
                    shutdown_all()
                except Exception:
                    pass
            except Exception:
                pass

        try:
            _t = threading.Thread(target=_close_bg, name="close-bg", daemon=True)
            _t.start()
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass

    # ------------------------------------------------------------ 后台与体检
    def _idle_work_off(self) -> bool:
        """「不点开始就不干活」：设置里 no_idle_work 默认开。"""
        try:
            return bool((self.cfg.get("ui") or {}).get("no_idle_work", True))
        except Exception:
            return True

    def _auto_clean_cache(self):
        try:
            from . import cache_cleaner
            out = cache_cleaner.auto_clean(self.cfg)
            db_rows = 0
            db_out = out.get("db") or {}
            part = db_out.get("selection") or {}
            if isinstance(part, dict):
                db_rows += sum(int(v) for v in part.values() if isinstance(v, (int, float)))
            if out.get("deleted") or db_rows:
                self.log(f"自动清理：{out.get('deleted')} 个文件 / {out.get('mb')} MB"
                         + (f"，商品库记录 {db_rows} 条" if db_rows else ""), "ok")
        except Exception as e:
            self.log(f"自动清理缓存失败：{e}", "warn")

    def _profile_model_tags(self) -> List[str]:
        """当前档位在本地 Ollama 上需要的全部模型（定位/读屏/对话）。"""
        try:
            from . import model_profiles
            prof = model_profiles.get(self.cfg)
        except Exception:
            return []
        base = str((prof.get("endpoints") or {}).get("chat", {}).get("base_url")
                   or prof.get("base_url") or "")
        if "127.0.0.1" not in base and "localhost" not in base:
            return []
        tags: List[str] = []
        for task in ("ground", "vision", "chat"):
            ep = (prof.get("endpoints") or {}).get(task) or {}
            tag = str(ep.get("model") or "").strip()
            if tag and ":" in tag and tag not in tags:
                tags.append(tag)
        return tags

    def _missing_profile_models(self, available: List[str]) -> List[str]:
        have = {str(x).strip() for x in (available or []) if x}
        return [m for m in self._profile_model_tags() if m not in have]

    def _start_shop_ingest(self):
        """起店铺数据桥接收端；端口被占或失败都不该影响软件启动。"""
        try:
            from . import shop_ingest
            ok = shop_ingest.start()
            tk = shop_ingest.ensure_token()
            if ok:
                self.log("店铺数据桥已就绪 · 127.0.0.1:8787 · 扩展令牌 %s…" % tk[:6], "ok")
            else:
                self.log("店铺数据桥没起来（端口占用？），扩展回传会失败", "warn")
        except Exception as e:
            self.log("店铺数据桥启动失败：%s" % e, "warn")

    def _prune_store_boot(self):
        """按保留期清理选品库过程数据（观测），只做一次，失败不影响启动。"""
        try:
            from . import selection_store as st
            keep = int((self.cfg.get("storage") or {}).get("keep_days", 180) or 180)
            out = st.auto_prune(keep_days=keep)
            if out.get("observations"):
                self.log("选品库清理：观测 %s 行（保留 %s 天）"
                         % (out.get("observations", 0), keep), "ok")
        except Exception as e:
            self.log("选品库清理跳过：%s" % e, "warn")

    def _startup_selfcheck(self):
        """启动 3 秒后跑一遍：只做能即时修的项，不在启动时抢着下载大模型。"""
        try:
            time.sleep(3.0)
            from .selfcheck import run_selfcheck
            rep = run_selfcheck(auto_fix=not self._idle_work_off(),
                                log=self.log,
                                on_profile_change=None,
                                pull_model=False)
            if rep.get("errors"):
                self.log(f"启动自检发现 {rep['errors']} 项待修：详见 runtime/selfcheck/latest.txt", "warn")
                for it in rep.get("items") or []:
                    if it.get("ok") is False and it.get("fix"):
                        self.log(f"  · {it.get('title')}：{it.get('detail')} → {it['fix']}", "warn")
            self._startup_health()
        except Exception as e:
            self.log(f"启动自检失败（不影响使用）：{e}", "warn")

    def _startup_health(self) -> None:
        """运维体检（目录/依赖/数据库/临时文件/锁/指纹/磁盘/备份/残留进程）。"""
        try:
            from . import health_check
            res = health_check.run(auto_fix=not self._idle_work_off())
        except Exception as e:  # noqa: BLE001
            self.log(f"体检跳过（不影响使用）：{e}", "warn")
            return
        if res.get("fixed"):
            self.log("体检自动修复 %d 项：%s" % (res["fixed"], res.get("summary", "")), "ok")
        if not res.get("ok"):
            names = "、".join(i["name"] for i in res["items"] if not i["ok"])
            self.log(f"体检有 {res['bad']} 项要人工看一眼：{names}（详见 runtime/reports/体检_最新.md）", "warn")

    def _trim_logs_boot(self) -> None:
        """启动后清一次超限的追加型日志，别让 stack_hang.log 这类无限长大。"""
        try:
            from . import app_log
            app_log.trim_runtime_logs()
        except Exception as exc:
            try:
                self.log("日志修剪失败：%s" % str(exc)[:120], "warn")
            except Exception:
                pass

    def act_diag_pack(self) -> None:
        """一键导出诊断包：版本/环境/显卡/体检/日志尾部汇总成一个 txt，凭据打码。"""
        def work():
            try:
                from . import diag_pack
                out = diag_pack.build(open_after=True)
                msg = ("诊断包已生成：" + str(out)) if out else "诊断包生成失败，请看日志"
                lv = "ok" if out else "warn"
            except Exception as exc:
                msg = "诊断包生成失败：%s" % str(exc)[:160]
                lv = "warn"
            try:
                self.log(msg, lv)
            except Exception:
                pass
        threading.Thread(target=work, name="diag-pack", daemon=True).start()

    def act_selfcheck(self):
        from .selfcheck import open_selfcheck_window
        open_selfcheck_window(self)

    def act_doctor(self):
        """独立进程打开体检医生：即使当前界面卡住，也能检查并修。"""
        import subprocess
        py = ROOT / "py" / "pythonw.exe"
        if not py.exists():
            py = ROOT / "py" / "python.exe"
        try:
            subprocess.Popen([str(py), str(ROOT / "doctor.py")], cwd=str(ROOT),
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            messagebox.showerror("体检医生", _doctor.friendly_error(e) if _doctor else f"打开失败：{e}")

    def _banner(self):
        self.log("小莹智能工作台已启动", "ok")
        sec = self.cfg.get("_secrets") or {}
        if sec.get("migrated"):
            self.log(f"安全：已将 {sec.get('migrated')} 个明文 Key/Token 迁移为 DPAPI 密文", "ok")
        elif sec.get("state") == "sealed":
            self.log("安全：config.json 中的 Key/Token 已启用 DPAPI 加密", "ok")
        elif sec.get("state") == "error":
            self.log("安全：密钥库初始化失败，请检查 config.json：" + str(sec.get("error")), "warn")
        # 运行资源改到界面起来之后后台补齐
        from . import app_log
        try:
            from . import asset_boot
            asset_boot.start(self, delay_ms=1200)
        except Exception as exc:
            app_log.warn("资源后台补齐启动", exc)
        # 卡顿采样器：平时零开销地盯事件循环，Ctrl+Alt+F 就地把 3 秒手感记成 JSON
        try:
            from . import jank_probe
            self.jank = jank_probe.JankProbe(self, app_log.log_dir(), context=self._jank_context)
        except Exception as exc:
            self.jank = None
            app_log.warn("卡顿采样器启动", exc)

    def _install_pace(self):
        """全局记一次"人还在操作"，动画据此决定跑满帧还是降到 60 帧。"""
        try:
            from . import pace
            pace.touch()
            events = ("<Motion>", "<ButtonPress>", "<KeyPress>", "<MouseWheel>",
                      "<Button-4>", "<Button-5>", "<<Paste>>")
            for ev in events:
                try:
                    self.bind_all(ev, lambda _e: pace.touch(), add="+")
                except Exception:
                    continue
        except Exception:
            pass

    def _style_ttk(self):
        fam = self.th["family"]
        C = theme.C
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure(".", background=C["bg"], foreground=C["text"], font=(fam, 9))
        st.configure("TNotebook", background=C["bg"], borderwidth=0, tabmargins=[4, 4, 4, 0])
        st.configure("TNotebook.Tab", background=C["panel"], foreground=C["sub"], padding=[12, 5],
                     font=(fam, 9))
        st.map("TNotebook.Tab", background=[("selected", C["panel2"])],
               foreground=[("selected", C["text"])])
        st.configure("Treeview", background=C["panel2"], fieldbackground=C["panel2"],
                     foreground=C["text"], rowheight=22, borderwidth=0, font=(fam, 9))
        st.configure("Treeview.Heading", background=C["panel"], foreground=C["sub"], borderwidth=0,
                     font=(fam, 8))
        st.map("Treeview", background=[("selected", C["accent"])])
        st.configure("Vertical.TScrollbar", background=C["panel2"], troughcolor=C["bg"],
                     bordercolor=C["bg"], arrowcolor=C["sub"], width=10)
        st.map("Vertical.TScrollbar", background=[("active", C["accent2"]),
                                                   ("!disabled", C["panel2"])],
               arrowcolor=[("active", C["text"])])

    def _btn(self, parent, text, cmd, kind="normal", width=None, small=False):
        """玻璃按钮：真实渲染的材质图，按下会下沉 1px。"""
        C = theme.C
        k2 = {"normal": "glass", "ghost": "glass", "back": "glass",
              "dark": "dark", "primary": "primary", "ai": "primary",
              "danger": "danger"}.get(kind, "glass")
        b = glass.GlassButton(
            parent, text=text, command=cmd, kind=k2,
            font=(self.th["family"], 10 if small else 11, "bold" if k2 in ("primary", "dark") else "normal"),
            padx=11 if small else 15, pady=5 if small else 7,
            fg=("#C23A3A" if kind == "danger" else (C["accent"] if kind == "back" else None)),
        )
        return b

    # ------------------------------------------------------------ 壳动作
    def _apply_cursor_policy(self) -> None:
        """按配置隐藏/恢复系统真实指针（只在小莹窗口内生效）。"""
        try:
            ui = self.cfg.get("ui") or {}
            hide = bool(ui.get("hide_system_cursor", False))
            cur = "none" if hide else "arrow"
            self.configure(cursor=cur)
            self.option_add("*Cursor", cur)
        except Exception:
            pass

    def act_browser(self):
        """切到侧边栏内嵌浏览器视图（第二实例 WebView2），不再弹独立窗口。"""
        from . import web_shell
        ui = getattr(self, "_workbench", None) or web_shell.current_ui()
        if ui is None:
            self.log("网页壳未就绪，内嵌浏览器不可用", "warn")
            return
        web_shell.open_browser(ui)

    def _handle_browser_event(self, r):
        if r.get("ok"):
            self.log("内置浏览器已打开；登录一次后 Cookie 会自动保存", "ok")
        else:
            self.log("内置浏览器启动失败：" + str(r.get("error") or r), "error")
            messagebox.showerror("内置浏览器", "启动失败：\n" + str(r.get("error") or r))

    def act_workbench(self):
        """打开统一工作台（半自动选品）。"""
        try:
            existing = getattr(self, "_workbench", None)
            if existing is not None and existing.winfo_exists():
                existing.deiconify()
                existing.lift()
                existing.focus_force()
                return
            from .selection_ui import open_workbench
            try:
                self._main_geometry = self.geometry()
            except Exception:
                pass
            self.withdraw()
            self._workbench = open_workbench(self)
        except Exception as exc:
            messagebox.showerror("工作台", "打开工作台失败：\n" + str(exc))

    @staticmethod
    def _geom_sane(geom: str) -> bool:
        """几何是否值得还原：够大、且左上角落在虚拟屏幕内。"""
        m = re.match(r"^(\d+)x(\d+)\+([\-+]?\d+)\+([\-+]?\d+)$", str(geom or ""))
        if not m:
            return False
        w, h, x, y = (int(v) for v in m.groups())
        if w < 700 or h < 480:
            return False
        try:
            import ctypes
            u = ctypes.windll.user32
            SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
            SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79
            vw = u.GetSystemMetrics(SM_CXVIRTUALSCREEN)
            vh = u.GetSystemMetrics(SM_CYVIRTUALSCREEN)
            vx = u.GetSystemMetrics(SM_XVIRTUALSCREEN)
            vy = u.GetSystemMetrics(SM_YVIRTUALSCREEN)
        except Exception:
            return True
        if x < vx - 80 or y < vy - 80:
            return False
        if x > vx + vw - 120 or y > vy + vh - 120:
            return False
        return True

    def act_diagnostics(self):
        """一键自检：把 FastMoss / 磁盘 / WebView2 / 运行目录 / 最近异常集中显示。"""
        C = theme.C
        win = tk.Toplevel(self)
        win.title("运行自检")
        win.configure(bg=C["bg"])
        win.geometry("760x640")
        win.transient(self)

        head = tk.Frame(win, bg=C["panel"], height=76)
        head.pack(fill="x")
        head.pack_propagate(False)
        tk.Label(head, text="运行自检", bg=C["panel"], fg=C["text"],
                 font=(self.th["family"], 16, "bold")).pack(anchor="w", padx=20, pady=(14, 0))
        tk.Label(head, text="不修改任何配置，只检查当前电脑上的依赖、状态和最近异常。",
                 bg=C["panel"], fg=C["sub"], font=(self.th["family"], 9)).pack(anchor="w", padx=20)

        summary = tk.Label(win, text="", bg=C["bg"], fg=C["sub"],
                           font=(self.th["family"], 10))
        summary.pack(anchor="w", padx=20, pady=(12, 6))
        body = tk.Frame(win, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=20)
        rows: Dict[str, tk.Label] = {}
        details: Dict[str, str] = {}
        states: Dict[str, bool] = {}
        for key, title in (
            ("fastmoss", "FastMoss 额度"),
            ("webview2", "WebView2"),
            ("disk", "输出盘"),
            ("runtime", "运行目录"),
            ("crash", "最近异常"),
        ):
            card = tk.Frame(body, bg=C["panel"], highlightbackground=C["border"],
                            highlightthickness=1)
            card.pack(fill="x", pady=3)
            tk.Label(card, text=title, bg=C["panel"], fg=C["text"],
                     font=(self.th["family"], 10, "bold"), width=14,
                     anchor="w").pack(side="left", padx=12, pady=9)
            value = tk.Label(card, text="检测中…", bg=C["panel"], fg=C["sub"],
                             font=(self.th["family"], 10), anchor="w")
            value.pack(side="left", fill="x", expand=True, padx=4)
            rows[key] = value

        def _row(key, ok, text, detail=""):
            details[key] = f"{text}" + (f" · {detail}" if detail else "")
            states[key] = (ok is not False)
            fg = C["sub"] if ok is None else (C["ok"] if ok else C["warn"])
            try:
                rows[key].configure(text=text, fg=fg)
            except Exception:
                pass

        def refresh():
            # FastMoss
            try:
                from . import fastmoss_api
                st = fastmoss_api.status()
                if st.get("configured"):
                    _row("fastmoss", True, "接口密钥已配置")
                else:
                    _row("fastmoss", None, "未配置密钥（会自动走网页流水线）")
            except Exception as exc:
                _row("fastmoss", False, "检测失败", str(exc)[:80])
            # WebView2
            try:
                import glob
                paths = []
                for base in (os.environ.get("LOCALAPPDATA", ""),
                             r"C:\Program Files (x86)\Microsoft\EdgeWebView",
                             r"C:\Program Files\Microsoft\EdgeWebView"):
                    if base:
                        paths.extend(glob.glob(os.path.join(base, "Application", "*", "msedgewebview2.exe")))
                        paths.extend(glob.glob(os.path.join(base, "EdgeWebView", "Application", "*", "msedgewebview2.exe")))
                if paths:
                    _row("webview2", True, "已安装 · " + os.path.basename(os.path.dirname(paths[0])))
                else:
                    _row("webview2", False, "未检测到（内置浏览器可能打不开）")
            except Exception as exc:
                _row("webview2", False, "检测失败", str(exc)[:80])
            # 磁盘
            try:
                import shutil
                free = shutil.disk_usage(ROOT).free / (1024 ** 3)
                label = f"可用 {free:.1f} GB"
                _row("disk", free >= 2.0, label, "低于 2GB 时输出/浏览器缓存可能失败" if free < 2.0 else "")
            except Exception as exc:
                _row("disk", False, "检测失败", str(exc)[:80])
            # 运行目录
            try:
                ok = os.access(str(ROOT), os.W_OK)
                _row("runtime", ok, ("可写 · " if ok else "不可写 · ") + str(ROOT))
            except Exception as exc:
                _row("runtime", False, "检测失败", str(exc)[:80])
            # 最近异常
            try:
                crash = ROOT / "runtime" / "logs" / "crash.log"
                if crash.exists():
                    _row("crash", False, "发现异常记录 · " + str(crash))
                else:
                    _row("crash", True, "没有崩溃记录")
            except Exception:
                _row("crash", True, "没有崩溃记录")
            bad = sum(1 for ok in states.values() if not ok)
            summary.configure(text=("全部正常" if not bad else f"{bad} 项需要处理")
                              + " · 本次检测不做修改")

        def copy_report():
            try:
                self.clipboard_clear()
                self.clipboard_append("\n".join(f"{k}: {v}" for k, v in details.items()))
                messagebox.showinfo("运行自检", "检测结果已复制到剪贴板。", parent=win)
            except Exception as exc:
                messagebox.showerror("运行自检", f"复制失败：{exc}", parent=win)

        foot = tk.Frame(win, bg=C["bg"])
        foot.pack(fill="x", padx=20, pady=14)
        tk.Button(foot, text="重新检测", command=refresh, bg=C["nav"], fg="#fff",
                  bd=0, relief="flat", padx=16, pady=7, cursor="hand2",
                  font=(self.th["family"], 10)).pack(side="left")
        tk.Button(foot, text="复制结果", command=copy_report, bg=C["panel2"], fg=C["text"],
                  bd=0, relief="flat", padx=16, pady=7, cursor="hand2",
                  font=(self.th["family"], 10)).pack(side="left", padx=8)
        tk.Button(foot, text="关闭", command=win.destroy, bg=C["panel2"], fg=C["sub"],
                  bd=0, relief="flat", padx=16, pady=7, cursor="hand2",
                  font=(self.th["family"], 10)).pack(side="right")
        refresh()
        try:
            win.lift()
            win.focus_force()
            win.attributes("-topmost", True)
            win.after(600, lambda: win.attributes("-topmost", False))
        except Exception:
            pass

    def act_settings(self):
        """设置：银白玻璃弹窗（左图标导航 + 右行式设置项，见 settings_ui）。"""
        try:
            from .settings_ui import open_settings
            return open_settings(self)
        except Exception as e:
            try:
                self.log(f"打开设置失败：{e}", "error")
            except Exception:
                pass
            messagebox.showerror("设置", f"打开失败：{e}")

    def act_doctor_report(self, days: int = 0) -> None:
        """一键体检：只读检查，报告落 runtime/reports/doctor-*.md。全放后台线程。"""
        import threading
        try:
            d = int(days or ((self.cfg.get("reports") or {}).get("days") or 1))
        except Exception:
            d = 1
        self.log(f"体检开始 · 日志近 {d} 天", "info")

        def worker():
            try:
                from . import doctor
                out = doctor.write(days=d)
                self.log(f"体检完成：{out}", "ok")
            except Exception as e:
                self.log(f"体检失败：{e}", "error")
        threading.Thread(target=worker, name="doctor-checkup", daemon=True).start()

    def act_weekly_report(self, days: int = 0) -> None:
        """生成选品周报：天数默认取配置 reports.days，报告落 runtime/reports。"""
        import threading
        try:
            d = int(days or ((self.cfg.get("reports") or {}).get("days") or 7))
        except Exception:
            d = 7
        self.log(f"周报生成中 · 近 {d} 天", "info")

        def worker():
            try:
                from . import weekly
                out = weekly.write(days=d)
                self.log(f"周报完成：{out}", "ok")
            except Exception as e:
                self.log(f"周报失败：{e}", "error")
        threading.Thread(target=worker, name="weekly-report", daemon=True).start()

    def _refresh_model_catalog(self) -> Optional[str]:
        """生成“设置同名档位”的模型库目录，返回路径。"""
        try:
            from .model_catalog import ensure_catalog
            p = ensure_catalog(self.cfg, PROFILE_TITLES, PROFILE_HARDWARE)
            return str(p)
        except Exception as e:
            try:
                self.log(f"模型库目录生成失败：{e}", "warn")
            except Exception:
                pass
            return None

    def _open_model_library(self) -> None:
        p = self._refresh_model_catalog()
        if not p:
            messagebox.showwarning("模型库", "模型库目录生成失败，请查看运行日志。")
            return
        try:
            os.startfile(p)  # type: ignore[attr-defined]
        except Exception:
            try:
                import subprocess
                subprocess.Popen(["explorer", p])
            except Exception as e:
                messagebox.showwarning("模型库", f"打不开模型库目录：{e}\n\n路径：{p}")

    # ------------------------------------------------------------ 设置弹窗
    def _open_profit_settings(self, parent=None) -> None:
        """批量选品的成本假设与净利率下限：图形化读写 config profit 段。"""
        C = theme.C
        from . import selection_data
        from .config import save_config

        fields = [
            ("min_margin", "净利率下限", "pct", "低于此估算净利率的商品在批量选品跳过；0=不过滤"),
            ("goods_cost_ratio", "商品成本占售价比", "pct", "采购+包装+头程+认证 占售价比"),
            ("platform_rate", "平台佣金率", "pct", "商品未返回佣金时的兜底费率"),
            ("payment_rate", "支付手续费率", "pct", "收款渠道手续费"),
            ("creator_rate", "达人佣金率(缺省)", "pct", "商品自带佣金优先，缺失时用此值"),
            ("return_rate", "退货率", "pct", "退款/退货订单占比"),
            ("cod_rate", "COD 拒收率", "pct", "非 COD 填 0"),
            ("last_cost_myr", "尾程配送(MYR/单)", "money", "正向一程配送"),
            ("wh_cost_myr", "仓储/操作(MYR/单)", "money", "打包、上架、操作分摊"),
            ("other_cost_myr", "其他变动成本(MYR/单)", "money", "耗材、赠品、资金占用等"),
            ("ad_cost_myr", "广告费/单(MYR)", "money", "广告花费 ÷ 下单数"),
        ]

        win = tk.Toplevel(parent or self)
        win.title("利润成本假设 · 批量选品口径")
        win.configure(bg=C["bg"])
        win.geometry("620x560")
        win.transient(parent or self)
        try:
            win.grab_set()
        except Exception:
            pass

        cur = dict(self.cfg.get("profit") or {})
        tk.Label(win, text="成本假设用于批量选品的估算净利率；榜单拿不到 1688 真实采购价，"
                           "结果是估算口径，不是真实到手利润。",
                 bg=C["bg"], fg=C["sub"], wraplength=580, justify="left",
                 font=(self.th["family"], 9)).pack(anchor="w", padx=16, pady=(14, 6))

        enabled_var = tk.BooleanVar(value=bool(cur.get("enabled", False)))
        tk.Checkbutton(win, text="启用估算净利率过滤（关闭则批量筛选仍按佣金代理口径）",
                       variable=enabled_var, bg=C["bg"], fg=C["text"], selectcolor=C["panel2"],
                       activebackground=C["bg"], activeforeground=C["text"],
                       font=(self.th["family"], 10)).pack(anchor="w", padx=16, pady=(0, 8))

        body = tk.Frame(win, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        vars_: Dict[str, tk.StringVar] = {}
        for i, (key, label, kind, note) in enumerate(fields):
            tk.Label(body, text=label, bg=C["bg"], fg=C["sub"], anchor="w",
                     font=(self.th["family"], 9)).grid(row=i, column=0, sticky="w", padx=(0, 8), pady=4)
            raw = cur.get(key)
            if kind == "pct":
                try:
                    shown = f"{float(raw) * 100:g}" if raw not in (None, "") else ""
                except Exception:
                    shown = ""
            else:
                shown = "" if raw in (None, "") else str(raw)
            v = tk.StringVar(value=shown)
            vars_[key] = v
            tk.Entry(body, textvariable=v, bg=C["panel2"], fg=C["text"], relief="flat",
                     insertbackground=C["text"], width=14, justify="right",
                     font=(self.th["family"], 9)).grid(row=i, column=1, sticky="w", padx=4, pady=4, ipady=3)
            tk.Label(body, text=note, bg=C["bg"], fg=C["sub"], anchor="w", wraplength=300,
                     font=(self.th["family"], 8)).grid(row=i, column=2, sticky="w", padx=8, pady=4)
        body.grid_columnconfigure(2, weight=1)

        def save() -> None:
            raw: Dict[str, Any] = {"enabled": bool(enabled_var.get())}
            for key, _label, kind, _note in fields:
                raw[key] = vars_[key].get().strip()
            normalized = selection_data.normalize_profit_cfg(raw, defaults=cur)
            self.cfg.setdefault("profit", {}).update(normalized)
            save_config(self.cfg)
            self.log("利润成本假设已保存；估算净利率为成本率假设口径，非真实采购价。", "ok")
            win.destroy()

        foot = tk.Frame(win, bg=C["bg"])
        foot.pack(fill="x", padx=16, pady=(0, 12))
        self._btn(foot, "取消", win.destroy, kind="ghost").pack(side="right", padx=(8, 0))
        self._btn(foot, "保存", save, kind="primary").pack(side="right", padx=8)

    def _open_browser_settings(self, parent=None) -> None:
        """内置浏览器连接：代理 / 账号 profile / UA / IPC 超时。"""
        C = theme.C
        from . import browser as _browser
        from .config import save_config

        cur = dict(self.cfg.get("browser") or {})
        win = tk.Toplevel(parent or self)
        win.title("浏览器连接 · 代理 / 账号隔离 / UA")
        win.configure(bg=C["bg"])
        win.geometry("620x360")
        win.transient(parent or self)
        try:
            win.grab_set()
        except Exception:
            pass

        tk.Label(win, text="这些选项在内置浏览器下次启动时生效；改完需重启内置浏览器才会应用到已开窗口。",
                 bg=C["bg"], fg=C["sub"], wraplength=580, justify="left",
                 font=(self.th["family"], 9)).pack(anchor="w", padx=16, pady=(14, 8))

        body = tk.Frame(win, bg=C["bg"])
        body.pack(fill="x", padx=16, pady=(0, 8))
        rows = [
            ("proxy", "代理服务器", "host:port，空=直连；例 127.0.0.1:7890（含 http:// 也可）"),
            ("profile", "账号 / 配置名", "留空=默认目录；不同账号填不同名，登录态各自隔离"),
            ("user_agent", "自定义 UA", "留空=WebView2 默认；一般无需修改"),
            ("call_timeout", "IPC 超时(秒)", "指令默认等待上限 5..120；各操作显式超时不受此限"),
        ]
        vars_: Dict[str, tk.StringVar] = {}
        for i, (key, label, note) in enumerate(rows):
            tk.Label(body, text=label, bg=C["bg"], fg=C["sub"], anchor="w", width=16,
                     font=(self.th["family"], 9)).grid(row=i, column=0, sticky="w", padx=(0, 8), pady=6)
            shown = "" if cur.get(key) in (None, "") else str(cur.get(key))
            v = tk.StringVar(value=shown)
            vars_[key] = v
            tk.Entry(body, textvariable=v, bg=C["panel2"], fg=C["text"], relief="flat",
                     insertbackground=C["text"], width=22,
                     font=(self.th["family"], 9)).grid(row=i, column=1, sticky="w", padx=4, pady=6, ipady=3)
            tk.Label(body, text=note, bg=C["bg"], fg=C["sub"], anchor="w", wraplength=280,
                     font=(self.th["family"], 8)).grid(row=i, column=2, sticky="w", padx=8, pady=6)
        body.grid_columnconfigure(2, weight=1)

        def save() -> None:
            raw = {key: vars_[key].get() for key, _label, _note in rows}
            normalized = _browser.normalize_browser_cfg(raw, defaults=cur)
            self.cfg.setdefault("browser", {}).update(normalized)
            save_config(self.cfg)
            self.log("浏览器连接配置已保存；下次启动内置浏览器时生效。", "ok")
            win.destroy()

        foot = tk.Frame(win, bg=C["bg"])
        foot.pack(fill="x", padx=16, pady=(0, 12))
        self._btn(foot, "取消", win.destroy, kind="ghost").pack(side="right", padx=(8, 0))
        self._btn(foot, "保存", save, kind="primary").pack(side="right", padx=8)

    def _open_excel_connector(self, parent=None) -> None:
        C = theme.C
        from . import connectors
        from .config import save_config
        win = tk.Toplevel(parent or self)
        win.title("Excel / WPS 连接器")
        win.configure(bg=C["bg"])
        win.geometry("760x430")
        win.transient(parent or self)
        conn = (self.cfg.get("connectors") or {}).get("excel") or {}
        path_var = tk.StringVar(value=str(conn.get("path") or ""))
        prog_var = tk.StringVar(value=str(conn.get("progid") or ""))
        tk.Label(win, text="电脑本身需要安装 Microsoft Office 或 WPS；安装包不内置 Office/WPS。",
                 bg=C["bg"], fg=C["sub"], wraplength=700, justify="left",
                 font=(self.th["family"], 9)).pack(anchor="w", padx=16, pady=(14, 8))
        detected = connectors.detect()
        tk.Label(win, text="自动检测：" + ("；".join(f"{d['name']} {d.get('path') or d.get('progid')}" for d in detected)
                                           if detected else "未检测到（可手动填写路径或 ProgID）"),
                 bg=C["bg"], fg=C["ok"] if detected else C["warn"], wraplength=700, justify="left",
                 font=(self.th["family"], 9)).pack(anchor="w", padx=16, pady=(0, 10))
        row = tk.Frame(win, bg=C["bg"])
        row.pack(fill="x", padx=16, pady=4)
        tk.Label(row, text="Excel/WPS 路径", bg=C["bg"], fg=C["sub"], width=16, anchor="w",
                 font=(self.th["family"], 9)).pack(side="left")
        tk.Entry(row, textvariable=path_var, bg=C["panel2"], fg=C["text"], relief="flat",
                 insertbackground=C["text"], font=(self.th["family"], 9)).pack(side="left", fill="x", expand=True, ipady=3)
        row2 = tk.Frame(win, bg=C["bg"])
        row2.pack(fill="x", padx=16, pady=4)
        tk.Label(row2, text="ProgID", bg=C["bg"], fg=C["sub"], width=16, anchor="w",
                 font=(self.th["family"], 9)).pack(side="left")
        tk.Entry(row2, textvariable=prog_var, bg=C["panel2"], fg=C["text"], relief="flat",
                 insertbackground=C["text"], font=(self.th["family"], 9)).pack(side="left", fill="x", expand=True, ipady=3)
        note = tk.Label(win, text="示例：C:\\Program Files\\WPS Office\\ksolaunch.exe 或 KWPS.Application；"
                                  "留空则每次自动检测。", bg=C["bg"], fg=C["sub"], wraplength=700,
                        justify="left", font=(self.th["family"], 8))
        note.pack(anchor="w", padx=16, pady=(6, 10))

        def save_conn() -> None:
            connectors.save(self.cfg, path_var.get(), prog_var.get())
            save_config(self.cfg)
            self.log("Excel/WPS 连接器已保存；未安装时会在调用节点处明确报错。", "ok")
            win.destroy()

        self._btn(win, "取消", win.destroy, kind="ghost").pack(side="right", padx=(8, 16), pady=16)
        self._btn(win, "保存", save_conn, kind="primary").pack(side="right", pady=16)

    def _open_cache_cleaner(self, parent=None) -> None:
        C = theme.C
        from . import cache_cleaner
        win = tk.Toplevel(parent or self)
        win.title("清理缓存")
        win.configure(bg=C["bg"])
        win.geometry("640x460")
        win.transient(parent or self)
        labels = {"logs": "日志文字", "failures": "失败截图", "images": "商品主图",
                  "exports": "导出快照", "tmp": "临时文件", "img_search": "搜款主图"}
        body = tk.Frame(win, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=16, pady=(14, 6))
        tk.Label(body, text="只删可再生产物；商品库、跟品清单、回填结果、模型、配置不动。",
                 bg=C["bg"], fg=C["sub"], wraplength=580, justify="left",
                 font=(self.th["family"], 9)).pack(anchor="w", pady=(0, 8))
        vars_map = {}
        stat_labels = {}
        for key, label in labels.items():
            v = tk.BooleanVar(value=True)
            vars_map[key] = v
            lb = tk.Checkbutton(body, text=f"{label}：统计中…",
                                variable=v, bg=C["bg"], fg=C["sub"], selectcolor=C["panel2"],
                                activebackground=C["bg"], activeforeground=C["text"],
                                anchor="w", font=(self.th["family"], 9))
            lb.pack(anchor="w", pady=2)
            stat_labels[key] = lb
        browser_var = tk.BooleanVar(value=False)
        bst_lb = tk.Checkbutton(body, text="浏览器 Cache / Code Cache：统计中…"
                                  "（不删登录资料，浏览器开着也能清）",
                                variable=browser_var, bg=C["bg"], fg=C["sub"],
                                selectcolor=C["panel2"],
                                activebackground=C["bg"], activeforeground=C["text"], anchor="w",
                                font=(self.th["family"], 9))
        bst_lb.pack(anchor="w", pady=(8, 2))

        def _fill_stats() -> None:
            try:
                st = cache_cleaner.stats()
                bst = cache_cleaner.browser_cache_stats()
            except Exception:
                st, bst = {}, {}
            def apply() -> None:
                if not win.winfo_exists():
                    return
                for key, lb in stat_labels.items():
                    s = st.get(key) or {}
                    lb.configure(text=f"{labels[key]}：{int(s.get('files', 0))} 个 / "
                                       f"{s.get('mb', 0)} MB / 最旧 {s.get('oldest_days', 0)} 天")
                bst_lb.configure(text=f"浏览器 Cache / Code Cache：{int(bst.get('files', 0))} 个 / "
                                      f"{bst.get('mb', 0)} MB（不删登录资料，浏览器开着也能清）")
            self.after(0, apply)

        threading.Thread(target=_fill_stats, name="cache-stats", daemon=True).start()
        days_row = tk.Frame(body, bg=C["bg"])
        days_row.pack(anchor="w", pady=(8, 0))
        tk.Label(days_row, text="保留最近天数", bg=C["bg"], fg=C["sub"],
                 font=(self.th["family"], 9)).pack(side="left")
        cur_days = (self.cfg.get("cache") or {}).get("keep_days") or cache_cleaner.DEFAULT_KEEP_DAYS
        try:
            cur_days = int(cur_days)
        except Exception:
            cur_days = cache_cleaner.DEFAULT_KEEP_DAYS
        if cur_days not in cache_cleaner.KEEP_DAYS_CHOICES:
            cur_days = cache_cleaner.DEFAULT_KEEP_DAYS
        days_var = tk.StringVar(value=str(cur_days))
        ttk.Combobox(days_row, textvariable=days_var,
                     values=[str(d) for d in cache_cleaner.KEEP_DAYS_CHOICES],
                     width=6, state="readonly", font=(self.th["family"], 9)
                     ).pack(side="left", padx=8, ipady=2)
        tk.Label(days_row, text="（超期的截图、文字日志、导出快照自动清）",
                 bg=C["bg"], fg=C["sub"], font=(self.th["family"], 8)).pack(side="left")
        result = tk.Label(win, text="", bg=C["bg"], fg=C["sub"], wraplength=580, justify="left",
                          font=(self.th["family"], 9))
        result.pack(anchor="w", padx=16, pady=(8, 0))

        def do_clean() -> None:
            try:
                days = int(days_var.get())
            except Exception:
                days = cache_cleaner.DEFAULT_KEEP_DAYS
            if days not in cache_cleaner.KEEP_DAYS_CHOICES:
                days = cache_cleaner.DEFAULT_KEEP_DAYS
            cats = [k for k, v in vars_map.items() if v.get()]
            want_browser = bool(browser_var.get())
            result.configure(text="正在清理缓存…", fg=C["sub"])

            def work() -> None:
                try:
                    out = cache_cleaner.clean(cats, days=days)
                    db_out = cache_cleaner.clean_db_history(days)
                    part = db_out.get("selection") or {}
                    db_rows = 0
                    if isinstance(part, dict):
                        db_rows = sum(int(v) for v in part.values() if isinstance(v, (int, float)))
                    browser_note = ""
                    if want_browser:
                        try:
                            from .browser import browser
                            b = browser()
                            if b.running():
                                br = b.clear_cache()
                                if br.get("ok"):
                                    out["mb"] = round(out.get("mb", 0) + br.get("freed_mb", 0), 1)
                                    browser_note = f"浏览器缓存释放 {br.get('freed_mb', 0)} MB（登录状态保留）。"
                                else:
                                    browser_note = "浏览器缓存清理失败：" + str(br.get("error") or br)
                            else:
                                br = cache_cleaner.clean_browser_cache()
                                out["deleted"] += br.get("deleted", 0)
                                out["mb"] = round(out.get("mb", 0) + br.get("mb", 0), 1)
                                browser_note = f"浏览器缓存释放 {br.get('mb', 0)} MB（登录状态保留）。"
                        except Exception as exc:
                            browser_note = f"浏览器缓存清理失败：{exc}"
                    self.cfg.setdefault("cache", {})["keep_days"] = days
                    db_note = f"；清理商品库记录 {db_rows} 条" if db_rows else ""
                    text = (f"已删除 {out.get('deleted')} 个文件，释放 {out.get('mb')} MB{db_note}。\n"
                            + browser_note).strip()
                    fg = C["ok"] if "失败" not in browser_note else C["warn"]
                    self.after(0, lambda: (
                        result.configure(text=text, fg=fg),
                        self.log(f"手动清理缓存：{out.get('deleted')} 个文件 / {out.get('mb')} MB{db_note}；{browser_note}", "ok"),
                    ))
                except Exception as exc:
                    self.after(0, lambda: result.configure(
                        text=f"清理失败：{exc}", fg=C["warn"]))

            threading.Thread(target=work, name="cache-clean", daemon=True).start()

        self._btn(win, "关闭", win.destroy, kind="ghost").pack(side="right", padx=(8, 16), pady=14)
        self._btn(win, "开始清理", do_clean, kind="primary").pack(side="right", pady=14)

    # ------------------------------------------------------------ 日志与观测
    def log(self, msg, level="info"):
        if threading.current_thread() is not threading.main_thread():
            self.q.put(("log", msg, level))
            return
        self._enqueue_log(msg, level)

    def _enqueue_log(self, msg, level):
        self._log_buf.append((msg, level))
        if len(self._log_buf) > 200:
            self._flush_log()
            return
        if not self._log_flush_job:
            self._log_flush_job = self.after(30, self._flush_log)

    def _flush_log(self):
        self._log_flush_job = None
        if not getattr(self, "log_text", None):
            self._log_buf.clear()
            return
        batch = self._log_buf[:]
        self._log_buf.clear()
        if not batch:
            return
        try:
            self.log_text.configure(state="normal")
            stamp = time.strftime('%H:%M:%S')
            for msg, level in batch:
                self.log_text.insert("end", f"[{stamp}] {msg}\n", level)
            if not self._log_see_job:
                self._log_see_job = self.after(40, self._scroll_log)
            self.log_text.configure(state="disabled")
        except Exception:
            pass

    def _scroll_log(self):
        self._log_see_job = None
        try:
            at_bottom = self.log_text.yview()[1] >= 0.999
            if at_bottom:
                self.log_text.see("end")
                lines = int(self.log_text.index("end-1c").split(".")[0])
                if lines > 1400:
                    self.log_text.delete("1.0", "201.0")
        except Exception:
            pass

    def _jank_context(self):
        """卡顿报告里写清"当时在哪"：页面名 + 日志行数 + 窗口尺寸。"""
        bits = []
        for name in ("_page", "current_page", "_tab", "active_tab"):
            val = getattr(self, name, None)
            if isinstance(val, str) and val:
                bits.append("%s=%s" % (name.strip("_"), val))
        with contextlib.suppress(tk.TclError):
            bits.append("窗口 %dx%d" % (self.winfo_width(), self.winfo_height()))
        with contextlib.suppress(tk.TclError):
            if getattr(self, "log_text", None) is not None:
                bits.append("日志 %s 行" % self.log_text.index("end-1c").split(".")[0])
        return " · ".join(bits)

    def report_callback_exception(self, exc, val, tb):
        """Tk 回调异常不只打控制台，同时写入 crash.log。"""
        text = "".join(traceback.format_exception(exc, val, tb))
        quiet = isinstance(val, tk.TclError) and any(
            k in str(val) for k in ("invalid command name", "application has been destroyed",
                                    "can't invoke", "bad window path"))
        path = _write_crash("Tk 回调异常", text) if not quiet else ""
        if quiet:
            return
        try:
            self.log("界面回调异常：" + str(val) + ("（已写入 " + path + "）" if path else ""), "error")
        except Exception:
            pass

    def runtime_status(self) -> dict:
        """只读运行态快照：事件队列积压、运行/中止标志、线程水位。"""
        try:
            queued = self.q.qsize()
        except Exception:
            queued = -1
        ths = threading.enumerate()
        return {
            "queued": queued,
            "running": bool(self.running),
            "abort": self.abort.is_set(),
            "threads": len(ths),
            "daemon_threads": sum(1 for t in ths if t.daemon),
        }


def main():
    import datetime

    # Windows 高 DPI：声明系统 DPI 感知，避免整窗被系统拉伸发虚
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

    def _global_hook(exc_type, exc_value, exc_tb):
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        _write_crash("未捕获异常", text)
        try:
            if _doctor is not None:
                _doctor.report_crash("未捕获异常", text)
        except Exception:
            pass
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    sys.excepthook = _global_hook

    def boot(msg: str) -> None:
        try:
            logdir = ROOT / "runtime" / "logs"
            logdir.mkdir(parents=True, exist_ok=True)
            with open(logdir / "ui_boot.log", "a", encoding="utf-8") as f:
                f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
        except Exception:
            pass

    boot("main start")
    # 主线程预热 pythonnet clr 与 WebView2 程序集
    try:
        from .web_host import warmup_runtime
        warmup_runtime()
    except Exception as exc:
        swallow.note("app.main_warmup", exc)
    app = App()
    boot("App built")
    app.withdraw()
    boot("App withdrawn")
    try:
        from .selection_ui import open_workbench
        app._workbench = open_workbench(app)
        app._workbench.withdraw()
        boot("workbench built state=" + str(app._workbench.wm_state()))
        app._hide_splash()
    except Exception as exc:
        boot("workbench failed: " + repr(exc))
        app._hide_splash()
        try:
            app.destroy()
        except Exception:
            pass

    def _audit_buttons() -> None:
        """启动后体检一遍按钮：没人接线的接上兜底。"""
        try:
            from . import button_audit
            dead = button_audit.wire(app, on_hit=lambda _t: app.bell())
            boot(button_audit.summary(dead))
        except Exception as exc:
            boot("button audit failed: " + repr(exc))

    try:
        app.after(2200, _audit_buttons)
    except Exception as exc:
        boot("button audit schedule failed: " + repr(exc))

    def _auto_weekly() -> None:
        """报告周期到了就补一份周报；本周期内还没生成过才补。"""
        try:
            from . import weekly
            days = int((app.cfg.get("reports") or {}).get("days") or 7)
            if not weekly.stale(days):
                return
            out = weekly.write(days=days)
            app.log(f"周报已自动补生成 · 近 {days} 天：{out}" if out
                    else "周报自动生成失败：写盘没成功", "info" if out else "warn")
        except Exception as exc:
            boot("auto weekly failed: " + repr(exc))

    try:
        import threading
        threading.Thread(target=_auto_weekly, daemon=True, name="auto-weekly").start()
    except Exception as exc:
        boot("auto weekly schedule failed: " + repr(exc))
    boot("mainloop enter")
    app.mainloop()


if __name__ == "__main__":
    main()
