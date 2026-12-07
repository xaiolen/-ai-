# -*- coding: utf-8 -*-
"""周报：把这一周真实跑过的东西汇成一段人话。

只读不写业务数据，只输出一份 Markdown。所有数字都来自
`runtime/selection/selection_store.db` 里已有的行，没有数据就写
「本周没有记录」，绝不补齐、不估算。

对外：`collect(days)` / `render(data)` / `write(days)` / `save_text(text)`。
全部不抛异常。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List

from . import app_log
from . import selection_store

ROOT = Path(__file__).resolve().parent.parent
REPORT_DIR = ROOT / "runtime" / "reports"


def _day(ts: Any) -> str:
    """把 '2026-12-07 21:04:00+08:00' / '2026-12-07 21:04:00' 统一成 2026-12-07。"""
    text = str(ts or "").strip()
    return text[:10] if len(text) >= 10 else ""


def _window(days: int, today: str = "") -> List[str]:
    days = max(1, int(days or 7))
    stamp = today or time.strftime("%Y-%m-%d")
    base = time.mktime(time.strptime(stamp, "%Y-%m-%d"))
    return [time.strftime("%Y-%m-%d", time.localtime(base - 86400 * i)) for i in range(days)]


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def collect(days: int = 7, platform: str = "", today: str = "") -> Dict[str, Any]:
    """取窗口内的真实记录。读不到就返回空结构，并带一条 error。"""
    out: Dict[str, Any] = {"days": max(1, int(days or 7)), "platform": platform,
                           "dates": _window(days, today), "runs": [], "decisions": [],
                           "outcomes": [], "error": ""}
    try:
        selection_store.init_db()
        runs = selection_store.list_runs(platform=platform, limit=400)
        out["runs"] = [r for r in runs if _day(r.get("started_at")) in out["dates"]]
        decisions = selection_store.list_decisions(platform=platform, limit=5000)
        out["decisions"] = [d for d in decisions if _day(d.get("decided_at")) in out["dates"]]
        outcomes = selection_store.list_outcomes(platform=platform, limit=5000)
        # outcomes 表没有时间列，按累计口径统计，不假装是本周新增。
        out["outcomes"] = outcomes
    except Exception as exc:
        out["error"] = "%s: %s" % (type(exc).__name__, exc)
        app_log.warn("weekly", "周报读取失败：%s" % out["error"])
    return out


def _group_decisions(rows: List[Dict[str, Any]]) -> Dict[str, int]:
    stat: Dict[str, int] = {}
    for row in rows:
        stage = str(row.get("stage") or "未标注").strip() or "未标注"
        stat[stage] = stat.get(stage, 0) + 1
    return stat


def render(data: Dict[str, Any]) -> str:
    """把 collect() 的结果排成 Markdown。没有数据时直说没有。"""
    days = data.get("days") or 7
    dates = data.get("dates") or []
    head = "## 近 %d 天周报（%s ~ %s）" % (
        days, dates[-1] if dates else "-", dates[0] if dates else "-")
    lines = [head, ""]
    if data.get("error"):
        lines += ["> 读取失败：%s" % data["error"], ""]
        return "\n".join(lines)

    runs = data.get("runs") or []
    decisions = data.get("decisions") or []
    outcomes = data.get("outcomes") or []

    if not runs and not decisions and not outcomes:
        lines.append("本周没有记录（没跑过采集，也没有做决定）。")
        return "\n".join(lines)

    # 采集场次
    done = [r for r in runs if str(r.get("status") or "") in ("完成", "done", "ok")]
    got = sum(int(_num(r.get("total"))) for r in runs)
    lines.append("**采集**：跑了 %d 场（完成 %d 场），累计入库 %d 行。" % (len(runs), len(done), got))
    if runs:
        lines.append("")
        for r in runs[:8]:
            lines.append("- %s %s %s：入库 %s 行" % (
                _day(r.get("started_at")), r.get("platform") or "-",
                r.get("status") or "-", int(_num(r.get("total")))))
    lines.append("")

    # 决定
    if decisions:
        stat = _group_decisions(decisions)
        lines.append("**决定**：共 %d 条 —— %s。" % (
            len(decisions), "、".join("%s %d" % (k, v) for k, v in stat.items())))
        lines.append("")
    else:
        lines.append("**决定**：本周没有记录决定（只在看，没下手）。")
        lines.append("")

    # 结果
    if outcomes:
        win = [o for o in outcomes if str(o.get("success") or "") in ("1", "True", "true", "成功")]
        rate = len(win) * 100.0 / len(outcomes)
        lines.append("**结果（累计）**：回填 %d 个，成功 %d 个（%.0f%%）。" % (len(outcomes), len(win), rate))
        by_label: Dict[str, List[int]] = {}
        for o in outcomes:
            label = str(o.get("label") or "未标注")
            slot = by_label.setdefault(label, [0, 0])
            slot[0] += 1
            slot[1] += 1 if o in win else 0
        for label, (total, ok) in sorted(by_label.items(), key=lambda kv: -kv[1][0]):
            lines.append("- %s：%d 个，成功 %d" % (label, total, ok))
        lines.append("")
    else:
        lines.append("**结果**：本周没有回填结果，成功率暂时算不出来（不猜）。")
        lines.append("")

    lines.append("> 口径：全部数字来自本地选品库，缺记录的项写「没有记录」，没有补数。")
    return "\n".join(lines)


def save_text(text: str, name: str = "") -> str:
    """落盘到 runtime/reports/，返回路径；失败返回空串。"""
    try:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = name or ("weekly-%s.md" % time.strftime("%Y%m%d"))
        path = REPORT_DIR / stamp
        path.write_text(text, encoding="utf-8")
        return str(path)
    except Exception as exc:
        app_log.warn("weekly", "周报落盘失败：%s %s" % (type(exc).__name__, exc))
        return ""


def latest() -> str:
    """最近一份周报的路径；没有返回空串。"""
    try:
        files = sorted(REPORT_DIR.glob("weekly-*.md"),
                       key=lambda p: p.stat().st_mtime)
    except Exception as exc:
        app_log.warn("weekly", "读周报目录失败：%s" % exc)
        return ""
    return str(files[-1]) if files else ""


def stale(days: int = 7) -> bool:
    """报告周期内没有新的周报就算过期。

    启动时用这个判断要不要补一份。读不到目录/读不到时间一律当成过期——
    宁可多重一份，也别让周报悄悄断更。
    """
    try:
        d = max(1, int(days or 7))
    except Exception:
        d = 7
    try:
        files = sorted(REPORT_DIR.glob("weekly-*.md"),
                       key=lambda p: p.stat().st_mtime)
        if not files:
            return True
        return files[-1].stat().st_mtime < (time.time() - d * 86400)
    except Exception as exc:
        app_log.warn("weekly", "判断周报是否过期失败：%s" % exc)
        return True


def write(days: int = 7, platform: str = "") -> str:
    """一条命令出周报，返回文件路径（失败返回空串）。"""
    text = render(collect(days=days, platform=platform))
    return save_text(text)