# -*- coding: utf-8 -*-
"""统一日志与全局异常钩子。

之前的问题是：94 处 print() 和 logging 混着用，日志只在界面里、不落盘，客户机崩了
只能靠人手动打包 diag_pack。这里做三件事（都不改任何界面）：

1. 一个 RotatingFileHandler 写到 runtime/logs/xiaoying.log（5MB × 3，自动轮转）；
2. sys.excepthook / threading.excepthook 兜住「没人接的异常」，包括子线程里的；
3. 提供 log_exception()，给各处 except 想记就记一笔时用，格式统一。

设计上不接管 print：历史代码里的 print 继续打到控制台，避免一次性改动引起回归；
新代码请用 get_logger()。
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, Optional

_LOGGER_NAME = "xiaoying"
_configured = False
_lock = threading.Lock()
_LOG_PATH: Optional[Path] = None

MAX_BYTES = 5 * 1024 * 1024
BACKUP_COUNT = 3
FMT = "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"


def _root() -> Path:
    return Path(__file__).resolve().parent.parent


def log_path() -> Path:
    global _LOG_PATH
    if _LOG_PATH is not None:
        return _LOG_PATH
    base = os.environ.get("XIAOYING_LOG_DIR", "").strip()
    d = Path(base) if base else (_root() / "runtime" / "logs")
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        d = Path(os.environ.get("TEMP") or ".") / "xiaoying-logs"
        try:
            d.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
    _LOG_PATH = d / "xiaoying.log"
    return _LOG_PATH


def setup(level: int = logging.INFO, also_console: bool = False) -> Path:
    """装一次就够，重复调用无副作用；返回日志文件路径。"""
    global _configured
    with _lock:
        logger = logging.getLogger(_LOGGER_NAME)
        if _configured:
            return log_path()
        logger.setLevel(level)
        logger.propagate = False

        path = log_path()
        try:
            fh = logging.handlers.RotatingFileHandler(
                str(path), maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8")
            fh.setFormatter(logging.Formatter(FMT))
            fh.setLevel(level)
            logger.addHandler(fh)
        except Exception:
            # 日志写不了也绝不能让程序起不来
            pass

        if also_console and sys.stderr is not None:
            try:
                sh = logging.StreamHandler(sys.stderr)
                sh.setFormatter(logging.Formatter("%(levelname)-7s %(message)s"))
                logger.addHandler(sh)
            except Exception:
                pass

        _configured = True
    _install_hooks_once()
    return path


def get_logger(name: str = "") -> logging.Logger:
    """取子 logger；没 setup 过会自动 setup，避免调用方忘装。"""
    if not _configured:
        setup()
    return logging.getLogger(_LOGGER_NAME + ("." + name if name else ""))


def log_exception(where: str, exc: Optional[BaseException] = None, level: int = logging.ERROR) -> None:
    """把一次异常连同调用栈写进日志；没传 exc 就取当前正在处理的异常。"""
    log = get_logger("error")
    if exc is None:
        exc = sys.exc_info()[1]
    if exc is None:
        log.log(level, "%s: （没有活动异常）", where)
        return
    log.log(level, "%s: %s: %s\n%s", where, type(exc).__name__, exc,
            "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip())


_hooks_installed = False
_prev_sys_hook: Any = None
_prev_thread_hook: Any = None

CRASH_KEEP = 10


def crash_dir() -> Path:
    d = log_path().parent.parent / "crash"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        d = log_path().parent / "crash"
        try:
            d.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
    return d


def write_crash(exc_type: Any, exc: Any, tb: Any, thread_name: str = "") -> str:
    """崩溃时留一份自包含快照，客户机不用再手动跑 diag_pack。

    里面放：版本、Python、系统、启动方式、栈、日志路径。不含配置内容与密钥。
    """
    if os.environ.get("XIAOYING_CRASH_SNAPSHOT", "1") == "0":
        return ""
    try:
        import platform
        import time

        try:
            from . import __version__ as ver
        except Exception:
            ver = "?"
        ts = time.strftime("%Y%m%d-%H%M%S")
        d = crash_dir()
        path = d / f"crash-{ts}.txt"
        body = "\n".join([
            f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"版本：{ver}",
            f"Python：{platform.python_version()} ({platform.architecture()[0]})",
            f"系统：{platform.platform()}",
            f"线程：{thread_name or 'main'}",
            f"启动：{' '.join(sys.argv)[:400]}",
            f"日志：{log_path()}",
            "",
            "".join(traceback.format_exception(exc_type, exc, tb)).rstrip(),
        ])
        path.write_text(body, "utf-8")
        # 只留最近 10 份，别让崩溃目录涨起来
        try:
            olds = sorted(d.glob("crash-*.txt"))[:-CRASH_KEEP]
            for f in olds:
                f.unlink(missing_ok=True)
        except Exception:
            pass
        return str(path)
    except Exception:
        return ""


def _install_hooks_once() -> None:
    """sys.excepthook + threading.excepthook：主线程/子线程里没被接住的异常都落盘。"""
    global _hooks_installed, _prev_sys_hook, _prev_thread_hook
    with _lock:
        if _hooks_installed:
            return
        _hooks_installed = True
        _prev_sys_hook = sys.excepthook
        try:
            _prev_thread_hook = threading.excepthook
        except Exception:
            _prev_thread_hook = None

    def _sys_hook(exc_type, exc, tb):
        path = ""
        try:
            get_logger("fatal").critical(
                "未捕获异常（主线程）: %s: %s\n%s", exc_type.__name__, exc,
                "".join(traceback.format_exception(exc_type, exc, tb)).rstrip())
            path = write_crash(exc_type, exc, tb)
            if path:
                get_logger("fatal").critical("崩溃快照已写入 %s", path)
        except Exception:
            pass
        # 原钩子继续跑：崩溃包、控制台输出这些既有行为不能被吞
        try:
            if _prev_sys_hook:
                _prev_sys_hook(exc_type, exc, tb)
        except Exception:
            pass

    def _thread_hook(args):
        try:
            name = getattr(getattr(args, "thread", None), "name", "?")
            get_logger("fatal").critical(
                "未捕获异常（线程 %s）: %s: %s\n%s", name,
                getattr(args.exc_type, "__name__", "?"), args.exc_value,
                "".join(traceback.format_exception(
                    args.exc_type, args.exc_value, args.exc_traceback)).rstrip())
            # 子线程崩溃以前在这里蒸发；现在同样留快照，事后能查。
            write_crash(args.exc_type, args.exc_value, args.exc_traceback, str(name))
        except Exception:
            pass
        try:
            if _prev_thread_hook:
                _prev_thread_hook(args)
        except Exception:
            pass

    try:
        sys.excepthook = _sys_hook
    except Exception:
        pass
    try:
        threading.excepthook = _thread_hook
    except Exception:
        pass