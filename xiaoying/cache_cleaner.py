# -*- coding: utf-8 -*-
"""缓存清理：自动按保留天数清理，设置页可手动勾选清理。

原则：只删可再生的缓存/日志/旧截图；数据库、导出结果、模型、配置一律不碰。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Dict, Iterable, List

from .config import ROOT

RUNTIME = ROOT / "runtime"
TARGETS = {
    "logs": RUNTIME / "logs",
    "failures": RUNTIME / "failures",
    "images": RUNTIME / "selection" / "images",
    "tmp": RUNTIME / "tmp",
    "img_search": RUNTIME / "cache" / "img_search",
}
# 选品导出快照：只清 selection 根层的 csv/json，不动 images 子目录与 selection_store.db。
EXPORT_DIR = RUNTIME / "selection"
EXPORT_SUFFIX = {".csv", ".json"}

DEFAULT_DAYS = {"logs": 15, "failures": 15, "images": 15, "tmp": 3, "exports": 15, "img_search": 15}

# 保留期仅允许这三档；其余非法值回落默认 15 天。
KEEP_DAYS_CHOICES = (7, 15, 30)
DEFAULT_KEEP_DAYS = 15


def _keep_days(cfg: dict | None) -> int:
    try:
        d = int((cfg or {}).get("cache", {}).get("keep_days") or DEFAULT_KEEP_DAYS)
    except Exception:
        d = DEFAULT_KEEP_DAYS
    return d if d in KEEP_DAYS_CHOICES else DEFAULT_KEEP_DAYS


def _files(root: Path) -> List[Path]:
    if not root.exists():
        return []
    try:
        return [p for p in root.rglob("*") if p.is_file()]
    except Exception:
        return []


def _export_files() -> List[Path]:
    """selection 根层的 csv/json 快照（不递归 images 子目录）。"""
    if not EXPORT_DIR.exists():
        return []
    try:
        return [p for p in EXPORT_DIR.iterdir()
                if p.is_file() and p.suffix.lower() in EXPORT_SUFFIX]
    except Exception:
        return []


def stats() -> Dict[str, Dict[str, float]]:
    out: Dict[str, Dict[str, float]] = {}
    now = time.time()
    for key, root in TARGETS.items():
        fs = _files(root)
        out[key] = {"files": float(len(fs)), "mb": round(sum(p.stat().st_size for p in fs if p.exists()) / 1048576.0, 1),
                    "oldest_days": round(max([(now - p.stat().st_mtime) / 86400.0 for p in fs if p.exists()] or [0]), 1)}
    fs = _export_files()
    out["exports"] = {"files": float(len(fs)), "mb": round(sum(p.stat().st_size for p in fs if p.exists()) / 1048576.0, 1),
                      "oldest_days": round(max([(now - p.stat().st_mtime) / 86400.0 for p in fs if p.exists()] or [0]), 1)}
    return out


def clean(categories: Iterable[str] = ("logs", "failures", "images", "tmp", "exports"),
          days: int | None = None) -> Dict[str, object]:
    """删除过期产物。day=None 时使用每类默认保留天数。

    覆盖：日志文字、失败截图、商品主图、临时文件、选品导出快照(csv/json)。
    商品库/跟品/回填结果、模型、配置不在这里删。
    """
    deleted = 0
    freed = 0
    errors: List[str] = []
    now = time.time()
    for key in categories:
        root = TARGETS.get(key)
        if key == "exports":
            fs = _export_files()
            prune_dirs = False
        elif root and root.exists():
            fs = _files(root)
            prune_dirs = True
        else:
            continue
        keep = int(days if days is not None else DEFAULT_DAYS.get(key, DEFAULT_KEEP_DAYS))
        cutoff = now - max(0, keep) * 86400
        for p in fs:
            try:
                if p.stat().st_mtime < cutoff:
                    freed += p.stat().st_size
                    p.unlink()
                    deleted += 1
            except Exception as e:
                errors.append(f"{p}: {e}")
        # 清空目录里的空子目录（导出快照根层不做目录清理）
        if prune_dirs and root is not None:
            try:
                for d in sorted([x for x in root.rglob("*") if x.is_dir()], reverse=True):
                    if not any(d.iterdir()):
                        d.rmdir()
            except Exception:
                pass
    return {"deleted": deleted, "mb": round(freed / 1048576.0, 1), "errors": errors[:20]}


def clean_db_history(days: int | None = None) -> Dict[str, object]:
    """按保留天数清理数据库里的过程记录（观测历史、运行历史、已结束流程）。

    商品库、跟品清单、回填结果属于资产，不参与清理。失败不抛错，仅记错误信息。
    """
    keep = _keep_days({"cache": {"keep_days": days}}) if days is not None else DEFAULT_KEEP_DAYS
    result: Dict[str, object] = {}
    try:
        from . import selection_store
        result["selection"] = selection_store.prune_old(keep)
    except Exception as e:
        result["selection"] = {"error": str(e)}
    try:
        from .run_state import RunStore
        store = RunStore()
        try:
            result["runs"] = store.prune_finished(keep)
        finally:
            store.close()
    except Exception as e:
        result["runs"] = {"error": str(e)}
    return result


def auto_clean(cfg: dict | None = None) -> Dict[str, object]:
    days = _keep_days(cfg)
    res = clean(("logs", "failures", "images", "tmp", "exports", "img_search"), days=days)
    res["db"] = clean_db_history(days)
    return res


BROWSER_CACHE_NAMES = ("cache", "code cache", "gpucache", "dawncache")


def _browser_cache_dirs(base: Path | None = None) -> List[Path]:
    if base is not None:
        bases = [base]
    else:
        # 旧独立宿主目录 + 主壳/第二实例两套 WebView2 UserData，缓存目录都扫。
        bases = [RUNTIME / "browser_data",
                 RUNTIME / "webview2" / "web_storage",
                 RUNTIME / "webview2" / "browser_storage"]
    out: List[Path] = []
    try:
        for b in bases:
            if not b.exists():
                continue
            for d in b.rglob("*"):
                if d.is_dir() and d.name.lower() in BROWSER_CACHE_NAMES:
                    out.append(d)
    except Exception:
        pass
    return out


def browser_cache_stats() -> Dict[str, float]:
    """只统计浏览器可再生的 Cache/Code Cache/GPUCache，不碰 Cookie。"""
    dirs = _browser_cache_dirs()
    files = 0
    size = 0
    for d in dirs:
        for p in _files(d):
            try:
                size += p.stat().st_size
                files += 1
            except Exception:
                pass
    return {"files": float(files), "mb": round(size / 1048576.0, 1)}


def clean_browser_cache() -> Dict[str, object]:
    """清理浏览器可再生的 Cache/Code Cache/GPUCache；不删登录资料。

    仅用于浏览器未打开时；浏览器正在运行时请用 BrowserService.clear_cache()。
    """
    bases = [RUNTIME / "browser_data",
             RUNTIME / "webview2" / "web_storage",
             RUNTIME / "webview2" / "browser_storage"]
    if not any(b.exists() for b in bases):
        return {"deleted": 0, "mb": 0, "note": "没有浏览器数据"}
    deleted = 0
    freed = 0
    for d in _browser_cache_dirs():
        for p in _files(d):
            try:
                freed += p.stat().st_size
                p.unlink()
                deleted += 1
            except Exception:
                pass
    return {"deleted": deleted, "mb": round(freed / 1048576.0, 1)}
