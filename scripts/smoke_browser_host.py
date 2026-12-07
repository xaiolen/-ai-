# -*- coding: utf-8 -*-
"""内置浏览器宿主冒烟：真起一次 WebView2 窗口，等 ready，数一下标签和窗口，再关掉。\n\n用法：& 'D:\\小莹AI\\py\\python.exe' 'scripts\\smoke_browser_host.py'\n就绪判据：INFO 里 ready:true、tabs>=1、窗口标题含「内置浏览器」。"""
import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(r"D:\小莹AI")
PY = ROOT / "py" / "python.exe"
INFO = ROOT / "runtime" / "browser_host.json"
STORAGE = ROOT / "runtime" / "browser_data" / "_smoke"


def window_titles():
    out = []
    user32 = ctypes.windll.user32

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, _lp):
        n = user32.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value.strip():
                out.append(buf.value)
        return True

    user32.EnumWindows(cb, None)
    return out


def main():
    INFO.unlink(missing_ok=True)
    proc = subprocess.Popen(
        [str(PY), str(ROOT / "xiaoying_browser_host.py"),
         "--url", "xy://home", "--storage", str(STORAGE)],
        cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    t0 = time.time()
    info = {}
    # 启动时先写一份 ready:false，别把它当结论；等 ready 变 true 或写出 error 才算数
    while time.time() - t0 < 45:
        time.sleep(0.5)
        try:
            info = json.loads(INFO.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if info.get("ready") is True or info.get("error"):
            break
    elapsed = time.time() - t0
    titles = window_titles()
    win = [t for t in titles if "内置浏览器" in t]
    sys.stdout.write(json.dumps({
        "ready": info.get("ready"),
        "error": info.get("error"),
        "tabs": info.get("tabs"),
        "http_port": info.get("http_port"),
        "elapsed": round(elapsed, 1),
        "window": win[:1],
    }, ensure_ascii=False) + chr(10))
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return 0 if info.get("ready") else 1


if __name__ == "__main__":
    sys.exit(main())
