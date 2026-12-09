# -*- coding: utf-8 -*-
"""一键诊断包：把「出问题要看的东西」汇总成单个文本文件。

动机（本轮实测）：日志散在 4 个地方（runtime/logs/*.log、runtime/selfcheck/latest.txt、
runtime/browser_host.json、debug.log），用户报障只能截图，我要自己翻一遍才知道状况。
导出后一个文件就能说明：版本、环境、GPU/显存、磁盘、体检结论、浏览器与 FastMoss 状态、
各日志尾部、配置摘要（**密钥/token 一律打码**）。

只读操作，不改任何数据；输出到 runtime/diag/小莹诊断-<版本>-<时间>.txt。
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .config import ROOT, load_config

OUT_DIR = ROOT / "runtime" / "diag"
LOG_DIR = ROOT / "runtime" / "logs"
TAIL_LINES = 40
# 任何看起来像凭据的字段都要打码，诊断包是给人转发的
_SECRET_KEYS = ("api_key", "apikey", "token", "secret", "password", "cookie", "auth",
                "credential", "access_key", "secret_key", "private_key", "webhook",
                "session", "私钥", "passwd", "pwd", "authorization")

import re as _re
# 文本级脱敏：Bearer/Token/Key= 后的凭据串、URL 内 user:pass@host、长密文
_RE_BEARER = _re.compile(
    r"(Bearer|Token|Api-Key|X-[A-Za-z-]*Token|key)\s*[:=]\s*\S+|"
    r"(Bearer|Token)\s+\S+", _re.I)
_RE_USERINFO = _re.compile(r"[A-Za-z0-9._%+-]+:[^@/\s]+@")


def _mask(v: Any) -> str:
    s = str(v or "")
    if not s:
        return "(空)"
    if len(s) <= 6:
        return "*" * len(s)
    return s[:3] + "*" * max(4, len(s) - 6) + s[-3:]


def _redact_text(s: Any) -> str:
    """对一段自由文本做凭据打码；日志行、内联 URL 都走这一道。"""
    t = str(s or "")
    t = _RE_BEARER.sub(lambda m: (m.group(1) or m.group(2) or "credential") + "=***", t)
    t = _RE_USERINFO.sub("***:***@", t)
    return t


def _secret_key(k: str) -> bool:
    kl = str(k).lower()
    return any(t in kl for t in _SECRET_KEYS)


def _cfg_digest(cfg: Dict[str, Any]) -> List[str]:
    out: List[str] = []

    def walk(node: Any, path: str, depth: int = 0) -> None:
        if depth > 3:
            return
        if isinstance(node, dict):
            for k, v in node.items():
                p = f"{path}.{k}" if path else str(k)
                if isinstance(v, (dict, list)):
                    if _secret_key(k):
                        out.append(f"  {p} = {_mask(v)}")
                    else:
                        walk(v, p, depth + 1)
                elif _secret_key(k):
                    out.append(f"  {p} = {_mask(v)}")
                else:
                    s = _redact_text(v)
                    out.append(f"  {p} = {s if len(s) <= 90 else s[:90] + '…'}")
        elif isinstance(node, list):
            out.append(f"  {path} = [{len(node)} 项] " +
                       ", ".join(str(x)[:40] for x in node[:4]))

    walk(cfg, "")
    return out


def _sh(cmd: List[str], timeout: int = 6) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                           if os.name == "nt" else 0)
        return (r.stdout or r.stderr or "").strip()
    except Exception as e:
        return f"(取不到：{type(e).__name__} {e})"


def _env_block() -> List[str]:
    ln: List[str] = []
    ln.append(f"  系统  {platform.system()} {platform.release()} build "
              f"{platform.version().split()[-1] if os.name == 'nt' else ''}")
    ln.append(f"  Python {sys.version.split()[0]}  · 运行解释器 {sys.executable}")
    ln.append(f"  安装目录 {ROOT}")
    ln.append(f"  临时目录 {Path(os.environ.get('TEMP', ''))}")
    cpu = os.environ.get("NUMBER_OF_PROCESSORS", "?")
    ln.append(f"  CPU 逻辑核 {cpu}  ·  {platform.processor() or ''}")
    try:
        # 优先按安装目录实际路径查所在卷；裸盘符（"D:"）在受限进程可能解析到错误卷，
        # 目录路径失败时再回退盘符根目录。
        probe = str(ROOT)
        try:
            du = shutil.disk_usage(probe)
        except Exception:
            probe = str(Path(str(ROOT)).drive) + "\\"
            du = shutil.disk_usage(probe)
        free_gb = du.free / 1073741824
        total_gb = du.total / 1073741824
        ln.append(f"  磁盘（安装盘）剩余 {free_gb:.1f}GB / 共 {total_gb:.1f}GB")
    except Exception as e:
        ln.append(f"  磁盘读取失败 {e}")
    return ln


def _mem_gb() -> float:
    try:
        import ctypes
        import ctypes.wintypes as wt

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        m = MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return round(m.ullTotalPhys / 1073741824, 1)
    except Exception:
        return -1.0


def _gpu_block() -> List[str]:
    smi = r"C:\WINDOWS\system32\nvidia-smi.exe"
    if not Path(smi).exists():
        return ["  未找到 nvidia-smi（可能无独显）"]
    txt = _sh([smi, "--query-gpu=name,utilization.gpu,memory.used,memory.total,driver_version",
               "--format=csv,noheader"])
    lines = [f"  {x.strip()}" for x in txt.splitlines() if x.strip()]
    procs = _sh([smi, "--query-compute-apps=pid,used_memory", "--format=csv,noheader"])
    if procs:
        lines.append("  占用 GPU 的进程（pid/显存）：")
        for row in procs.splitlines()[:8]:
            lines.append(f"    {row.strip()}")
    return lines or ["  nvidia-smi 无输出"]


def _log_tails() -> List[str]:
    out: List[str] = []
    if LOG_DIR.exists():
        for p in sorted(LOG_DIR.glob("app_*.log"))[-2:]:
            out.append(f"  · 主日志 {p.name}（{p.stat().st_size/1024:.0f}KB，已按 2MB 轮转）")
    files = ["xiaoying.log", "ui_boot.log", "reveal.log", "ollama.log", "stack_hang.log"]
    for name in files:
        p = LOG_DIR / name
        if not p.exists():
            continue
        size_kb = p.stat().st_size / 1024
        try:
            tail = p.read_text(encoding="utf-8-sig", errors="ignore").splitlines()[-TAIL_LINES:]
        except Exception as e:
            out.append(f"  == {name} 读取失败 {e}")
            continue
        out.append(f"  == {name}（{size_kb:.0f}KB，末 {len(tail)} 行）==")
        out += ["     " + _redact_text(x)[:200] for x in tail[-12:]]
    return out


def _runtime_block() -> List[str]:
    out: List[str] = []
    host = ROOT / "runtime" / "browser_host.json"
    if host.exists():
        try:
            info = json.loads(host.read_text(encoding="utf-8-sig"))
            pid = int(info.get("pid") or 0)
            alive = False
            if pid:
                try:
                    os.kill(pid, 0)
                    alive = True
                except Exception:
                    alive = False
            out.append(f"  内置浏览器：pid={pid} {'在跑' if alive else '已退出'} "
                       f"port={info.get('port')} status={info.get('status')}")
        except Exception as e:
            out.append(f"  内置浏览器：browser_host.json 读不了 {e}")
    else:
        out.append("  内置浏览器：还没启动过")
    ck = ROOT / "runtime" / "browser_data" / "EBWebView" / "Default" / "Network" / "Cookies"
    out.append(f"  FastMoss 登录档案：{'存在，更新于 ' + time.strftime('%Y-%m-%d %H:%M', time.localtime(ck.stat().st_mtime)) if ck.exists() else '不存在（未登录）'}")
    key = ROOT / "runtime" / "fastmoss_api.json"
    out.append(f"  FastMoss API Key：{'已配置' if key.exists() else '未配置（网页通道不需要）'}")
    rep = ROOT / "runtime" / "selfcheck" / "latest.txt"
    if rep.exists():
        out.append(f"  最近体检：{rep.stat().st_mtime and time.strftime('%Y-%m-%d %H:%M', time.localtime(rep.stat().st_mtime))}")
        out += ["    | " + x for x in rep.read_text(encoding="utf-8-sig", errors="ignore").splitlines()[:6]]
    else:
        out.append("  最近体检：还没跑过（启动后 3 秒会自动跑一次）")
    for rel in ("runtime/webview2", "runtime/tmp", "runtime/models", "py"):
        p = ROOT / rel
        if p.exists():
            try:
                n = sum(1 for _ in p.rglob("*") if _.is_file())
            except Exception:
                n = -1
            out.append(f"  目录 {rel}：{n} 个文件")
        else:
            out.append(f"  目录 {rel}：缺失（首跑会自动补）")
    return out


def _thread_block() -> List[str]:
    """线程水位只读采集：总数/daemon 数、未命名清单、归属分组。只观测，不改调度。"""
    import threading
    out: List[str] = []
    try:
        ths = threading.enumerate()
        daemon = sum(1 for t in ths if t.daemon)
        unnamed = [t.name for t in ths if not t.name or t.name.startswith("Thread-")]
        out.append(f"  线程水位：共 {len(ths)}（daemon {daemon}，前台 {len(ths) - daemon}）")
        if unnamed:
            out.append("  未命名线程：" + ", ".join(unnamed[:12]))
        groups: Dict[str, int] = {}
        for t in ths:
            nm = t.name or ""
            key = nm.split("-")[0] if "-" in nm else nm
            if key:
                groups[key] = groups.get(key, 0) + 1
        if groups:
            top = sorted(groups.items(), key=lambda x: -x[1])[:10]
            out.append("  归属分组：" + "，".join(f"{k} {v}" for k, v in top))
    except Exception as e:
        out.append(f"  线程水位采集失败：{type(e).__name__} {e}")
    return out


def build(open_after: bool = False) -> Optional[Path]:
    cfg = load_config()
    lines = [f"小莹AI 诊断包 · v{__version__}",
             f"生成时间 {time.strftime('%Y-%m-%d %H:%M:%S')}",
             "（本文件不含任何密钥/Cookie 明文，可直接转发）",
             "",
             "【环境与路径】"]
    env = _env_block()
    mem = _mem_gb()
    if mem > 0:
        env.insert(4, f"  物理内存 {mem}GB")
    lines += env
    lines += ["", "【显卡】"] + _gpu_block()
    lines += ["", "【运行库与功能状态】"] + _runtime_block()
    lines += ["", "【线程水位】"] + _thread_block()
    lines += ["", "【配置摘要（凭据已打码）】"] + _cfg_digest(cfg)
    lines += ["", "【日志尾部】"] + _log_tails()
    try:
        from .selfcheck import SelfCheck
        sc = SelfCheck(auto_fix=False, log=lambda *a, **k: None, pull_model=False)
        sc.run()
        bad = [i for i in sc.items if i["ok"] is not True]
        lines += ["", f"【体检现跑结论】{len(sc.items)} 项，待修/提示 {len(bad)} 项"]
        for i in sc.items:
            tag = {True: "OK", False: "待修", None: "提示"}[i["ok"]]
            lines.append(f"  [{tag}] {i['title']}: {i['detail']}")
            if i.get("fix"):
                lines.append(f"        建议：{i['fix']}")
    except Exception as e:
        lines += ["", f"【体检现跑失败】{type(e).__name__}: {e}"]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"小莹诊断-v{__version__}-{time.strftime('%Y%m%d-%H%M%S')}.txt"
    out.write_text("\n".join(lines), encoding="utf-8")
    # 只保留最近 10 份，避免 diag 目录自己变成新的垃圾山
    olds = sorted(OUT_DIR.glob("小莹诊断-*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in olds[10:]:
        try:
            p.unlink()
        except Exception:
            pass
    if open_after:
        try:
            os.startfile(str(out))
        except Exception:
            pass
    return out
