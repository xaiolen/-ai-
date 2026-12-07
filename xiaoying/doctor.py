# -*- coding: utf-8 -*-
"""小莹体检：只诊断、不自动改，把"哪里不对、该怎么办"写成一份人话报告。

和 `selfcheck.py` 的分工：
- `selfcheck` 是开机时的一键自检，会**自动修**（切档、起服务），面向"先把机器救活"；
- `doctor` 是随时可跑的体检，**一条都不改**，面向"这软件现在有没有隐患"。
  自动修是危险动作，体检报告里带自动修，等于让病人自己开刀。

检查项（每项独立 try，互不牵连）：
1. 数据库完整性（PRAGMA integrity_check，含快照与历史库）
2. 最近 24 小时日志里的错误/警告，按消息聚类，看"今天到底出过什么问题"
3. 数据源能不能取到数据（复用 data_source，不重复探测逻辑）
4. 版本号三处是否一致
5. 配置文件能否正常加载
6. 磁盘剩余空间

对外：`run` / `render` / `write`。全部不抛异常。
"""
from __future__ import annotations

import re
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import app_log

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "runtime" / "logs"
REPORT_DIR = ROOT / "runtime" / "reports"
DB_PATHS = [
    ROOT / "runtime" / "selection" / "selection_store.db",
    ROOT / "runtime" / "run_history.db",
    ROOT / "runtime" / "shop_ingest.db",
    ROOT / "runtime" / "opencore.db",
]
_LINE_RE = re.compile(r"^\d{2}:\d{2}:\d{2} \[(ERROR|WARN)\]\s*(?:\[([^\]]+)\])?\s*(.*)$")
# logsetup 写的是另一种格式：2026-12-08 00:00:00 ERROR [thread] xiaoying: msg
# 它接的是「没人接的异常」，恰恰最需要出现在体检里，不能漏。
_LINE_RE2 = re.compile(r"^\d{4}-\d{2}-\d{2} [\d:,]+ (ERROR|WARNING)\s*\[[^\]]*\]\s*([^:]+):\s*(.*)$")
# 「数据自检：缺主图 1、缺佣金 1…」说的是页面字段没采全，不是程序崩了。
# 混在 error 里会把真实的崩溃埋掉，所以单独计一类。
_DATA_QUALITY_HINTS = ("数据自检", "缺主图", "缺佣金")


def _item(key: str, title: str, level: str, detail: str, advice: str = "") -> Dict[str, str]:
    """level: ok / warn / fail。整个模块只认这三个词，别的地方不用自己判。"""
    return {"key": key, "标题": title, "级别": level, "说明": detail, "建议": advice}


def check_databases(paths: Optional[List[Path]] = None) -> Dict[str, Any]:
    """PRAGMA integrity_check。库不存在算 ok（还没跑过），不算坏。"""
    todo = [Path(p) for p in (paths if paths is not None else DB_PATHS)]
    checked, bad, missing = [], [], []
    for path in todo:
        if not path.exists():
            missing.append(path.name)
            continue
        try:
            conn = sqlite3.connect(str(path), timeout=5)
            try:
                result = conn.execute("PRAGMA integrity_check").fetchone()
            finally:
                conn.close()
            ok = bool(result) and str(result[0]).lower() == "ok"
            checked.append(path.name)
            if not ok:
                bad.append("%s: %s" % (path.name, (result[0] if result else "无返回")))
        except Exception as exc:
            bad.append("%s: %s %s" % (path.name, type(exc).__name__, exc))
    if bad:
        return _item("db", "数据库完整性", "fail", "；".join(bad[:3]),
                     "先备份 runtime 下的 .db，再跑一次 check_code；别直接删库")
    if not checked:
        return _item("db", "数据库完整性", "ok",
                     "还没有数据库文件（%s），属于首次运行状态" % ("、".join(missing[:3]) or "无"))
    detail = "%d 个库完好" % len(checked)
    if missing:
        detail += "，未创建：%s" % "、".join(missing[:3])
    return _item("db", "数据库完整性", "ok", detail)


