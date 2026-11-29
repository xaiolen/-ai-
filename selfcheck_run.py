# -*- coding: utf-8 -*-
r"""安装后/桌面快捷方式：一键自检入口。

用法：
  py\python.exe selfcheck_run.py --fix
  py\python.exe selfcheck_run.py --check
安装程序会在文件释放后自动跑一次 --fix --silent。
"""
from __future__ import annotations

import argparse
import sys


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fix", action="store_true", help="自动修复能修的问题")
    ap.add_argument("--check", action="store_true", help="只检查，不修改")
    ap.add_argument("--silent", action="store_true", help="不弹窗，只写报告")
    a = ap.parse_args()
    auto = not a.check
    from xiaoying.selfcheck import run_selfcheck, REPORT_DIR
    rep = run_selfcheck(auto_fix=auto, log=lambda m, *_: print(m))
    # 核心链路离线回归测试；不通过记入报告，但不打断安装
    try:
        from xiaoying import selftest_core
        rc_test = selftest_core.main()
        rep["selftest_rc"] = rc_test
        rep["ok"] = bool(rep.get("ok")) and rc_test == 0
    except Exception as e:  # noqa: BLE001
        rep["selftest_rc"] = 1
        rep["selftest_error"] = str(e)[:200]
    print(f"\n自检{'通过' if rep.get('ok') else '有问题'}；报告：{REPORT_DIR / 'latest.txt'}")
    if not a.silent:
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            messagebox.showinfo("小莹自检",
                                ("全部通过，可以直接用。\n\n" if rep.get("ok")
                                 else f"发现 {rep.get('errors', 0)} 项待修，已尽量自动处理。\n\n")
                                + f"报告：{REPORT_DIR / 'latest.txt'}")
            root.destroy()
        except Exception:
            pass
    if a.silent:
        # 安装器静默调用时永远返回 0，避免“自检发现问题”把安装流程打断。
        # 真实结果仍写在 runtime/selfcheck/latest.txt。
        return 0
    return 0 if rep.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
