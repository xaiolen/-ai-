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
import os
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
_dir: Optional[Path] = None
_our_handler: Optional[logging.Handler] = None
# 日志模块自己出错不能抛、也不能往自己身上写（会递归），
# 所以留一小圈「最近出错」记录，供诊断时查看，而不是无声吞掉。
_SWALLOWED: list = []


def _note(where: str, exc: Any) -> None:
    if len(_SWALLOWED) >= 20:
        del _SWALLOWED[0]
    try:
        _SWALLOWED.append((where, "%s: %s" % (type(exc).__name__, exc)))
    except Exception as inner:
        _SWALLOWED.append((where, "记录失败: %s" % type(inner).__name__))


def swallowed() -> list:
    """最近 20 条日志模块内部错误，给体检/排查用。"""
    return list(_SWALLOWED)


def _target_dir() -> Path:
    """日志目录：默认 runtime/logs，环境变量 XIAOYING_LOG_DIR 可改写。

    支持改写是为了跑测试时不往真实日志里塞假错误——之前的测试就把
    「测试点: ValueError」写进了 app 日志，体检时被当成真实故障统计。
    """
    env = os.environ.get("XIAOYING_LOG_DIR", "").strip()
    return Path(env) if env else LOG_DIR


def _ensure_logger() -> logging.Logger:
    global _logger, _log_path, _dir, _our_handler
    want = _target_dir()
    if _logger is not None and _dir == want:
        return _logger
    want.mkdir(parents=True, exist_ok=True)
    lg = logging.getLogger("xiaoying")
    lg.setLevel(logging.DEBUG)
    lg.propagate = False
    # 只摘掉本模块自己挂的 handler；别把别人（如 logsetup）挂的也一起清了，
    # 否则日志会悄悄跳到另一个目录，排查时对不上号。
    if _our_handler is not None:
        try:
            lg.removeHandler(_our_handler)
            _our_handler.close()
        except Exception as exc:
            _note("ensure_logger:remove_handler", exc)
        _our_handler = None
    _log_path = want / f"app_{time.strftime('%Y%m%d')}.log"
    handler = logging.handlers.RotatingFileHandler(
        str(_log_path), maxBytes=_MAX_BYTES, backupCount=_BACKUP_COUNT,
        encoding="utf-8", delay=True)
    handler.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"))
    lg.addHandler(handler)
    _our_handler = handler
    _dir = want
    _logger = lg
    return lg


def reset() -> None:
    """丢掉本模块的 handler 与缓存，下一次写日志时按当前目录重建。"""
    global _logger, _log_path, _dir, _our_handler
    with _lock:
        if _our_handler is not None:
            try:
                logging.getLogger("xiaoying").removeHandler(_our_handler)
                _our_handler.close()
            except Exception as exc:
                _note("reset:remove_handler", exc)
        _our_handler = None
        _logger = None
        _log_path = None
        _dir = None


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
    except Exception as exc:
        # 日志写入失败绝不能反噬主流程，但也不能无声——记进内部错误环。
        _note("record", exc)


def info(where: str, msg: str = "") -> None:
    record("info", where, None, msg)


def warn(where: str, exc: Any = None, msg: str = "") -> None:
    record("warn", where, exc, msg)


def error(where: str, exc: Any = None, msg: str = "") -> None:
    record("error", where, exc, msg)


def log_dir() -> Path:
    return _log_path.parent if _log_path else _target_dir()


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
