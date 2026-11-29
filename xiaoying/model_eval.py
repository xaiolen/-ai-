# -*- coding: utf-8 -*-
"""模型体检与轻量反馈闭环。

不训练权重，只做三件对窄任务 Agent 最有效的事：
1. 把每次模型调用的延迟、状态、置信度汇总成可读指标；
2. 把 Autopilot 的成功率、无效动作、连续无变化汇总出来；
3. 允许用户用“纠正：……”记下正确答案，后续同类调用作为少样本参考。

数据都落在 runtime/ 下，既不上传，也不参与安装包升级覆盖。
"""
from __future__ import annotations

import json
import statistics
import time
from pathlib import Path
from typing import Any, Dict, List

MAX_LINES = 20000


def _root(cfg: Dict[str, Any] | None) -> Path:
    root = (cfg or {}).get("_root") if isinstance(cfg, dict) else None
    if root:
        return Path(root)
    return Path(__file__).resolve().parent.parent


def _runtime(cfg: Dict[str, Any] | None) -> Path:
    p = _root(cfg) / "runtime"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _tail_jsonl(path: Path, limit: int = MAX_LINES) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    out: List[Dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if isinstance(obj, dict):
                    out.append(obj)
                if len(out) > limit:
                    out = out[-limit:]
    except Exception:
        return []
    return out


def _pct(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((len(s) - 1) * p))))
    return float(s[idx])


def _append(path: Path, rec: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def record_feedback(cfg: Dict[str, Any], goal: str, correction: str,
                    verdict: str = "corrected", caller: str = "sidebar",
                    model: str = "") -> Dict[str, Any]:
    """记录一次人工纠正，供后续同类请求做少样本参考。"""
    rec = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "verdict": verdict if verdict in ("good", "bad", "corrected") else "corrected",
        "caller": str(caller or "sidebar"),
        "goal": str(goal or "")[:600],
        "correction": str(correction or "")[:600],
        "model": str(model or ""),
    }
    try:
        _append(_runtime(cfg) / "model_feedback.jsonl", rec)
        return {"ok": True, "record": rec}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def few_shot(cfg: Dict[str, Any], caller: str = "", limit: int = 3) -> List[Dict[str, str]]:
    """取最近几条相关纠正。只保留短文本，避免把提示词撑爆。"""
    rows = _tail_jsonl(_runtime(cfg) / "model_feedback.jsonl", limit=200)
    out: List[Dict[str, str]] = []
    for r in reversed(rows):
        if str(r.get("verdict")) not in ("good", "corrected"):
            continue
        if caller and str(r.get("caller")) not in (caller, "all"):
            continue
        goal = str(r.get("goal") or "").strip()
        corr = str(r.get("correction") or "").strip()
        if not corr or len(corr) > 240:
            continue
        out.append({"goal": goal[:120], "correction": corr[:240]})
        if len(out) >= max(1, int(limit)):
            break
    return out


def _assistant_stats(cfg: Dict[str, Any]) -> Dict[str, Any]:
    rows = _tail_jsonl(_runtime(cfg) / "assistant_audit.jsonl")
    if not rows:
        return {"calls": 0}
    threshold = float(((cfg or {}).get("llm") or {}).get("confidence_threshold", 0.55))
    lat = [float(r.get("latency_ms") or 0) for r in rows if r.get("latency_ms")]
    status: Dict[str, int] = {}
    conf: List[float] = []
    errs: Dict[str, int] = {}
    for r in rows:
        status[str(r.get("status") or "unknown")] = status.get(str(r.get("status") or "unknown"), 0) + 1
        if r.get("confidence") is not None:
            try:
                conf.append(float(r.get("confidence")))
            except Exception:
                pass
        for e in (r.get("errors") or [])[:1]:
            k = str(e).split(":")[0][:60]
            errs[k] = errs.get(k, 0) + 1
    low = sum(1 for x in conf if x < threshold)
    return {
        "calls": len(rows),
        "status": status,
        "ok_rate": round(status.get("ok", 0) / len(rows) * 100, 1),
        "error_rate": round(status.get("error", 0) / len(rows) * 100, 1),
        "clarify_rate": round(status.get("clarify", 0) / len(rows) * 100, 1),
        "refuse": status.get("refuse", 0),
        "low_confidence_rate": round(low / len(conf) * 100, 1) if conf else 0.0,
        "p50_ms": int(_pct(lat, 0.5)),
        "p95_ms": int(_pct(lat, 0.95)),
        "top_errors": sorted(errs.items(), key=lambda x: -x[1])[:3],
    }


