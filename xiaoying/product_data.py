# -*- coding: utf-8 -*-
"""第三方平台商品数据整理：标准化、去重、筛选、排序、导出。

不负责去 1688/供应商搜品；只处理 FastMoss、TikTok Shop、平台导出 CSV
等第三方来源已经拿到的商品数据。
"""
from __future__ import annotations

import csv
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

FIELDS = [
    "平台", "市场", "商品ID", "标题", "店铺", "类目", "售价下限", "售价上限", "币种",
    "佣金比例", "近7天销量", "近7天GMV", "总销量", "总GMV", "佣金估算",
    "带货达人数", "链接", "图片", "采集时间", "来源",
]

ALIASES = {
    "商品ID": ("商品ID", "商品id", "id", "product_id", "productId", "aweme_id"),
    "标题": ("标题", "商品标题", "title", "product_name", "productName", "name"),
    "店铺": ("店铺", "店铺名", "shop", "shop_name", "seller", "seller_name"),
    "类目": ("类目", "分类", "category", "category_name", "cate"),
    "售价下限": ("售价下限", "价格", "最低价", "price", "price_min", "min_price", "sale_price"),
    "售价上限": ("售价上限", "最高价", "price_max", "max_price"),
    "币种": ("币种", "currency", "currency_code"),
    "佣金比例": ("佣金比例", "佣金率", "commission", "commission_rate", "commissionRate"),
    "近7天销量": ("近7天销量", "7天销量", "近7日销量", "sales_7d", "sold_7d", "day7_units_sold"),
    "近7天GMV": ("近7天GMV", "7天GMV", "近7日GMV", "gmv_7d", "day7_gmv", "gmv7"),
    "总销量": ("总销量", "累计销量", "sales", "total_sales", "total_units_sold"),
    "总GMV": ("总GMV", "累计GMV", "gmv", "total_gmv"),
    "带货达人数": ("带货达人数", "达人数量", "达人数", "creator_count", "creators"),
    "链接": ("链接", "商品链接", "url", "product_url", "link"),
    "图片": ("图片", "主图", "image", "cover", "cover_url"),
}


def _num(v: Any) -> float:
    if v is None or v == "":
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "").replace("￥", "").replace("$", "").replace("RM", "").replace("rm", "")
    mult = 1.0
    if s.endswith("万"):
        mult, s = 10000.0, s[:-1]
    elif s.lower().endswith("k"):
        mult, s = 1000.0, s[:-1]
    elif s.endswith("%"):
        s = s[:-1]
    m = re.search(r"-?[0-9]+(?:\.[0-9]+)?", s)
    try:
        return float(m.group(0)) * mult if m else 0.0
    except Exception:
        return 0.0


def _pick(row: Dict[str, Any], field: str) -> Any:
    for k in ALIASES.get(field, (field,)):
        if k in row and row[k] not in (None, ""):
            return row[k]
    low = {str(k).lower(): v for k, v in row.items()}
    for k in ALIASES.get(field, (field,)):
        v = low.get(str(k).lower())
        if v not in (None, ""):
            return v
    return ""


def _price_range(row: Dict[str, Any]) -> Tuple[float, float]:
    lo = _num(_pick(row, "售价下限"))
    hi = _num(_pick(row, "售价上限")) or lo
    raw = str(_pick(row, "售价下限") or "")
    m = re.findall(r"[0-9]+(?:\.[0-9]+)?", raw.replace(",", ""))
    if len(m) >= 2:
        lo, hi = float(m[0]), float(m[1])
    return lo, hi