def scan_logs(days: int = 1, log_dir: Optional[Path] = None) -> Dict[str, Any]:
    """扫最近 N 天日志，把 ERROR/WARN 按「位置 + 前 40 字」聚类。

    聚类是为了让你看到"同一个错犯了 200 次"，而不是被 200 行淹没。
    """
    base = Path(log_dir) if log_dir else LOG_DIR
    if not base.exists():
        return {"级别": "ok", "说明": "还没有日志目录", "错误": 0, "警告": 0, "聚类": []}
    cutoff = time.time() - 86400 * max(1, int(days))
    errors = warns = quality = 0
    stats: Dict[str, Dict[str, Any]] = {}
    quality_stats: Dict[str, int] = {}
    files = sorted(list(base.glob("app_*.log")) + list(base.glob("xiaoying.log*")))
    for path in files:
        try:
            if path.stat().st_mtime < cutoff - 86400:
                continue
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    stripped = line.strip()
                    matched = _LINE_RE.match(stripped) or _LINE_RE2.match(stripped)
                    if not matched:
                        continue
                    level, where, msg = matched.group(1), matched.group(2) or "-", matched.group(3)
                    level = "ERROR" if level == "ERROR" else "WARN"
                    if any(hint in msg for hint in _DATA_QUALITY_HINTS):
                        quality += 1
                        head = "数据自检" if "数据自检" in msg else msg[:20]
                        quality_stats[head] = quality_stats.get(head, 0) + 1
                        continue
                    if level == "ERROR":
                        errors += 1
                    else:
                        warns += 1
                    key = "%s｜%s" % (where, msg[:40])
                    slot = stats.setdefault(key, {"where": where, "msg": msg[:60], "n": 0})
                    slot["n"] += 1
        except Exception:
            continue
    top = sorted(stats.values(), key=lambda s: -s["n"])[:5]
    if errors:
        level, advice = "warn", "看下面的聚类；同一个错反复出现说明是稳定复现，不是偶发"
    elif warns:
        level, advice = "ok", "只有警告，先不处理也行"
    else:
        level, advice = "ok", ""
    detail = "近 %d 天：错误 %d 条、警告 %d 条" % (max(1, int(days)), errors, warns)
    if quality:
        detail += "、数据质量提示 %d 条（字段没采全，不算程序故障）" % quality
    item = _item("log", "运行日志", level, detail, advice)
    item.update({"错误": errors, "警告": warns, "数据质量": quality,
                 "聚类": top, "质量聚类": quality_stats})
    return item


def check_sources() -> Dict[str, Any]:
    """数据源能不能取到真数据。不能取到不算软件坏，但必须写清楚。"""
    try:
        from . import data_source
        rows = data_source.table()
    except Exception as exc:
        return _item("source", "数据源", "warn", "读不到数据源登记表：%s" % exc,
                     "检查 data_source.py 是否被改动")
    usable = [r["name"] for r in rows if r.get("usable")]
    blocked = [r["name"] for r in rows if not r.get("usable")]
    detail = "可用 %d 家%s；未接通 %d 家%s" % (
        len(usable), ("（%s）" % "、".join(usable)) if usable else "",
        len(blocked), ("（%s）" % "、".join(blocked[:4])) if blocked else "")
    if usable:
        return _item("source", "数据源", "ok", detail)
    return _item("source", "数据源", "warn", detail,
                 "配一个 Key 或登录一个平台，否则前端拿到的只能是空表")


def check_version(root: Optional[Path] = None) -> Dict[str, Any]:
    """版本号三处是否一致。不一致会导致排查时对不上号。"""
    base = Path(root) if root else ROOT
    found: Dict[str, str] = {}
    try:
        init = (base / "xiaoying" / "__init__.py").read_text(encoding="utf-8")
        matched = re.search(r'__version__\s*=\s*"([^"]+)"', init)
        found["__init__.py"] = matched.group(1) if matched else ""
    except Exception:
        found["__init__.py"] = ""
    try:
        text = (base / "pyproject.toml").read_text(encoding="utf-8")
        matched = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
        found["pyproject.toml"] = matched.group(1) if matched else ""
    except Exception:
        found["pyproject.toml"] = ""
    values = {v for v in found.values() if v}
    if not values:
        return _item("version", "版本号", "warn", "三处都没读到版本号", "检查文件是否被裁剪")
    if len(values) > 1:
        return _item("version", "版本号", "fail",
                     "不一致：%s" % "；".join("%s=%s" % kv for kv in found.items()),
                     "把三处版本号同步成同一个，否则排查会对不上号")
    return _item("version", "版本号", "ok", "三处一致：%s" % list(values)[0])


