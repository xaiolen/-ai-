# -*- coding: utf-8 -*-
"""任务级反思自评与运行指标（P1-2）。

在模型体检（model_eval）之上补一层「任务闭环」视角：
1. 每次任务结束自动归因：成功 / 弱成功（只有客套话没实质产出）/ 待确认 /
   卡住 / 超步数 / 决策出错 / 被停止；
2. 落盘 runtime/agent_runs.jsonl，供成功率、归因分布、平均步数统计；
3. 内置一组纯规则回归用例（EVAL_CASES），自检时可直接断言，衡量改动有没有回退。

不训练权重、不上传；纯规则 + 本地 JSONL。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

MAX_LINES = 20000

# 视为「空话/客套」的结果，去掉这些后仍几乎没内容，就判弱成功
_EMPTY_PAT = re.compile(r"(已完成|完成|好的|可以|嗯|收到|明白|任务执行完成|结束|ok|done|success)", re.I)

ASK_VERDICT = "fail_ask"
STALL_VERDICT = "fail_stall"
MAX_VERDICT = "fail_max_steps"
ERROR_VERDICT = "fail_error"
STOPPED_VERDICT = "stopped"
OK_VERDICT = "ok"
WEAK_OK_VERDICT = "weak_ok"

_STATUS_TO_VERDICT: Dict[str, str] = {
    "ok": OK_VERDICT,
    "ask": ASK_VERDICT,
    "stopped": STOPPED_VERDICT,
    "stall": STALL_VERDICT,
    "max_steps": MAX_VERDICT,
    "error": ERROR_VERDICT,
    "refuse": ERROR_VERDICT,
}


def _root(cfg: Dict[str, Any] | None) -> Path:
    root = (cfg or {}).get("_root") if isinstance(cfg, dict) else None
    if root:
        return Path(root)
    return Path(__file__).resolve().parent.parent


def _runtime(cfg: Dict[str, Any] | None) -> Path:
    p = _root(cfg) / "runtime"
    p.mkdir(parents=True, exist_ok=True)
    return p


def is_empty_result(result: str) -> bool:
    """判断任务产出是否只有客套话、没有实质内容。"""
    t = str(result or "").strip()
    if not t:
        return True
    stripped = _EMPTY_PAT.sub("", t).strip(" ，。.!！?？、:：")
    return len(stripped) < 4


def review(status: str, result: str = "", message: str = "") -> Dict[str, Any]:
    """把闭环出口状态归一成自评结论。纯函数，不落盘。"""
    st = str(status or "error").strip().lower()
    verdict = _STATUS_TO_VERDICT.get(st, ERROR_VERDICT)
    weak = False
    if verdict == OK_VERDICT and is_empty_result(result):
        verdict = WEAK_OK_VERDICT
        weak = True
    return {
        "status": st,
        "verdict": verdict,
        "weak": weak,
        "reason": str(message or "")[:200],
        "has_output": not is_empty_result(result),
    }


def record_run(cfg: Dict[str, Any] | None, instruction: str, status: str,
               result: str = "", message: str = "", steps: int = 0,
               elapsed_ms: int = 0, caller: str = "cua") -> Dict[str, Any]:
    """记录一次任务闭环结果到本地 JSONL。"""
    r = review(status, result, message)
    rec: Dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "caller": str(caller or "cua"),
        "instruction": str(instruction or "")[:120],
        "status": r["status"],
        "verdict": r["verdict"],
        "weak": r["weak"],
        "steps": int(steps or 0),
        "elapsed_ms": int(elapsed_ms or 0),
        "reason": r["reason"],
    }
    try:
        path = _runtime(cfg) / "agent_runs.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return {"ok": True, "record": rec}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _tail(path: Path, limit: int = MAX_LINES) -> List[Dict[str, Any]]:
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


def run_stats(cfg: Dict[str, Any] | None) -> Dict[str, Any]:
    rows = _tail(_runtime(cfg) / "agent_runs.jsonl")
    if not rows:
        return {"runs": 0}
    verdicts: Dict[str, int] = {}
    steps: List[int] = []
    ok = 0
    weak = 0
    for r in rows:
        v = str(r.get("verdict") or "unknown")
        verdicts[v] = verdicts.get(v, 0) + 1
        if v in (OK_VERDICT, WEAK_OK_VERDICT):
            ok += 1
        if v == WEAK_OK_VERDICT:
            weak += 1
        if r.get("steps"):
            steps.append(int(r["steps"]))
    n = len(rows)
    return {
        "runs": n,
        "success_rate": round(ok / n * 100, 1),
        "weak_rate": round(weak / n * 100, 1),
        "avg_steps": round(sum(steps) / len(steps), 1) if steps else 0,
        "verdicts": verdicts,
    }


# ------------------------------------------------------------ 回归评测集
# 纯规则用例：指令 → 期望自评/路由相关判定。自检逐条断言，防止后续改动回退。
EVAL_CASES: List[Dict[str, Any]] = [
    {"instruction": "点一下保存按钮", "expect_empty_result": False},
    {"instruction": "", "expect_empty_result": True},
    {"instruction": "已完成", "expect_empty_result": True},
    {"instruction": "记录前5名商品：车载支架 RM12.90、充电器 RM8.00", "expect_empty_result": False},
]


def eval_cases() -> List[Dict[str, Any]]:
    """返回评测集副本，便于外部跑断言。"""
    return [dict(c) for c in EVAL_CASES]
