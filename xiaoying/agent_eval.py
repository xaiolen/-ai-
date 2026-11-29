# -*- coding: utf-8 -*-
"""任务回放评测集（P1-2 增强）。

在规则归因（agent_review）之上，补一层「样本回放」视角：
1. 每条样本记录：指令、页面观察（OCR/摘要文本）、期望动作类型、期望目标关键词、
   期望归因；离线即可用规则比对，不依赖截图与真实模型。
2. 内置一组种子样本（SAMPLE_CASES），自检逐条断言，防止后续改动回退。
3. 实机闭环结束可把本次指令/观察/实际动作/结局存为待标注候选（reviewed=false），
   人工补全期望动作后即进入回归基准；样本落 runtime/eval_cases.jsonl，只在本机。

纯规则 + 本地 JSONL，不上传、不训练权重。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

MAX_LINES = 5000


# 内置种子样本：expect_action 为可接受动作类型集合；expect_target 为目标需包含的关键词。
# sample_decision 是一条“标准正确决策”，供离线自检比对；真实回放时替换为模型实际决策。
SAMPLE_CASES: List[Dict[str, Any]] = [
    {
        "id": "seed_click_save",
        "instruction": "点一下保存按钮",
        "observation": "页面顶部右侧有「保存」按钮",
        "expect_action": ["click", "double_click"],
        "expect_target": ["保存"],
        "expect_verdict": "",
        "sample_decision": {"action": "click", "target_text": "保存", "result": ""},
    },
    {
        "id": "seed_type_keyword",
        "instruction": "在搜索框输入车载支架",
        "observation": "顶部有搜索输入框，占位文字「搜索商品」",
        "expect_action": ["type"],
        "expect_target": [],
        "expect_verdict": "",
        "sample_decision": {"action": "type", "target_text": "搜索框", "result": ""},
    },
    {
        "id": "seed_extract_done",
        "instruction": "整理前5名商品：车载支架 RM12.90、充电器 RM8.00",
        "observation": "榜单已列出 5 行商品名与价格",
        "expect_action": ["done"],
        "expect_target": [],
        "expect_verdict": "ok",
        "sample_decision": {"action": "done", "target_text": "",
                            "result": "车载支架 RM12.90；充电器 RM8.00"},
    },
    {
        "id": "seed_weak_ok",
        "instruction": "看看这个商品怎么样",
        "observation": "商品详情页已打开",
        "expect_action": ["done", "ask"],
        "expect_target": [],
        "expect_verdict": "weak_ok",
        "sample_decision": {"action": "done", "target_text": "", "result": "已完成"},
    },
]


def _root(cfg: Dict[str, Any] | None) -> Path:
    root = (cfg or {}).get("_root") if isinstance(cfg, dict) else None
    if root:
        return Path(root)
    return Path(__file__).resolve().parent.parent


def _cases_path(cfg: Dict[str, Any] | None) -> Path:
    return _root(cfg) / "runtime" / "eval_cases.jsonl"


def _norm(text: Any) -> str:
    return str(text or "").strip().lower()


def load_cases(cfg: Dict[str, Any] | None = None) -> List[Dict[str, Any]]:
    """合并内置种子与 jsonl 样本；同 id 时 jsonl 覆盖种子。"""
    out: Dict[str, Dict[str, Any]] = {c["id"]: dict(c) for c in SAMPLE_CASES}
    p = _cases_path(cfg)
    if p.exists():
        try:
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if isinstance(obj, dict) and obj.get("id"):
                    out[str(obj["id"])] = obj
        except Exception:
            pass
    return list(out.values())


def save_candidate(cfg: Dict[str, Any] | None, instruction: str, observation: str = "",
                   action: str = "", target_text: str = "", result: str = "",
                   verdict: str = "", note: str = "") -> Dict[str, Any]:
    """闭环结束记录一条待标注候选；reviewed=false，需人工补期望动作后纳入回归。"""
    rec: Dict[str, Any] = {
        "id": "cand_" + time.strftime("%Y%m%d%H%M%S") + "_" + str(len(load_cases(cfg))),
        "instruction": str(instruction or "")[:120],
        "observation": str(observation or "")[:300],
        "actual_action": str(action or ""),
        "actual_target": str(target_text or ""),
        "actual_result": str(result or "")[:200],
        "verdict": str(verdict or ""),
        "expect_action": [],
        "expect_target": [],
        "expect_verdict": "",
        "reviewed": False,
        "note": str(note or "")[:120],
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        p = _cases_path(cfg)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return {"ok": True, "id": rec["id"]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def judge_case(case: Dict[str, Any], decision: Dict[str, Any]) -> Dict[str, Any]:
    """把一条决策与样本期望比对，纯规则。

    decision: {"action": str, "target_text": str, "result": str, "verdict": str}
    """
    action = _norm(decision.get("action"))
    target = _norm(decision.get("target_text"))
    expect_actions = [_norm(a) for a in (case.get("expect_action") or []) if str(a).strip()]
    expect_targets = [_norm(t) for t in (case.get("expect_target") or []) if str(t).strip()]

    action_hit = (not expect_actions) or (action in expect_actions)
    target_hit = True
    if expect_targets:
        target_hit = any(t in target for t in expect_targets) if target else False

    verdict_hit = True
    expect_verdict = str(case.get("expect_verdict") or "").strip()
    if expect_verdict:
        decision_verdict = _norm(decision.get("verdict"))
        if not decision_verdict:
            # 决策未带归因时，按结果文本推断 ok / weak_ok。
            from . import agent_review
            decision_verdict = _norm(agent_review.review("ok", str(decision.get("result") or ""))["verdict"])
        verdict_hit = decision_verdict == _norm(expect_verdict)

    score = round(
        (1.0 if action_hit else 0.0) * 0.5
        + (1.0 if target_hit else 0.0) * 0.3
        + (1.0 if verdict_hit else 0.0) * 0.2, 2)
    return {
        "id": case.get("id"),
        "action_hit": action_hit,
        "target_hit": target_hit,
        "verdict_hit": verdict_hit,
        "score": score,
        "passed": action_hit and target_hit and verdict_hit,
    }


def run_replay(cases: Optional[List[Dict[str, Any]]] = None,
               decisions: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """跑离线回放。

    :param cases: 样本清单；缺省取内置+jsonl。
    :param decisions: {case_id: decision}；缺省用样本自带 sample_decision 自检。
    """
    cases = cases if cases is not None else load_cases()
    decisions = decisions or {}
    rows: List[Dict[str, Any]] = []
    passed = 0
    for c in cases:
        cid = str(c.get("id") or "")
        dec = decisions.get(cid) or c.get("sample_decision") or {}
        r = judge_case(c, dec)
        rows.append(r)
        if r["passed"]:
            passed += 1
    n = len(rows)
    return {
        "cases": n,
        "passed": passed,
        "pass_rate": round(100 * passed / n, 1) if n else 0.0,
        "rows": rows,
    }
