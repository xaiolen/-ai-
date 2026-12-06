"""店铺画像 → 选品约束（真实数据驱动，缺数据就明说不约束）。

这个模块存在的理由：选品只回答「什么好卖」，不回答「我这个店能不能卖」。
店铺的真实客单价、转化率、国家就是最硬的约束——一个客单价 ¥220 的店去推
¥19 的品，榜单再热也吃不下。

取数原则：
* 只读 ``shop_ingest`` 里由店铺后台抓回来的真实行；
* 库里没有就不返回建议值，``ok=False`` 让选品按原配置跑，绝不拿示例客单价推算；
* 比率类（转化率、客单价）优先用后台原值，没有才用「分子/分母」重算；
* 币种对不上就不做价格适配判断，宁可少一个分数，也不拿 MYR 的客单价去比 USD 的售价。
"""
from typing import Any, Dict, List, Optional
import math

from . import shop_ingest

# 价格带系数：以真实客单价为中心，向下 0.55 折、向上 2.2 倍
_BAND_LO_K = 0.55
_BAND_HI_K = 2.2
# 明显不属于这个店的品：低于 0.3 倍客单价或高于 3 倍，严格模式下直接跳过
_STRICT_LO_K = 0.3
_STRICT_HI_K = 3.0


def _num(v: Any) -> float:
    try:
        f = float(v)
        return f if f == f else 0.0
    except Exception:
        return 0.0


# 符号与 ISO 码是同一个币种的两种写法，比较前先归一，否则会把 RM 与 MYR 当成两种钱
_CUR_ALIAS = {
    "RM": "MYR", "MYR": "MYR", "฿": "THB", "THB": "THB", "¥": "CNY", "CNY": "CNY",
    "RMB": "CNY", "元": "CNY", "$": "USD", "USD": "USD", "US$": "USD",
    "₫": "VND", "VND": "VND", "₱": "PHP", "PHP": "PHP", "RP": "IDR", "IDR": "IDR",
    "S$": "SGD", "SGD": "SGD", "R$": "BRL", "BRL": "BRL", "£": "GBP", "GBP": "GBP",
    "€": "EUR", "EUR": "EUR", "₩": "KRW", "KRW": "KRW", "NT$": "TWD", "TWD": "TWD",
}


def _norm_cur(cur: Any) -> str:
    c = str(cur or "").strip().upper()
    return _CUR_ALIAS.get(c, c)


def _metric(bucket: Dict[str, Any], name: str) -> float:
    m = (bucket.get("metrics") or {}).get(name) or {}
    return _num(m.get("v"))


def profile(platform: str = "", country: str = "", shop: str = "") -> Dict[str, Any]:
    """返回店铺画像：客单价、转化率、GMV、推算价格带、数据时点。"""
    try:
        st = shop_ingest.state(platform=platform, country=country)
    except Exception:
        return {"ok": False, "why": "state_error"}
    buckets = list((st.get("data") or {}).values())
    if shop:
        hit = [b for b in buckets if str(b.get("shop") or "") == shop]
        if hit:
            buckets = hit
    if not buckets:
        return {"ok": False, "why": "no_shop_data"}

    # 多店时优先取「指标最全、口径是 today」的那家，避免拿半个店算价格带
    def rank(b: Dict[str, Any]) -> tuple:
        return (b.get("scope") == "today", len(b.get("metrics") or {}))

    b = sorted(buckets, key=rank, reverse=True)[0]
    metrics = b.get("metrics") or {}
    gmv = _metric(b, "gmv")
    orders = _metric(b, "orders")
    visitors = _metric(b, "visitors")
    aov = _metric(b, "aov")
    if aov <= 0 and gmv > 0 and orders > 0:
        aov = gmv / orders
    cvr = _metric(b, "cvr")
    if cvr <= 0 and orders > 0 and visitors > 0:
        cvr = orders / visitors * 100.0

    cur = ""
    for name in ("gmv", "aov"):
        m = metrics.get(name) or {}
        if m.get("cur"):
            cur = str(m["cur"])
            break

    lo = hi = 0.0
    if aov > 0:
        lo = round(aov * _BAND_LO_K, 2)
        hi = round(aov * _BAND_HI_K, 2)

    at = ""
    for m in metrics.values():
        t = str((m or {}).get("at") or "")
        if t and t > at:
            at = t

    tr = {}
    try:
        tr = shop_ingest.trend(platform=b.get("platform") or "", shop=b.get("shop") or "",
                               country=b.get("country") or "", metric="gmv", days=14)
    except Exception:
        tr = {}

    return {"ok": aov > 0, "why": "" if aov > 0 else "no_aov",
            "platform": b.get("platform") or "", "shop": b.get("shop") or "",
            "country": b.get("country") or "", "scope": b.get("scope") or "",
            "currency": cur, "gmv": gmv, "orders": orders, "visitors": visitors,
            "aov": round(aov, 2) if aov else 0.0, "cvr": round(cvr, 2) if cvr else 0.0,
            "price_min": lo, "price_max": hi, "at": at,
            "trend": tr if tr.get("ok") else {"ok": False}}


