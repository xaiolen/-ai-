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


# ── 散落脚本的修剪 ────────────────────────────────────────────────────
# runtime/logs 里除了本模块（自带 2MB×7 轮转），还散着 hang_watchdog、reveal、
# ui_boot、glass trace、splash 等十几个"只管追加"的写入点。逐个改造价高且容易漏
# （实测 stack_hang.log 已堆到 443KB / 9414 行，且 164 条都是旧版误报），
# 所以统一在启动后台修剪：单文件超限只留尾部，长期不动的老日志直接清掉。
_ADHOC_LIMIT_KB = 512
_ADHOC_KEEP_KB = 256
_ADHOC_KEEP_DAYS = 14


def trim_runtime_logs(limit_kb: int = _ADHOC_LIMIT_KB,
                      keep_kb: int = _ADHOC_KEEP_KB) -> int:
    """把超限的追加型日志裁成尾部若干 KB，返回处理掉的文件数。只碰 logs 目录。"""
    n = 0
    try:
        if not LOG_DIR.exists():
            return 0
        import time as _t
        now = _t.time()
        for f in LOG_DIR.glob("*.log"):
            try:
                if f.name.startswith("app_"):
                    continue                      # 这份由 RotatingFileHandler 管
                st = f.stat()
                if (now - st.st_mtime > _ADHOC_KEEP_DAYS * 86400
                        and st.st_size > 4096):
                    f.unlink()
                    n += 1
                    continue
                if st.st_size <= limit_kb * 1024:
                    continue
                with open(f, "rb") as fh:
                    fh.seek(max(0, st.st_size - keep_kb * 1024))
                    fh.readline()                 # 丢掉可能被切开的半行
                    tail = fh.read()
                head = ("[小莹] 该日志曾超过 %dKB，已截断，只保留末尾约 %dKB（%s）"
                        % (limit_kb, keep_kb, _t.strftime("%Y-%m-%d %H:%M")) + "\n")
                tmp = f.with_suffix(f.suffix + ".trim")
                with open(tmp, "wb") as fh:
                    fh.write(head.encode("utf-8") + tail)
                tmp.replace(f)
                n += 1
            except Exception:
                continue
    except Exception as e:
        record("warn", "trim_runtime_logs", e)
    if n:
        record("info", "trim_runtime_logs", None, "修剪/清理 %d 个日志文件" % n)
    return n
