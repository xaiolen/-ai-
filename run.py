# -*- coding: utf-8 -*-
"""启动入口：python run.py

启动失败不再“闪一下就没”：会写崩溃包，并拉起独立体检医生（doctor.py），
先自动修（缺文件补丁 / Ollama / 模型 / 端点），修不好再用中文说明真实原因。
"""
from __future__ import annotations

import os
import sys
import threading
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def pin_data_dirs():
    """启动第一件事：把临时目录钉到软件所在盘。

    这里不 import xiaoying.config——万一包坏了，run.py 还得负责把医生拉起来，
    所以自己算一遍，逻辑与 config.pin_temp_dir 保持一致。
    """
    try:
        tmp = os.environ.get("XIAOYING_TMP", "").strip() or str(ROOT / "runtime" / "tmp")
        os.makedirs(tmp, exist_ok=True)
        for key in ("TEMP", "TMP", "TMPDIR"):
            os.environ[key] = tmp
        import tempfile
        tempfile.tempdir = tmp
        return tmp
    except Exception:
        return ""


pin_data_dirs()

# C 层段错误 / 原生卡死时把栈落盘（pythonw 无 stderr，直接写日志文件）。
try:
    import faulthandler
    _fh_dir = ROOT / "runtime" / "logs"
    _fh_dir.mkdir(parents=True, exist_ok=True)
    faulthandler.enable(file=open(_fh_dir / "faulthandler.log", "a", encoding="utf-8"))
except Exception:
    pass