def check_config() -> Dict[str, Any]:
    try:
        from .config import load_config
        cfg = load_config() or {}
    except Exception as exc:
        return _item("config", "配置", "fail", "%s: %s" % (type(exc).__name__, exc),
                     "config.json 可能有语法错误，先看是不是多了逗号")
    if not isinstance(cfg, dict) or not cfg:
        return _item("config", "配置", "warn", "配置为空", "确认 config.json 是否被清空")
    profile = str(cfg.get("active_profile") or "")
    return _item("config", "配置", "ok", "已加载 %d 项%s" % (
        len(cfg), ("，当前档位 %s" % profile) if profile else ""))


def check_disk(path: Optional[Path] = None) -> Dict[str, Any]:
    target = Path(path) if path else ROOT
    try:
        usage = shutil.disk_usage(str(target))
    except Exception as exc:
        return _item("disk", "磁盘空间", "warn", "读不到：%s" % exc)
    free_gb = usage.free / (1024 ** 3)
    if free_gb < 2:
        return _item("disk", "磁盘空间", "fail", "只剩 %.1f GB" % free_gb, "清理磁盘再跑采集")
    if free_gb < 10:
        return _item("disk", "磁盘空间", "warn", "剩 %.1f GB" % free_gb, "尽快清理，采集会产生大量快照")
    return _item("disk", "磁盘空间", "ok", "剩 %.1f GB" % free_gb)


def run(days: int = 1) -> Dict[str, Any]:
    """跑全部检查，返回 {items, verdict, 错误数, 警告数}。单项失败不影响其它项。"""
    items: List[Dict[str, Any]] = []
    for fn in (check_databases, lambda: scan_logs(days), check_sources,
               check_version, check_config, check_disk):
        try:
            items.append(fn())
        except Exception as exc:
            items.append(_item("unknown", "未知检查项", "warn",
                               "%s: %s" % (type(exc).__name__, exc),
                               "这一项本身出错了，把这段发给开发看"))
    fails = [i for i in items if i.get("级别") == "fail"]
    warns = [i for i in items if i.get("级别") == "warn"]
    verdict = "fail" if fails else ("warn" if warns else "ok")
    return {"items": items, "verdict": verdict,
            "失败": len(fails), "警告": len(warns), "时间": time.strftime("%Y-%m-%d %H:%M:%S")}


def render(result: Dict[str, Any]) -> str:
    mark = {"ok": "√", "warn": "!", "fail": "×"}
    head = {"ok": "体检通过", "warn": "有需要注意的地方", "fail": "有必须先修的问题"}
    lines = ["## 小莹体检 %s" % result.get("时间", ""),
             "", "**结论：%s**（失败 %d · 警告 %d）" % (
                 head.get(result.get("verdict"), "未知"),
                 result.get("失败", 0), result.get("警告", 0)), ""]
    for item in result.get("items", []):
        lines.append("%s **%s**：%s" % (mark.get(item.get("级别"), "-"),
                                        item.get("标题"), item.get("说明")))
        if item.get("建议"):
            lines.append("    - 建议：%s" % item["建议"])
        for cluster in (item.get("聚类") or [])[:3]:
            lines.append("    - 高频：%s ×%d —— %s" % (
                cluster.get("where"), cluster.get("n"), cluster.get("msg")))
    lines += ["", "> 这份体检只读不改：数据库、配置、界面一条都没动。"]
    return "\n".join(lines)


def write(days: int = 1, name: str = "") -> str:
    text = render(run(days))
    try:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        path = REPORT_DIR / (name or ("doctor-%s.md" % time.strftime("%Y%m%d-%H%M")))
        path.write_text(text, encoding="utf-8")
        return str(path)
    except Exception as exc:
        app_log.warn("doctor", "体检报告落盘失败：%s %s" % (type(exc).__name__, exc))
        return ""