# -*- coding: utf-8 -*-
"""用真实业务结果校准选品 AI 分。

规则分只代表“字段看起来行不行”，不代表“这个品真的能赚钱”。
这里把用户回填的出单、利润、退货等结果变成标签，用一个小逻辑回归
学习“哪些字段组合更可能赚钱”，再把结果概率按样本量加权混回规则分。

设计原则：
- 样本不足不硬训：至少 20 条、成功/失败各 6 条；
- 样本越少，模型权重越低，避免 20 条数据把整个榜单带偏；
- 只输出分数和说明，不训练大模型、不上传任何业务数据；
- 模型文件按平台分开，FastMoss 和郑和互不污染。
"""
from __future__ import annotations

import json
import math
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .config import ROOT

OUTPUT_DIR = ROOT / "runtime" / "selection"
DB_PATH = OUTPUT_DIR / "selection_store.db"

FEATURE_NAMES = [
    "近7天销量(log)",
    "近7天销售额(log)",
    "佣金比例",
    "售价",
    "关联达人(log)",
    "商品卡+视频占比",
    "达人分销占比",
    "广告流量占比",
    "数据完整度",
]
MIN_SAMPLES = 20
MIN_PER_CLASS = 6
_MAX_MODEL_WEIGHT = 0.40


class CalibrationError(Exception):
    """样本不够或结果表不可读时抛出，UI 直接展示原因。"""


def _num(value: Any) -> float:
    try:
        if isinstance(value, (int, float)):
            return float(value)
        text = str(value or "").replace(",", "").replace("\u00a0", "").strip()
        if not text or text in ("--", "-", "—", "N/A", "n/a"):
            return 0.0
        return float(text)
    except Exception:
        return 0.0


def _platform_key(platform: str) -> str:
    text = str(platform or "").strip().lower()
    if "zhenghe" in text or "郑和" in text:
        return "zhenghe"
    return "fastmoss"


def feature_vector(row: Dict[str, Any]) -> List[float]:
    """抽取与真实出单最相关的 9 个特征；缺失值记 0，不做猜测。"""
    sales7 = max(0.0, _num(row.get("近7天销量")))
    gmv7 = max(0.0, _num(row.get("近7天销售额")))
    commission = max(0.0, _num(row.get("佣金比例")))
    price = max(0.0, _num(row.get("售价下限")))
    creators = max(0.0, _num(row.get("关联达人")))
    card_video = max(0.0, _num(row.get("商品卡占比")) + _num(row.get("视频占比")))
    creator_dist = max(0.0, _num(row.get("达人分销占比")))
    ad = max(0.0, _num(row.get("广告流量占比")))
    completeness = max(0.0, _num(row.get("数据完整度")))
    return [
        round(math.log1p(sales7), 4),
        round(math.log1p(gmv7), 4),
        round(commission, 4),
        round(price, 4),
        round(math.log1p(creators), 4),
        round(card_video / 100.0, 4),
        round(creator_dist / 100.0, 4),
        round(ad / 100.0, 4),
        round(completeness / 100.0, 4),
    ]


def label_success(label: str, profit: Optional[float] = None) -> int:
    """把人工结果转成 0/1 标签。

    有实际利润时以利润为准；没有利润时按结果标签判断。
    “一般”不算成功，避免把平庸结果喂成正样本。
    """
    text = str(label or "").strip()
    if text in ("亏损", "放弃", "差", "失败"):
        return 0
    if profit is not None:
        try:
            return 1 if float(profit) > 0 else 0
        except Exception:
            pass
    if text in ("值得跟", "出单好", "好", "成功", "盈利"):
        return 1
    return 0


def _model_path(platform: str) -> Path:
    return OUTPUT_DIR / f"calibration_{_platform_key(platform)}.json"


_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def _load_model(platform: str) -> Optional[Dict[str, Any]]:
    path = _model_path(platform)
    try:
        mtime = path.stat().st_mtime
    except Exception:
        return None
    cached = _CACHE.get(str(path))
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        model = json.loads(path.read_text(encoding="utf-8"))
        _CACHE[str(path)] = (mtime, model)
        return model
    except Exception:
        return None


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ex = math.exp(z)
    return ex / (1.0 + ex)


def _auc(y: Sequence[int], p: Sequence[float]) -> float:
    pos = [p[i] for i, v in enumerate(y) if v == 1]
    neg = [p[i] for i, v in enumerate(y) if v == 0]
    if not pos or not neg:
        return 0.0
    total = 0.0
    for a in pos:
        for b in neg:
            if a > b:
                total += 1.0
            elif a == b:
                total += 0.5
    return total / (len(pos) * len(neg))


