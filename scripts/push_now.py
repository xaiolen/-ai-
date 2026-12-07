# -*- coding: utf-8 -*-
"""把本地提交推到 GitHub，网络时好时坏时只重试、不重复提交。

为什么单独一个脚本：这台机器到 github.com 的 **读** 一直是通的（ls-remote 两秒就回），
只有 push 用的 POST 会被掐。掐的时候 git 自己会挂很久，手动等不如让它重试几次。
脚本只做三件事：看清落后几个提交、按间隔重试、成功就停。不 force、不改历史。

用法：py\\python.exe scripts\\push_now.py [次数] [间隔秒]
"""
from __future__ import annotations

import logging
import subprocess
import sys
import time

ROOT = r"D:\小莹AI"

log = logging.getLogger("push")
logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)


def run(args: list, timeout: int = 120) -> tuple:
    p = subprocess.run(args, cwd=ROOT, capture_output=True, text=True,
                       timeout=timeout, encoding="utf-8", errors="replace")
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def main() -> int:
    tries = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    wait = int(sys.argv[2]) if len(sys.argv) > 2 else 20

    code, out = run(["git", "fetch", "origin", "main"], timeout=90)
    if code != 0:
        tail = [ln for ln in out.strip().splitlines() if ln.strip()][-1:]
        log.warning("取远端状态失败（网络）：%s", " | ".join(tail) or "无输出")

    code, out = run(["git", "rev-list", "--count", "origin/main..main"])
    ahead = out.strip() if code == 0 else "?"
    log.info("本地领先远端 %s 个提交", ahead)
    if ahead in ("0", ""):
        log.info("已经同步，不需要推。")
        return 0

    for i in range(1, tries + 1):
        log.info("第 %d/%d 次推送…", i, tries)
        try:
            code, out = run(["git", "push", "origin", "main"], timeout=210)
        except subprocess.TimeoutExpired:
            log.warning("  超时（大概率还是被掐），继续重试")
            time.sleep(wait)
            continue
        tail = [ln for ln in out.strip().splitlines() if ln.strip()][-3:]
        if code == 0:
            log.info("推成功：%s", " | ".join(tail))
            return 0
        log.warning("  失败：%s", " | ".join(tail))
        time.sleep(wait)

    log.warning("多次重试仍失败。开代理后再跑一次这个脚本即可，本地提交不会丢。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())