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


def enable_dpi_awareness():
    """让 Tk 按真实 DPI 渲染，避免 Windows 位数放大造成的发虚/像素感。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        try:
            # 1 = System DPI aware，兼容性最好；Tk 8.6 不支持 per-monitor v2
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def check_deps():
    """缺依赖时抛异常，让上层进入体检修复，而不是 pythonw 下静默退出。"""
    missing = []
    for mod, pkg in (("PIL", "pillow"), ("mss", "mss"), ("pyautogui", "pyautogui")):
        try:
            __import__(mod)
        except Exception:
            missing.append(pkg)
    if missing:
        raise RuntimeError("缺少运行库：" + " ".join(missing) +
                           "。修复补丁会自动补齐；也可以执行 py\\python.exe -m pip install " +
                           " ".join(missing))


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
    """安装包不再内置几 GB 运行资源，缺的在这里按清单从公开仓库补齐。

    - 全部就绪 → 直接返回，不联网；
    - 有缺失 → 先问你，同意后边下边显示进度；
    - 你拒绝或下载失败 → 照常启动，界面里会提示缺哪些能力；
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
        from tkinter import messagebox
        probe = tk.Tk()
        probe.withdraw()
        ok = messagebox.askyesno(
            "小莹 AI · 首次准备运行资源",
            f"这台电脑还缺这些运行资源：{names}\n"
            f"合计约 {need}，需要从仓库下载一次，之后一直存在本机。\n\n"
            "现在下载吗？（选“否”会先启动，但 Ollama、模型、内置浏览器等能力不可用）",
        )
        probe.destroy()
        if not ok:
            return

        import queue as _q
        import threading as _t
        win = tk.Tk()
        win.title("小莹 AI · 下载运行资源")
        win.geometry("520x160")
        win.configure(bg="#ffffff")
        win.attributes("-topmost", True)
        tk.Label(win, text=f"正在准备 {names}", bg="#ffffff",
                 font=("Microsoft YaHei UI", 11), anchor="w").pack(fill="x", padx=16, pady=(14, 2))
        from tkinter import ttk
        bar = ttk.Progressbar(win, orient="horizontal", mode="determinate")
        bar.pack(fill="x", padx=16, pady=8)
        tip = tk.Label(win, text="准备开始…", bg="#ffffff", fg="#444444", anchor="w")
        tip.pack(fill="x", padx=16)

        events = _q.Queue()

        def worker():
            try:
                res = remote_assets.ensure(cfg, only=list(_RESOURCE_IDS),
                                           progress=lambda ev: events.put(("ev", ev)))
                events.put(("done", res))
            except Exception:
                events.put(("done", {"failed": [traceback.format_exc()[-800:]]}))

        _t.Thread(target=worker, daemon=True).start()

        def pump():
            try:
                while True:
                    kind, payload = events.get_nowait()
                    if kind == "ev":
                        total = payload.get("total") or 0
                        done = payload.get("done") or 0
                        if total:
                            bar["maximum"] = total
                            bar["value"] = min(done, total)
                        tip.config(text=f"{payload.get('msg','')}  "
                                        f"{remote_assets.human_size(done)}/{remote_assets.human_size(total)}")
                    else:
                        failed = (payload or {}).get("failed") or []
                        if failed:
                            tip.config(text="部分资源没下成功，可稍后在「运行资源」里重试")
                            win.update_idletasks()
                            win.after(4000, win.destroy)
                        else:
                            tip.config(text="全部就绪，正在启动…")
                            win.update_idletasks()
                            win.after(1200, win.destroy)
                        return
            except _q.Empty:
                pass
            win.after(400, pump)

        win.after(400, pump)
        win.mainloop()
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

        # 大件运行资源改为按需从仓库补齐；缺就跑一次下载向导，全就绪则不联网。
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