def _read_outcomes(platform: str) -> List[Dict[str, Any]]:
    if not DB_PATH.exists():
        raise CalibrationError("还没有选品结果库；先跑一轮选品，再回填真实结果。")
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        key = _platform_key(platform)
        rows = conn.execute(
            "SELECT * FROM outcomes WHERE platform=? AND feature_json<>'' "
            "ORDER BY updated_at ASC",
            (key,),
        ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.OperationalError as exc:
        raise CalibrationError("结果表还没初始化；先打开选品页并回填一条结果。") from exc
    finally:
        conn.close()


def train(platform: str) -> Dict[str, Any]:
    """训练平台级结果校准模型，返回可直接展示的报告。"""
    rows = _read_outcomes(platform)
    samples: List[Tuple[List[float], int]] = []
    skipped = 0
    for r in rows:
        try:
            feature = json.loads(r.get("feature_json") or "[]")
            if not isinstance(feature, list) or len(feature) != len(FEATURE_NAMES):
                skipped += 1
                continue
            x = [float(v or 0.0) for v in feature]
            y = 1 if int(r.get("success") or 0) else 0
            samples.append((x, y))
        except Exception:
            skipped += 1
    n = len(samples)
    pos = sum(1 for _, y in samples if y == 1)
    neg = n - pos
    if n < MIN_SAMPLES:
        raise CalibrationError(f"有效结果只有 {n} 条，至少需要 {MIN_SAMPLES} 条再校准。")
    if pos < MIN_PER_CLASS or neg < MIN_PER_CLASS:
        raise CalibrationError(
            f"成功 {pos} 条、失败 {neg} 条；成功和失败各至少 {MIN_PER_CLASS} 条，"
            "否则模型只会学成一边倒。"
        )

    d = len(FEATURE_NAMES)
    mean = [sum(s[0][j] for s in samples) / n for j in range(d)]
    std = []
    for j in range(d):
        var = sum((s[0][j] - mean[j]) ** 2 for s in samples) / n
        std.append(math.sqrt(var) or 1.0)
    xs = [[(s[0][j] - mean[j]) / std[j] for j in range(d)] for s in samples]
    ys = [s[1] for s in samples]

    weights = [0.0] * d
    bias = math.log((pos + 1.0) / (neg + 1.0))
    lr = 0.06
    l2 = 0.60
    for _ in range(1400):
        grad_w = [0.0] * d
        grad_b = 0.0
        for x, y in zip(xs, ys):
            p = _sigmoid(bias + sum(weights[j] * x[j] for j in range(d)))
            diff = p - y
            grad_b += diff
            for j in range(d):
                grad_w[j] += diff * x[j]
        bias -= lr * grad_b / n
        for j in range(d):
            weights[j] -= lr * (grad_w[j] / n + l2 * weights[j])

    probs = [_sigmoid(bias + sum(weights[j] * x[j] for j in range(d)))
             for x in xs]
    preds = [1 if p >= 0.5 else 0 for p in probs]
    accuracy = sum(1 for p, y in zip(preds, ys) if p == y) / n
    auc = _auc(ys, probs)
    model_weight = round(min(_MAX_MODEL_WEIGHT,
                             0.05 + 0.35 * min(1.0, n / 80.0)), 3)

    model = {
        "version": 1,
        "platform": _platform_key(platform),
        "trained_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "n": n,
        "pos": pos,
        "neg": neg,
        "auc": round(auc, 3),
        "accuracy": round(accuracy, 3),
        "model_weight": model_weight,
        "rule_weight": round(1.0 - model_weight, 3),
        "mean": [round(v, 6) for v in mean],
        "std": [round(v, 6) for v in std],
        "weights": [round(v, 6) for v in weights],
        "bias": round(bias, 6),
        "feature_names": FEATURE_NAMES,
    }
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    _model_path(platform).write_text(
        json.dumps(model, ensure_ascii=False, indent=1), encoding="utf-8")
    _CACHE.pop(str(_model_path(platform)), None)

    top = sorted(
        ((FEATURE_NAMES[j], weights[j]) for j in range(d)),
        key=lambda kv: abs(kv[1]), reverse=True,
    )[:5]
    return {
        "ok": True,
        "platform": _platform_key(platform),
        "n": n,
        "pos": pos,
        "neg": neg,
        "skipped": skipped,
        "auc": round(auc, 3),
        "accuracy": round(accuracy, 3),
        "model_weight": model_weight,
        "rule_weight": round(1.0 - model_weight, 3),
        "top_features": [{"name": k, "weight": round(v, 3)} for k, v in top],
        "model_path": str(_model_path(platform)),
    }


def apply_calibration(row: Dict[str, Any], rule_score: float) -> Dict[str, Any]:
    """把规则分和结果模型概率混合；没有模型或特征不足时原样返回规则分。"""
    rule = round(max(0.0, min(100.0, float(rule_score or 0.0))), 1)
    model = _load_model(str(row.get("平台") or "fastmoss"))
    if not model:
        return {
            "score": rule,
            "rule_score": rule,
            "model_score": None,
            "applied": False,
            "note": "未校准（规则分）",
        }
    try:
        x = feature_vector(row)
        if not any(abs(v) > 1e-9 for v in x):
            return {
                "score": rule,
                "rule_score": rule,
                "model_score": None,
                "applied": False,
                "note": "特征不足（规则分）",
            }
        mean = model["mean"]
        std = model["std"]
        weights = model["weights"]
        z = float(model.get("bias") or 0.0)
        for j in range(len(weights)):
            z += float(weights[j]) * ((x[j] - float(mean[j])) / (float(std[j]) or 1.0))
        p = _sigmoid(z)
        model_score = round(p * 100.0, 1)
        mw = float(model.get("model_weight") or 0.0)
        final = round(max(0.0, min(95.0, rule * (1.0 - mw) + model_score * mw)), 1)
        return {
            "score": final,
            "rule_score": rule,
            "model_score": model_score,
            "applied": True,
            "note": "结果校准 {:.0f}%（{}条，AUC {:.2f}）".format(
                mw * 100.0, int(model.get("n") or 0), float(model.get("auc") or 0.0)),
        }
    except Exception:
        return {
            "score": rule,
            "rule_score": rule,
            "model_score": None,
            "applied": False,
            "note": "校准读取失败（规则分）",
        }


def model_info(platform: str) -> Dict[str, Any]:
    model = _load_model(platform)
    if not model:
        return {"exists": False}
    return {
        "exists": True,
        "n": int(model.get("n") or 0),
        "pos": int(model.get("pos") or 0),
        "neg": int(model.get("neg") or 0),
        "auc": float(model.get("auc") or 0.0),
        "accuracy": float(model.get("accuracy") or 0.0),
        "model_weight": float(model.get("model_weight") or 0.0),
        "trained_at": str(model.get("trained_at") or ""),
    }