def apply_to_cfg(prof: Dict[str, Any], cfg: Dict[str, Any]) -> Dict[str, Any]:
    """把画像折算成选品配置：只补空缺，不覆盖用户显式填的价格带。

    只往 price_min / price_max 两个既有字段里写，不塞自定义键，
    免得配置被回写时多出没人认识的字段。
    """
    if not prof or not prof.get("ok"):
        return cfg
    out = dict(cfg or {})
    if not str(out.get("price_min") or "").strip() and prof.get("price_min"):
        out["price_min"] = prof["price_min"]
    if not str(out.get("price_max") or "").strip() and prof.get("price_max"):
        out["price_max"] = prof["price_max"]
    return out


def _row_price(row: Dict[str, Any]) -> float:
    for k in ("价格", "售价"):
        v = _num(row.get(k))
        if v > 0:
            return v
    lo = _num(row.get("售价下限"))
    hi = _num(row.get("售价上限"))
    if lo > 0 and hi > 0:
        return (lo + hi) / 2.0
    return lo or hi


def _row_currency(row: Dict[str, Any]) -> str:
    for k in ("币种", "货币", "currency"):
        v = str(row.get(k) or "").strip()
        if v:
            return v
    return ""


def fit(prof: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    """给一行选品结果打「店铺适配」分（0-100）；算不出就返回空，不硬凑。"""
    if not prof or not prof.get("ok") or prof.get("aov", 0) <= 0:
        return {}
    price = _row_price(row)
    if price <= 0:
        return {}
    cur_prof = _norm_cur(prof.get("currency"))
    cur_row = _norm_cur(_row_currency(row))
    if cur_prof and cur_row and cur_prof != cur_row:
        return {"店铺适配说明": "币种不一致（店铺 %s / 选品 %s），未做价格适配判断"
                               % (cur_prof, cur_row)}
    ratio = price / float(prof["aov"])
    score = 100.0 * math.exp(-((math.log(ratio) / 0.62) ** 2))
    score = round(max(0.0, min(100.0, score)), 1)
    if 0.75 <= ratio <= 1.35:
        note = "与店铺客单价基本持平（%.0f%%）" % (ratio * 100)
    elif ratio < 0.75:
        note = "只有店铺客单价的 %.0f%%" % (ratio * 100)
    else:
        note = "是店铺客单价的 %.1f 倍" % ratio
    return {"店铺适配": score, "店铺适配说明": note}


def out_of_band(prof: Dict[str, Any], row: Dict[str, Any]) -> Optional[bool]:
    """严格模式下判断这一行是否离店铺价格带太远；判断不了返回 None。"""
    if not prof or not prof.get("ok") or prof.get("aov", 0) <= 0:
        return None
    price = _row_price(row)
    if price <= 0:
        return None
    cur_prof = _norm_cur(prof.get("currency"))
    cur_row = _norm_cur(_row_currency(row))
    if cur_prof and cur_row and cur_prof != cur_row:
        return None
    aov = float(prof["aov"])
    return price < aov * _STRICT_LO_K or price > aov * _STRICT_HI_K


def describe(prof: Dict[str, Any]) -> str:
    """给日志/界面用的一句话画像；缺数据时如实说明。"""
    if not prof or not prof.get("ok"):
        why = (prof or {}).get("why") or "no_shop_data"
        if why == "no_shop_data":
            return "店铺画像：库里还没有真实店铺数据，选品暂不加店铺约束"
        return "店铺画像：真实客单价取不到（%s），选品不加价格约束" % why
    cur = prof.get("currency") or ""
    s = "店铺画像：%s%s 客单价 %s%.2f，价格带 %s%.2f–%.2f，转化率 %.2f%%（口径 %s）" % (
        (prof.get("shop") or "未命名店铺") + " · ",
        (prof.get("country") or ""),
        cur, prof.get("aov") or 0, cur,
        prof.get("price_min") or 0, prof.get("price_max") or 0,
        prof.get("cvr") or 0, prof.get("scope") or "unknown")
    tr = prof.get("trend") or {}
    if tr.get("ok") and tr.get("change_pct") is not None:
        s += "；近 %d 天 GMV 变化 %+.1f%%" % (tr.get("points") or 0, tr["change_pct"])
    elif tr and not tr.get("ok"):
        s += "；趋势只有 %d 天数据（需两天以上才判涨跌）" % (tr.get("points") or 0)
    return s