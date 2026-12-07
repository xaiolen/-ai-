# -*- coding: utf-8 -*-
"""把本地提交推到 GitHub：先走 HTTPS，不通再走 SSH(443)。

这台机器的实际情况：读一直通（ls-remote 两秒回），只有 HTTPS 的 push 会被掐；
SSH 走 ssh.github.com:443 的 TCP 是通的，所以留了第二条路。
两条路都要凭据：
  · HTTPS 用 Windows 凭据管理器里的令牌（现成的）；
  · SSH 用 ~/.ssh/xiaoying_github，公钥必须先加到 GitHub 账号里，否则会出现
    "Permission denied (publickey)"——那不是网络问题，是钥匙还没被认。

脚本只做：看落后几个提交 → 按顺序试 → 成功就停。不 force、不改历史。
用法：py\\python.exe scripts\\push_now.py [次数] [间隔秒]
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import time

ROOT = r"D:\小莹AI"
SSH_URL = "git@github.com:xaiolen/-ai-.git"
# git 自带的 ssh 会把中文用户目录读成乱码（/c/Users/\300\356），
# 于是找不到 ~/.ssh 里的钥匙和 known_hosts。这里直接用绝对路径喂给它，不看 HOME。
SSH_KEY = os.path.expanduser(r"~\.ssh\xiaoying_github")
KNOWN = os.path.expanduser(r"~\.ssh\known_hosts")
SSH_CMD = ("ssh -i \"%s\" -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new "
           "-o UserKnownHostsFile=\"%s\" -o ConnectTimeout=12" % (SSH_KEY, KNOWN))

log = logging.getLogger("push")
logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)


def run(args: list, timeout: int = 120) -> tuple:
    p = subprocess.run(args, cwd=ROOT, capture_output=True, text=True,
                       timeout=timeout, encoding="utf-8", errors="replace")
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def ensure_ssh_remote() -> str:
    """加一条 ssh 远端（只加一次），返回远端名；加不上就用 origin 顶着。"""
    code, _out = run(["git", "remote", "get-url", "ssh"])
    if code == 0:
        return "ssh"
    code, out = run(["git", "remote", "add", "ssh", SSH_URL])
    if code != 0:
        log.warning("加不了 ssh 远端：%s", out.strip()[:120])
        return ""
    log.info("已添加远端 ssh → %s", SSH_URL)
    return "ssh"


def main() -> int:
    tries = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    wait = int(sys.argv[2]) if len(sys.argv) > 2 else 15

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

    routes = [r for r in ("origin", ensure_ssh_remote()) if r]
    for i in range(1, tries + 1):
        for remote in routes:
            log.info("第 %d/%d 次 · 走 %s", i, tries, remote)
            args = ["git"]
            if remote == "ssh":
                args += ["-c", "core.sshCommand=" + SSH_CMD]
            args += ["push", remote, "main"]
            try:
                code, out = run(args, timeout=150)
            except subprocess.TimeoutExpired:
                log.warning("  超时（大概率被掐），换下一条路")
                continue
            tail = [ln for ln in out.strip().splitlines() if ln.strip()][-3:]
            if code == 0:
                log.info("推成功（%s）：%s", remote, " | ".join(tail))
                return 0
            text = " | ".join(tail)
            if "publickey" in text:
                log.warning("  SSH 钥匙还没被 GitHub 认（公钥没加过），这条路现在不能用")
            else:
                log.warning("  失败：%s", text)
        time.sleep(wait)

    log.warning("都没通。要么开代理走 HTTPS，要么把 ~/.ssh/xiaoying_github.pub 加到 GitHub。")
    log.warning("本地提交不会丢，随时可以再跑这个脚本。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())