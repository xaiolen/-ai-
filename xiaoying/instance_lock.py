# -*- coding: utf-8 -*-
"""单实例互斥：防止多开小莹绕过“运行中”限制。"""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

MUTEX_NAME = "Local\\XiaoyingRPA-Studio-SingleInstance-v1"
ROOT = Path(__file__).resolve().parent.parent


def _list_python_procs() -> list:
    """枚举本机 python/pythonw 进程及其可执行路径（复用 proc_util，不依赖 wmic）。"""
    try:
        from .proc_util import list_python_procs
        return list_python_procs()
    except Exception:
        return []


class InstanceLock:
    def __init__(self, name: str = MUTEX_NAME):
        self.name = name
        self.handle = None

    def acquire(self) -> bool:
        if os.name != "nt":
            return True
        k32 = ctypes.windll.kernel32
        k32.SetLastError(0)
        self.handle = k32.CreateMutexW(None, True, self.name)
        err = k32.GetLastError()
        if not self.handle:
            return False
        if err == 183:  # ERROR_ALREADY_EXISTS
            # 先确认持锁进程是否真的还在；若不在（孤儿/残留锁），接管重建
            if self._mutex_orphaned():
                try:
                    k32.CloseHandle(self.handle)
                except Exception:
                    pass
                k32.SetLastError(0)
                self.handle = k32.CreateMutexW(None, True, self.name)
                if self.handle and k32.GetLastError() != 183:
                    return True
                # 仍被占用：回退到误判退出路径
                try:
                    k32.CloseHandle(self.handle)
                except Exception:
                    pass
                self.handle = None
                return False
            try:
                k32.CloseHandle(self.handle)
            except Exception:
                pass
            self.handle = None
            return False
        return True

    def _mutex_orphaned(self) -> bool:
        """判断持锁者是否已是残留孤儿进程。

        持锁者若是本会话已经退出的 pythonw（崩溃残留），内核 mutex 仍在，
        这里枚举本机 python/pythonw 进程的可执行路径；没有任何一个小莹主程序
        进程在跑即判定为孤儿锁，允许新实例接管。命令行在受限进程里读不到，
        所以用可执行路径 + 启动目录是否落在小莹安装目录来判断。
        """
        try:
            procs = _list_python_procs()
            main_alive = False
            root = str(ROOT).lower()
            for _pid, path in procs:
                low = path.lower()
                if root and root in low:
                    main_alive = True
                    break
                # 兜底：进程映像名落在小莹目录下
                if "xiaoying" in low:
                    main_alive = True
                    break
            return not main_alive
        except Exception:
            return False

    def release(self) -> None:
        if self.handle and os.name == "nt":
            try:
                ctypes.windll.kernel32.CloseHandle(self.handle)
            except Exception:
                pass
        self.handle = None
