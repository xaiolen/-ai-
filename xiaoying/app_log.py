# -*- coding: utf-8 -*-
"""轻量落盘日志：关键路径异常不再只靠界面内存日志（1400 行即截断、重启即丢）。

- 写到 runtime/logs/app_YYYYMMDD.log，按天分文件，单文件超 2MB 自动编号轮转；
- 线程安全：工作线程下载主图/写库/导出都可直接调用；
- 只记录诊断需要的信息（位置 + 异常类型 + 摘要），不记录密钥、Cookie、个人数据；
- 写入失败本身不再二次抛异常，避免把日志问题放大成主流程崩溃。
"""
from __future__ import annotations

import logging
import logging.handlers
import threading
import time
from pathlib import Path
from typing import Any, Optional

from .config import ROOT

LOG_DIR = ROOT / "runtime" / "logs"
_MAX_BYTES = 2 * 1024 * 1024
_BACKUP_COUNT = 7

_lock = threading.Lock()
_logger: Optional[logging.Logger] = None
_log_path: Optional[Path] = None


def _ensure_logger() -> logging.Logger:
    global _logger, _log_path
    if _logger is not None:
        return _logger
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    _log_path = LOG_DIR / f"app_{time.strftime('%Y%m%d')}.log"
    lg = logging.getLogger("xiaoying")
    lg.setLevel(logging.DEBUG)
    lg.propagate = False
    # 避免重复挂 handler（模块被反复 import / 进程内重建）。
    for h in list(lg.handlers):
        lg.removeHandler(h)
    handler = logging.handlers.RotatingFileHandler(
        str(_log_path), maxBytes=_MAX_BYTES, backupCount=_BACKUP_COUNT,
        encoding="utf-8", delay=True)
    handler.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"))
    lg.addHandler(handler)
    _logger = lg
    return lg


def _safe_str(value: Any) -> str:
    try:
        text = str(value)
    except Exception:
        return "<repr failed>"
    # 截断超长堆栈/返回体，避免日志被一条异常撑爆。
    return text if len(text) <= 600 else text[:600] + " …(truncated)"


def record(level: str, where: str, exc: Any = None, msg: str = "") -> None:
    """统一落盘入口。level: info/warn/error；where 标明调用位置。"""
    try:
        with _lock:
            lg = _ensure_logger()
        parts = [f"({where})"] if where else []
        if msg:
            parts.append(_safe_str(msg))
        if exc is not None:
            import traceback
            if isinstance(exc, BaseException):
                parts.append(f"{type(exc).__name__}: {_safe_str(exc)}")
                # 错误级保留堆栈，warn/info 只留摘要，控制日志体积。
                if level == "error":
                    parts.append(" | " + _safe_str(traceback.format_exc()))
            else:
                parts.append(_safe_str(exc))
        text = " ".join(parts)
        lvl = {"warn": logging.WARNING, "error": logging.ERROR,
               "info": logging.INFO}.get(level, logging.INFO)
        lg.log(lvl, text)
    except Exception:
        # 日志写入失败绝不能反噬主流程。
        pass


def info(where: str, msg: str = "") -> None:
    record("info", where, None, msg)


def warn(where: str, exc: Any = None, msg: str = "") -> None:
    record("warn", where, exc, msg)


def error(where: str, exc: Any = None, msg: str = "") -> None:
    record("error", where, exc, msg)


def log_dir() -> Path:
    return LOG_DIR


def current_log_path() -> Optional[Path]:
    return _log_path
