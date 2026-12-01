# -*- coding: utf-8 -*-
"""运行资源补取工具。

用法：
    py\\python.exe fetch_assets.py --status        # 只看哪些资源缺、缺多少
    py\\python.exe fetch_assets.py --fetch all     # 补齐全部缺失资源（后台无窗口）
    py\\python.exe fetch_assets.py --fetch py,ollama
    py\\python.exe fetch_assets.py                 # 图形界面（推荐给用户点）

资源来自公开仓库（默认 xaiolen/xiaoying-assets），下载后自动校验 sha256 并解包到安装目录。
"""
from __future__ import annotations

import argparse
import queue
import sys
import threading
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def _cfg():
    from xiaoying.config import load_config
    return load_config()


def cmd_status() -> int:
    from xiaoying import remote_assets
    st = remote_assets.status(_cfg())
    if st.get("error"):
        print("清单读取失败：", st["error"])
        return 1
    print(f"资源仓库：{st['repo']}")
    for p in st["packages"]:
        mark = "已就绪" if p["installed"] else "缺失"
        print(f"  [{mark}] {p['id']:<14} {remote_assets.human_size(p['bytes']):>10}  -> {p['target']}")
    print("合计需下载：", remote_assets.human_size(st["missing_bytes"]))
    return 0


def cmd_fetch(only: str) -> int:
    from xiaoying import remote_assets
    ids = None if (not only or only == "all") else [x.strip() for x in only.split(",") if x.strip()]

    def progress(ev):
        if ev["total"]:
            pct = ev["done"] * 100.0 / ev["total"]
            sys.stdout.write(f"\r{ev['msg']:<48} {pct:5.1f}%  {remote_assets.human_size(ev['done'])}/{remote_assets.human_size(ev['total'])}")
            sys.stdout.flush()

    res = remote_assets.ensure(_cfg(), only=ids, progress=progress, auto=False)
    print()
    print("完成:", res.get("ok") or "无")
    if res.get("failed"):
        print("失败:", "; ".join(res["failed"]))
        return 1
    if res.get("error"):
        print("错误:", res["error"])
        return 1
    return 0


def cmd_gui() -> int:
    import tkinter as tk
    from tkinter import ttk, messagebox
    from xiaoying import remote_assets

    cfg = _cfg()
    root = tk.Tk()
    root.title("小莹 AI · 运行资源")
    root.geometry("560x420")
    root.configure(bg="#ffffff")

    st = remote_assets.status(cfg)
    tk.Label(root, text="运行资源状态", font=("Microsoft YaHei UI", 14, "bold"),
             bg="#ffffff", anchor="w").pack(fill="x", padx=18, pady=(16, 4))
    tk.Label(root, text=f"来源：{st.get('repo','')}",
             fg="#666666", bg="#ffffff", anchor="w").pack(fill="x", padx=18)

    body = tk.Frame(root, bg="#ffffff")
    body.pack(fill="both", expand=True, padx=18, pady=10)

    rows = {}
    for p in st.get("packages", []):
        row = tk.Frame(body, bg="#ffffff")
        row.pack(fill="x", pady=3)
        txt = f"{p['desc'] or p['id']}"
        tk.Label(row, text=txt, bg="#ffffff", anchor="w", width=34).pack(side="left")
        tk.Label(row, text=remote_assets.human_size(p["bytes"]), bg="#ffffff",
                 fg="#666666", width=10, anchor="e").pack(side="left")
        var = tk.BooleanVar(value=not p["installed"])
        cb = tk.Checkbutton(row, text="下载" if not p["installed"] else "已就绪",
                            variable=var, bg="#ffffff", state="normal" if not p["installed"] else "disabled")
        cb.pack(side="left", padx=8)
        rows[p["id"]] = (var, p["installed"])

    bar = ttk.Progressbar(root, orient="horizontal", mode="determinate")
    bar.pack(fill="x", padx=18, pady=(6, 2))
    status_lbl = tk.Label(root, text=f"共需 {remote_assets.human_size(st.get('missing_bytes', 0))}",
                          fg="#333333", bg="#ffffff", anchor="w")
    status_lbl.pack(fill="x", padx=18)

    q: queue.Queue = queue.Queue()
    cancel = threading.Event()

    def worker(ids):
        def progress(ev):
            q.put(("progress", ev))
        try:
            res = remote_assets.ensure(cfg, only=ids, progress=progress, cancel=cancel, auto=False)
            q.put(("result", res))
        except Exception:
            q.put(("error", traceback.format_exc()))

    def on_start():
        ids = [pid for pid, (var, installed) in rows.items() if not installed and var.get()]
        if not ids:
            messagebox.showinfo("小莹 AI", "没有勾选需要下载的资源。")
            return
        start_btn.config(state="disabled")
        threading.Thread(target=worker, args=(ids,), daemon=True).start()
        pump()

    def pump():
        try:
            while True:
                kind, payload = q.get_nowait()
                if kind == "progress":
                    ev = payload
                    if ev.get("total"):
                        bar["maximum"] = ev["total"]
                        bar["value"] = min(ev["done"], ev["total"])
                    status_lbl.config(text=f"{ev.get('msg','')}  {remote_assets.human_size(ev.get('done',0))}/{remote_assets.human_size(ev.get('total',0))}")
                elif kind == "result":
                    ok = payload.get("ok") or []
                    bad = payload.get("failed") or []
                    start_btn.config(state="normal")
                    bar["value"] = 0
                    if bad:
                        status_lbl.config(text="部分失败：" + "; ".join(bad))
                        messagebox.showwarning("小莹 AI", "部分资源下载失败，可重试：\n" + "\n".join(bad))
                    else:
                        status_lbl.config(text="已全部就绪： " + ", ".join(ok))
                        messagebox.showinfo("小莹 AI", "资源已就绪，可以启动小莹了。")
                    return
                elif kind == "error":
                    start_btn.config(state="normal")
                    status_lbl.config(text="出错，详见日志")
                    messagebox.showerror("小莹 AI", payload[-1200:])
                    return
        except queue.Empty:
            pass
        root.after(400, pump)

    start_btn = tk.Button(root, text="开始下载", command=on_start, bg="#111111", fg="#ffffff",
                          relief="flat", font=("Microsoft YaHei UI", 11), padx=18, pady=6)
    start_btn.pack(pady=(4, 14))
    root.mainloop()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--status", action="store_true", help="只查看状态")
    ap.add_argument("--fetch", default="", help="下载：all 或逗号分隔的包 id")
    args = ap.parse_args()
    if args.status:
        return cmd_status()
    if args.fetch:
        return cmd_fetch(args.fetch)
    return cmd_gui()


if __name__ == "__main__":
    raise SystemExit(main())