def enable_dpi_awareness():
    """让 Tk 按真实 DPI 渲染，避免 Windows 位数放大造成的发虚/像素感。

    优先 per-monitor v2（Win10 1703+），多屏混合缩放时拖动窗口不会糊；
    老系统退回 System DPI aware。两者都失败就保持 Tk 默认，不影响启动。
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
    except Exception:
        return
    # -4 = DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    try:
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def check_deps():
    """缺依赖时抛异常，让上层进入体检修复，而不是 pythonw 下静默退出。"""
    missing = []
    for mod, pkg in (("PIL", "pillow"), ("numpy", "numpy"),
                     ("playwright", "playwright"), ("win32com", "pywin32"),
                     ("clr", "pythonnet")):
        try:
            __import__(mod)
        except Exception:
            missing.append(pkg)
    if missing:
        raise RuntimeError("缺少运行库：" + " ".join(missing) +
                           "。执行 py\\python.exe -m pip install " +
                           " ".join(missing) + " 安装即可")


def _doctor():
    """doctor.py 只依赖标准库；源码坏一半也能 import。"""
    try:
        import doctor  # type: ignore
        return doctor
    except Exception:
        try:
            sys.path.insert(0, str(ROOT))
            import doctor  # type: ignore
            return doctor
        except Exception:
            return None


def _fallback_dialog(title: str, text: str) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(title, text[-1800:])
        r.destroy()
    except Exception:
        print(text)


def crash_entry(kind: str, detail: str, auto_fix: bool = True) -> None:
    """统一崩溃入口：先写包，再开独立医生窗口自动修。"""
    doc = _doctor()
    if doc is not None:
        try:
            doc.show_crash_dialog(kind, detail, auto_fix=auto_fix)
            return
        except Exception:
            pass
    # 连 doctor 都起不来：至少别静默，给出人话和日志位置
    logdir = ROOT / "runtime" / "logs"
    try:
        logdir.mkdir(parents=True, exist_ok=True)
        (logdir / "startup_error.log").write_text(detail, encoding="utf-8")
    except Exception:
        pass
    _fallback_dialog(
        "小莹启动失败",
        "启动时遇到问题，已经记录。\n\n"
        "可以先双击安装目录里的「自检修复.bat」，它会检查缺文件、显卡驱动和模型服务。\n\n"
        f"日志：{logdir / 'startup_error.log'}\n\n" + detail[-1200:]
    )


def _thread_hook(args):
    try:
        text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        doc = _doctor()
        if doc is not None:
            doc.report_crash("后台线程异常", text)
        else:
            logdir = ROOT / "runtime" / "logs"
            logdir.mkdir(parents=True, exist_ok=True)
            with open(logdir / "thread_error.log", "a", encoding="utf-8") as f:
                f.write(text + "\n")
    except Exception:
        pass


_RESOURCE_IDS = ("py", "models", "ollama", "ollama_models", "webview2", "playwright")


def ensure_runtime_assets() -> None:
    """启动时自动体检：缺的运行资源直接从仓库补齐，不再询问。

    - 全部就绪 → 直接返回，不联网；
    - 有缺失 → 立刻开始下载，只弹一个进度窗（全自动，无需点确认）；
    - 下载失败 → 照常启动，界面里会提示缺哪些能力，之后可用「补取运行资源」重试；
    - 任何异常都吞掉，绝不让资源检查拖垮启动。
    """
    try:
        from xiaoying.config import load_config
        from xiaoying import remote_assets
        cfg = load_config()
        if not (cfg.get("remote_assets") or {}).get("enabled", True):
            return
        miss = remote_assets.missing_packages(cfg)
        if not miss:
            return
        need = remote_assets.human_size(remote_assets.total_bytes(miss))
        names = "、".join(str(p.get("id")) for p in miss)

        import tkinter as tk
        import queue as _q
        import threading as _t
        import time as _time

        win = tk.Tk()
        win.title("小莹 AI · 自动准备运行资源")
        win.geometry("580x268")
        win.configure(bg="#ffffff")
        win.attributes("-topmost", True)
        tk.Label(win, text=f"首次运行，正在自动准备 {names}", bg="#ffffff",
                 font=("Microsoft YaHei UI", 11), anchor="w").pack(fill="x", padx=16, pady=(14, 2))
        tk.Label(win, text=f"合计约 {need}，下载一次后长期保存在本机，下次启动不再重复下载。",
                 bg="#ffffff", fg="#666666", anchor="w").pack(fill="x", padx=16)
        from tkinter import ttk
        bar = ttk.Progressbar(win, orient="horizontal", mode="determinate", maximum=100)
        bar.pack(fill="x", padx=16, pady=(12, 6))
        pct_label = tk.Label(win, text="0%", bg="#ffffff", fg="#1a7f37", anchor="w",
                             font=("Microsoft YaHei UI", 13, "bold"))
        pct_label.pack(fill="x", padx=16)
        tip = tk.Label(win, text="正在准备…", bg="#ffffff", fg="#333333", anchor="w")
        tip.pack(fill="x", padx=16, pady=(2, 0))
        sub = tk.Label(win, text="", bg="#ffffff", fg="#666666", anchor="w")
        sub.pack(fill="x", padx=16)
        tk.Label(win, text="体积较大，可关闭本窗口先进入程序，下载会在后台继续（下次启动断点续传）。",
                 bg="#ffffff", fg="#999999", anchor="w",
                 font=("Microsoft YaHei UI", 9)).pack(fill="x", padx=16, pady=(8, 10))

        events = _q.Queue()

        def worker():
            try:
                res = remote_assets.ensure(cfg, only=list(_RESOURCE_IDS),
                                           progress=lambda ev: events.put(("ev", ev)))
                events.put(("done", res))
            except Exception:
                events.put(("done", {"failed": [traceback.format_exc()[-800:]]}))

        _t.Thread(target=worker, daemon=True).start()

        state = {"closed": False}

        def on_close():
            # 关掉进度窗＝先启动程序，下载在后台继续（下次启动会断点续传）
            state["closed"] = True
            try:
                win.destroy()
            except Exception:
                pass

        try:
            win.protocol("WM_DELETE_WINDOW", on_close)
        except Exception:
            pass

        # 实时速率/剩余时间：每 0.5 秒采样一次，读数做平滑，不跳来跳去
        meter = {"t": 0.0, "done": 0, "rate": 0.0, "done_now": 0, "total_now": 0}

        def _human_rate(bps):
            if bps <= 0:
                return ""
            if bps < 1024 * 1024:
                return f"{bps / 1024:.0f} KB/s"
            return f"{bps / 1048576:.1f} MB/s"

        def _eta_text(bps, left):
            if bps <= 1024 * 8 or left <= 0:
                return ""
            sec = left / bps
            if sec < 60:
                return f"剩余约 {int(sec)} 秒"
            if sec < 3600:
                return f"剩余约 {int(sec // 60)} 分钟"
            return f"剩余约 {sec / 3600:.1f} 小时"

        def tick_meter(done, total):
            now = _time.time()
            if meter["t"] and now - meter["t"] >= 0.5:
                inst = (done - meter["done"]) / (now - meter["t"])
                meter["rate"] = inst if meter["rate"] <= 0 else meter["rate"] * 0.6 + inst * 0.4
                meter["t"] = now
                meter["done"] = done
            elif not meter["t"]:
                meter["t"] = now
                meter["done"] = done
            meter["done_now"], meter["total_now"] = done, total

        def repaint(msg):
            total = meter["total_now"]
            done = meter["done_now"]
            if msg:
                meter["msg"] = msg
            msg = meter.get("msg") or "正在准备…"
            if not total:
                pct_label.config(text="0%")
                tip.config(text=msg)
                return
            pct = max(0.0, min(100.0, done * 100.0 / total))
            bar["value"] = pct
            pct_label.config(text=f"{pct:.0f}%")
            tip.config(text=msg)
            rate = meter["rate"]
            sub.config(text=f"{remote_assets.human_size(done)} / {remote_assets.human_size(total)}"
                            f"   ·   {_human_rate(rate)}"
                            f"   ·   {_eta_text(rate, total - done)}")
            try:
                win.title(f"小莹 AI · 已下载 {pct:.0f}%")
            except Exception:
                pass

        def pump():
            if state["closed"]:
                return
            try:
                while True:
                    kind, payload = events.get_nowait()
                    if kind == "ev":
                        total = payload.get("total") or 0
                        done = payload.get("done") or 0
                        tick_meter(done, total)
                        repaint(str(payload.get("msg", "")))
                    else:
                        failed = (payload or {}).get("failed") or []
                        if failed:
                            tip.config(text="部分资源没下成功，稍后可用「补取运行资源」重试")
                            win.update_idletasks()
                            win.after(4000, on_close)
                        else:
                            bar["value"] = 100
                            pct_label.config(text="100%")
                            tip.config(text="全部就绪，正在启动…")
                            win.update_idletasks()
                            win.after(1200, on_close)
                        return
            except _q.Empty:
                pass
            # 没新事件也重刷一次，速率/剩余时间会自己走动
            repaint("")
            try:
                win.after(150, pump)
            except Exception:
                pass

        try:
            win.after(150, pump)
            win.mainloop()
        finally:
            state["closed"] = True
    except Exception:
        pass


if __name__ == "__main__":
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    # 安装包可能不再内置 Playwright 浏览器（瘦身后按需下载）；有就本地优先用。
    bundled_browsers = ROOT / "runtime" / "ms-playwright"
    if bundled_browsers.exists():
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(bundled_browsers)
    try:
        enable_dpi_awareness()
        check_deps()
        try:
            threading.excepthook = _thread_hook
        except Exception:
            pass
        # 统一日志落盘 + 全局异常钩子（含子线程）。
        # 注意顺序：必须在上面挂完 _thread_hook 之后再 setup——logsetup 会接管
        # sys/threading.excepthook，并把「原来的钩子」串在自己后面调用，
        # 顺序反了 _thread_hook 就会被覆盖掉。
        try:
            from xiaoying.logsetup import setup as _setup_log, log_path as _log_path
            _setup_log()
            print(f"[日志] {_log_path()}")
        except Exception:
            pass

        # 运行资源（models / ollama / webview2 / playwright）不再在这里同步等待：
        # 以前缺资源就弹模态进度窗，窗口不关主界面永远出不来（首装要盯着 5GB 下载）。
        # 现在界面先起来，由 xiaoying.asset_boot 在后台线程补齐，进度显示在非模态小窗里。
        # 只有「连 Python 运行时都没有」这种情况才需要同步准备，而那一步在 启动.bat 里。
        if not ((ROOT / "py" / "python.exe").exists() or sys.executable):
            ensure_runtime_assets()
        # 补齐 Playwright 后再设置浏览器路径，避免首启时目录还不存在。
        if bundled_browsers.exists():
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(bundled_browsers)

        from xiaoying.app import main
        main()
    except SystemExit:
        raise
    except Exception:
        crash_entry("启动失败", traceback.format_exc(), auto_fix=True)
        raise SystemExit(1)
