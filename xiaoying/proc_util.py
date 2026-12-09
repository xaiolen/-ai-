# -*- coding: utf-8 -*-
"""进程 / 子进程通用兜底工具。

集中放这里，避免各模块各写一份编码、超时、无窗口参数。
- 统一 `encoding="utf-8", errors="replace"`：子进程输出含 GBK 无法解码的字节时
  不再抛 UnicodeDecodeError 把后台读取线程搞崩；
- 统一无窗口标志（Windows 下不弹黑框）；
- 提供残留进程扫描/清理，崩溃重启后避免孤儿 pythonw 占锁、占库。
"""
from __future__ import annotations

import os
import subprocess
import sys
import ctypes
from ctypes import wintypes
from pathlib import Path
from typing import List, Optional, Tuple

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DEFAULT_TIMEOUT = 30


def run(cmd, *, cwd=None, timeout: int = DEFAULT_TIMEOUT, capture: bool = True,
        env=None, shell: bool = False) -> subprocess.CompletedProcess:
    """统一封装 subprocess.run：UTF-8 + errors=replace + 默认超时 + 无窗口。"""
    return subprocess.run(
        cmd, cwd=str(cwd) if cwd else None, capture_output=capture,
        text=True, encoding="utf-8", errors="replace", timeout=timeout,
        env=env, shell=shell, creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def list_python_procs(root: Optional[str] = None) -> List[Tuple[int, str]]:
    """枚举本机 python/pythonw 进程及其可执行路径。

    返回 [(pid, exe_path)]；读不到路径的进程路径为空字符串。
    root 不为空时，可进一步判断是否属于小莹安装目录。
    """
    procs: List[Tuple[int, str]] = []
    if os.name != "nt":
        return procs
    try:
        k32 = ctypes_win32()
        psapi = ctypes_psapi()
        arr = (wintypes.DWORD * 2048)()
        needed = wintypes.DWORD()
        if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr),
                                    ctypes.byref(needed)):
            return procs
        count = needed.value // ctypes.sizeof(wintypes.DWORD)
        for pid in arr[:count]:
            if pid == 0:
                continue
            h = k32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            if not h:
                continue
            try:
                buf = ctypes.create_unicode_buffer(1024)
                n = wintypes.DWORD(1024)
                if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                    path = buf.value
                    if path.lower().endswith(("python.exe", "pythonw.exe")):
                        procs.append((pid, path))
            except Exception:
                pass
            finally:
                k32.CloseHandle(h)
    except Exception:
        pass
    return procs


def ctypes_win32():
    import ctypes
    return ctypes.windll.kernel32


def ctypes_psapi():
    import ctypes
    return ctypes.windll.psapi


def kill_pid(pid: int) -> bool:
    """尽力终止指定进程；成功或已不存在返回 True。"""
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                       capture_output=True, timeout=8,
                       creationflags=CREATE_NO_WINDOW)
        return True
    except Exception:
        return False


def list_exe_procs(exe_names=None) -> List[Tuple[int, str]]:
    """枚举镜像名（小写）落在给定集合内的进程及路径；exe_names 为空则枚举全部。"""
    names = {n.lower() for n in (exe_names or [])} if exe_names else None
    procs: List[Tuple[int, str]] = []
    if os.name != "nt":
        return procs
    try:
        k32 = ctypes_win32()
        psapi = ctypes_psapi()
        arr = (wintypes.DWORD * 2048)()
        needed = wintypes.DWORD()
        if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr),
                                    ctypes.byref(needed)):
            return procs
        count = needed.value // ctypes.sizeof(wintypes.DWORD)
        for pid in arr[:count]:
            if pid == 0:
                continue
            h = k32.OpenProcess(0x1000, False, pid)
            if not h:
                continue
            try:
                buf = ctypes.create_unicode_buffer(1024)
                n = wintypes.DWORD(1024)
                if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                    path = buf.value
                    if names is None or Path(path).name.lower() in names:
                        procs.append((pid, path))
            except Exception:
                pass
            finally:
                k32.CloseHandle(h)
    except Exception:
        pass
    return procs


def kill_root_tree(root: str, exe_names: Optional[List[str]] = None,
                    self_pid: Optional[int] = None) -> List[int]:
    """按安装目录路径清理残留子进程（模型子进程、浏览器 host、网关等）。

    只杀可执行路径落在 root 下的进程；exe_names 为空则不限镜像名。
    排除当前进程本身。返回被清理 PID 列表。
    """
    root_low = (root or "").lower()
    me = self_pid or os.getpid()
    killed: List[int] = []
    if not root_low or os.name != "nt":
        return killed
    for pid, path in list_exe_procs(exe_names):
        if pid == me:
            continue
        if not path:
            continue
        if root_low not in path.lower():
            continue
        if kill_pid(pid):
            killed.append(pid)
    return killed


def cleanup_stale_self(root: str, self_pid: Optional[int] = None) -> List[int]:
    """清理上一轮崩溃残留的小莹 python 进程。

    只杀可执行路径落在小莹安装目录下、且不是当前进程及其子进程的 pythonw/python。
    返回被清理的 PID 列表。读取不到路径的僵尸进程不在这里强杀（权限不足也杀不掉），
    交由单实例锁的孤儿判定兜底。
    """
    root_low = (root or "").lower()
    me = self_pid or os.getpid()
    killed: List[int] = []
    if not root_low or os.name != "nt":
        return killed
    for pid, path in list_python_procs():
        if pid == me:
            continue
        if not path:
            continue
        if root_low in path.lower():
            if kill_pid(pid):
                killed.append(pid)
    return killed
