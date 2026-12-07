# -*- coding: utf-8 -*-
"""驾驶舱 WebView2 宿主冒烟：真起 Chromium，等一次 ready，跑几个命令，再停掉。

    py\\python.exe scripts\\smoke_cockpit_host.py

为什么需要它：这个宿主跑在独立线程里，语法过了不代表能起来——CLR 引用、
WebView2 运行时、HWND 挂父、消息泵任一处坏掉，界面上只会看到「驾驶舱一片黑」。
单测碰不到这些，只能真起一次。

注意：`_build` 里要调 `tk_widget.winfo_id()`，必须发生在 Tk 主循环运行期间
（否则 _tkinter 报 "main thread is not in main loop"），所以这里的顺序是
「先 mainloop，再在 after 回调里启动宿主」，与真实使用一致。
"""
import sys
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying.cockpit_host import CockpitHost  # noqa: E402

DOCS = ROOT / "docs"
RUNTIME = ROOT / "runtime" / "webview2"
STORAGE = ROOT / "runtime" / "webview2" / "smoke_storage"
TIMEOUT = 40.0

res = {}


def main() -> int:
    root = tk.Tk()
    root.geometry("900x700+60+60")
    frame = tk.Frame(root, width=800, height=600)
    frame.pack(fill="both", expand=True)
    root.update()

    def start():
        host = CockpitHost(
            frame, DOCS, STORAGE,
            webview2_runtime=RUNTIME if (RUNTIME / "msedgewebview2.exe").exists() else None,
            entry="cockpit/cockpit.html",
            cdp_port=0,          # 不抢调试端口，避免和正在跑的实例冲突
            on_message=lambda _t: None,
        )
        res["host"] = host
        res["t0"] = time.time()
        host.start()
        root.after(300, poll)

    def poll():
        host = res["host"]
        if host._ready.is_set():
            root.after(1200, exercise)
        elif time.time() - res["t0"] > TIMEOUT:
            res["timeout"] = True
            finish()
        else:
            root.after(300, poll)

    def exercise():
        """泵上真跑几条命令：尺寸 / JS / 延迟 JS / 显隐。"""
        host = res["host"]
        try:
            host.resize(60, 60, 700, 520)
            host.js("window.__xySmoke = 1;")
            host.js_when_ready("window.__xySmoke2 = 1;")
            host.hide()
            time.sleep(0.2)
            host.show()
            res["cmds"] = "ok"
        except Exception as exc:
            res["cmds"] = repr(exc)
        root.after(1000, finish)

    def finish():
        host = res["host"]
        res["ok"] = host._ok
        res["elapsed"] = time.time() - res["t0"]
        res["core"] = getattr(host, "_core", None) is not None
        res["form"] = getattr(host, "_form_hwnd", 0) != 0
        res["wv"] = getattr(host, "_wv_hwnd", 0) != 0
        host.stop()
        root.after(600, lambda: (res.__setitem__("alive", host._thread.is_alive()),
                                 root.quit()))

    root.after(200, start)
    root.mainloop()
    if root.winfo_exists():
        root.destroy()

    problems = []
    if not res.get("ok"):
        problems.append(f"宿主没就绪（{res.get('elapsed', 0):.1f}s，超时={res.get('timeout', False)}）")
    if not res.get("core"):
        problems.append("core 没挂上")
    if not (res.get("form") and res.get("wv")):
        problems.append(f"窗口句柄缺失 form={res.get('form')} wv={res.get('wv')}")
    if res.get("cmds") != "ok":
        problems.append(f"命令泵异常：{res.get('cmds')}")
    if res.get("alive", True):
        problems.append("线程未退出")

    if problems:
        out = ["驾驶舱宿主冒烟失败："]
        out.extend(f"  - {p}" for p in problems)
        sys.stdout.write("\n".join(out) + "\n")
        return 1
    sys.stdout.write(
        f"驾驶舱宿主冒烟通过：ready {res.get('elapsed', 0):.1f}s · "
        f"core/form/wv 就绪 · 命令泵正常 · 线程已退出\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())