def normalize(rows: Iterable[Dict[str, Any]], platform: str = "", market: str = "") -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        title = str(_pick(raw, "标题") or "").strip()
        if not title:
            continue
        lo, hi = _price_range(raw)
        commission = _num(_pick(raw, "佣金比例"))
        if 0 < commission <= 1:
            commission *= 100
        item = {
            "平台": platform or str(raw.get("平台") or raw.get("platform") or ""),
            "市场": market or str(raw.get("市场") or raw.get("region") or ""),
            "商品ID": str(_pick(raw, "商品ID") or ""),
            "标题": title,
            "店铺": str(_pick(raw, "店铺") or ""),
            "类目": str(_pick(raw, "类目") or ""),
            "售价下限": round(lo, 2),
            "售价上限": round(hi, 2),
            "币种": str(_pick(raw, "币种") or ("MYR" if (market or "").upper() == "MY" else "")),
            "佣金比例": round(commission, 2),
            "近7天销量": int(_num(_pick(raw, "近7天销量"))),
            "近7天GMV": round(_num(_pick(raw, "近7天GMV")), 2),
            "总销量": int(_num(_pick(raw, "总销量"))),
            "总GMV": round(_num(_pick(raw, "总GMV")), 2),
            "佣金估算": round(_num(_pick(raw, "近7天GMV")) * commission / 100.0, 2),
            "带货达人数": int(_num(_pick(raw, "带货达人数"))),
            "链接": str(_pick(raw, "链接") or ""),
            "图片": str(_pick(raw, "图片") or ""),
            "采集时间": str(raw.get("采集时间") or now),
            "来源": str(raw.get("来源") or platform or "第三方平台"),
        }
        out.append(item)
    return out


def dedupe(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        key = str(r.get("商品ID") or "").strip()
        if not key:
            key = (str(r.get("标题") or "").strip().lower() + "|" +
                   str(r.get("店铺") or "").strip().lower())
        old = seen.get(key)
        if old is None:
            seen[key] = r
        else:
            # 保留数据更完整/近7天GMV更高的一条
            if (r.get("近7天GMV") or 0) > (old.get("近7天GMV") or 0):
                seen[key] = r
    return list(seen.values())


def filter_rows(rows: List[Dict[str, Any]], keyword: str = "", commission_min: float = 0,
                price_min: float = 0, price_max: float = 0, sales7_min: float = 0,
                gmv7_min: float = 0, category: str = "") -> List[Dict[str, Any]]:
    kw = (keyword or "").strip().lower()
    cat = (category or "").strip().lower()
    out = []
    for r in rows:
        text = (str(r.get("标题") or "") + " " + str(r.get("店铺") or "") + " " +
                str(r.get("类目") or "")).lower()
        if kw and kw not in text:
            continue
        if cat and cat not in str(r.get("类目") or "").lower():
            continue
        if commission_min and float(r.get("佣金比例") or 0) < commission_min:
            continue
        if price_min and float(r.get("售价下限") or 0) < price_min:
            continue
        if price_max and float(r.get("售价下限") or 0) > price_max:
            continue
        if sales7_min and float(r.get("近7天销量") or 0) < sales7_min:
            continue
        if gmv7_min and float(r.get("近7天GMV") or 0) < gmv7_min:
            continue
        out.append(r)
    return out


def summary(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not rows:
        return {"数量": 0}
    cats: Dict[str, int] = {}
    for r in rows:
        c = str(r.get("类目") or "未分类")
        cats[c] = cats.get(c, 0) + 1
    return {
        "数量": len(rows),
        "均价": round(sum(float(r.get("售价下限") or 0) for r in rows) / len(rows), 2),
        "近7天GMV合计": round(sum(float(r.get("近7天GMV") or 0) for r in rows), 2),
        "佣金估算合计": round(sum(float(r.get("佣金估算") or 0) for r in rows), 2),
        "Top类目": sorted(cats.items(), key=lambda x: x[1], reverse=True)[:5],
    }


def export_csv(path: str | Path, rows: List[Dict[str, Any]]) -> str:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return str(p)


def export_json(path: str | Path, rows: List[Dict[str, Any]], meta: Dict[str, Any] | None = None) -> str:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"meta": meta or {}, "products": rows},
                            ensure_ascii=False, indent=2), encoding="utf-8")
    return str(p)
