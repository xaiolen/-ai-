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


if __name__ == "__main__":
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    # 安装包自带 Playwright 浏览器；全新电脑不联网也能无头抓取。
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

        from xiaoying.app import main
        main()
    except SystemExit:
        raise
    except Exception:
        crash_entry("启动失败", traceback.format_exc(), auto_fix=True)
        raise SystemExit(1)