def _autopilot_stats(cfg: Dict[str, Any]) -> Dict[str, Any]:
    rows = _tail_jsonl(_runtime(cfg) / "autopilot_trace.jsonl")
    if not rows:
        return {"runs": 0}
    runs: List[Dict[str, Any]] = []
    cur_steps: List[Dict[str, Any]] = []
    for r in rows:
        if r.get("event") == "finish":
            runs.append({**r, "steps_history": cur_steps})
            cur_steps = []
        elif "action" in r and r.get("step"):
            cur_steps.append(r)
    # trace 里 finish 记录的 history 更可靠
    ok = sum(1 for r in runs if str(r.get("status")) == "ok")
    invalid = sum(1 for r in rows if str(r.get("action")) == "invalid")
    nochange = sum(1 for r in rows if r.get("no_change") and int(r.get("no_change") or 0) >= 2)
    conf = []
    for r in rows:
        if r.get("action_confidence") is not None:
            try:
                conf.append(float(r.get("action_confidence")))
            except Exception:
                pass
    return {
        "runs": len(runs),
        "success_rate": round(ok / len(runs) * 100, 1) if runs else 0.0,
        "invalid_actions": invalid,
        "stuck_markers": nochange,
        "avg_action_confidence": round(statistics.mean(conf) * 100, 1) if conf else 0.0,
    }


def summary(cfg: Dict[str, Any]) -> Dict[str, Any]:
    llm = (cfg or {}).get("llm") or {}
    try:
        from . import agent_review
        agent = agent_review.run_stats(cfg)
    except Exception:
        agent = {"runs": 0}
    return {
        "model": str(llm.get("_profile_label") or llm.get("_profile") or llm.get("model") or ""),
        "endpoint": str(llm.get("base_url") or ""),
        "assistant": _assistant_stats(cfg),
        "autopilot": _autopilot_stats(cfg),
        "agent": agent,
        "feedback": len(_tail_jsonl(_runtime(cfg) / "model_feedback.jsonl", limit=500)),
    }


def report_text(cfg: Dict[str, Any]) -> str:
    s = summary(cfg)
    a = s["assistant"]
    p = s["autopilot"]
    lines = [f"模型：{s['model'] or '未配置'}"]
    if a.get("calls"):
        lines.append(
            f"助手调用 {a['calls']} 次：成功 {a['ok_rate']}% · 出错 {a['error_rate']}% · "
            f"低置信 {a['low_confidence_rate']}% · P50 {a['p50_ms']}ms / P95 {a['p95_ms']}ms"
        )
        if a.get("top_errors"):
            lines.append("主要错误：" + "；".join(f"{k}×{v}" for k, v in a["top_errors"]))
    else:
        lines.append("助手还没有调用记录；先聊一句或跑一个任务，指标才会出现。")
    if p.get("runs"):
        lines.append(
            f"屏幕自动化 {p['runs']} 次：成功 {p['success_rate']}% · 无效动作 {p['invalid_actions']} 次 · "
            f"卡住标记 {p['stuck_markers']} 次 · 平均动作置信度 {p['avg_action_confidence']}%"
        )
    else:
        lines.append("屏幕自动化还没有完整运行记录。")
    ag = s.get("agent") or {}
    if ag.get("runs"):
        lines.append(
            f"任务闭环 {ag['runs']} 次：成功 {ag['success_rate']}% · "
            f"弱成功 {ag['weak_rate']}% · 平均 {ag['avg_steps']} 步"
        )
    lines.append(f"人工纠正样本：{s['feedback']} 条（用“纠正：……”可继续积累）")
    lines.append("建议：低置信 >20% 先把档位调到 B/B16；错误集中在超时就把 3B 换 7B；"
                 "无效动作多就用“纠正：正确步骤是……”补 3 条样本。")
    return "\n".join(lines)
