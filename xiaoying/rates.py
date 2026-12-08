# -*- coding: utf-8 -*-
"""联网汇率与平台费率（按天刷新，取不到就明确标注，不臆造）。

口径约定（和项目里利润模型一致）：
- 汇率 fx_cny_per_local：**1 本币 = ? CNY**（1 MYR = 1.60 CNY 这种方向）
- 费率全部是小数：0.06 = 6%

数据来源与降级顺序：
1. 当日缓存（runtime/rates/*.json），未过期直接用；
2. 联网刷新：汇率走 open.er-api.com，失败换 frankfurter.app（都是免 key 的公开源）；
3. 网络失败 → 用过期缓存，标 stale=True；
4. 连缓存都没有 → 用内置离线表，标 source="内置离线表"。

费率（佣金/支付/提现/进口税/关税）没有免 key 的公开 API：
- 默认给一张内置参考表（带 as_of 与 source，明确标注“需按后台核校”）；
- 若配置了 profit.fee_feed_url，每天从这里拉一次最新表，覆盖内置值；
- 拉取失败保留上一次成功的值，不把费率改回默认，避免利润口径突然漂移。

本模块只读网络、只写 runtime 缓存，**不碰 config.json**（用户手填值仍是最高优先级）。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

FX_TTL_HOURS = 12
FEE_TTL_HOURS = 24

_LOCK = threading.Lock()
_UA = "XiaoyingAI-rates/1.0 (+https://github.com/xaiolen/-ai-)"

# 国家名 → ISO 代码（和 markets.py 的中文名对齐，这里做包含匹配）
COUNTRY_CODE: Dict[str, str] = {
    "马来西亚": "MY", "泰国": "TH", "印尼": "ID", "印度尼西亚": "ID",
    "菲律宾": "PH", "越南": "VN", "新加坡": "SG", "美国": "US",
    "英国": "GB", "巴西": "BR", "墨西哥": "MX", "沙特": "SA",
    "日本": "JP", "韩国": "KR", "台湾": "TW", "德国": "DE",
    "法国": "FR", "西班牙": "ES", "意大利": "IT", "阿联酋": "AE",
}

CODE_CURRENCY: Dict[str, str] = {
    "MY": "MYR", "TH": "THB", "ID": "IDR", "PH": "PHP", "VN": "VND",
    "SG": "SGD", "US": "USD", "GB": "GBP", "BR": "BRL", "MX": "MXN",
    "SA": "SAR", "JP": "JPY", "KR": "KRW", "TW": "TWD", "DE": "EUR",
    "FR": "EUR", "ES": "EUR", "IT": "EUR", "AE": "AED", "CN": "CNY",
}

# 内置参考表：平台佣金 / 支付通道 / 提现 / 进口环节税 / 关税。
# 这些是“参考默认值”，写清了来源是内置表；真实费率请用 profit.fee_feed_url 覆盖，
# 或在 config 里把 profit.rate_source 设成 manual 后手填。
# 关于 tax_rate：东南亚各国 VAT/SST 通常已含在零售价里，不是卖家再从营收里被扣一刀，
# 所以内置值一律 0；只有你真的拿到「平台账单上单独扣的税」再通过 fee_feed_url 填，
# 否则按 10% 营收扣会把本来能做的品直接算成亏钱（这是口径错误，不是保守）。
DEFAULT_FEES: Dict[Tuple[str, str], Dict[str, Any]] = {
    ("tiktok", "MY"): {"platform_rate": 0.06, "payment_rate": 0.02, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
    ("tiktok", "TH"): {"platform_rate": 0.05, "payment_rate": 0.02, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
    ("tiktok", "ID"): {"platform_rate": 0.065, "payment_rate": 0.02, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
    ("tiktok", "PH"): {"platform_rate": 0.05, "payment_rate": 0.02, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
    ("tiktok", "VN"): {"platform_rate": 0.05, "payment_rate": 0.02, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
    ("tiktok", "SG"): {"platform_rate": 0.06, "payment_rate": 0.02, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
    ("tiktok", "US"): {"platform_rate": 0.06, "payment_rate": 0.029, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
    ("tiktok", "GB"): {"platform_rate": 0.09, "payment_rate": 0.02, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
    ("shopee", "MY"): {"platform_rate": 0.055, "payment_rate": 0.02, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
    ("shopee", "TH"): {"platform_rate": 0.055, "payment_rate": 0.02, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
    ("shopee", "ID"): {"platform_rate": 0.065, "payment_rate": 0.02, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
    ("shopee", "PH"): {"platform_rate": 0.055, "payment_rate": 0.02, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
    ("shopee", "VN"): {"platform_rate": 0.055, "payment_rate": 0.02, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
    ("shopee", "SG"): {"platform_rate": 0.055, "payment_rate": 0.02, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
    ("shopee", "BR"): {"platform_rate": 0.14, "payment_rate": 0.02, "withdraw_rate": 0.01,
                       "tax_rate": 0.0, "duty_rate": 0.0},
}
DEFAULT_FEE_AS_OF = "2026-01-01"
DEFAULT_FEE_SOURCE = "内置参考表（需按平台后台核校）"

# 离线汇率兜底（只在网络与缓存都失败时用），方向同上：1 本币 = ? CNY
OFFLINE_FX: Dict[str, float] = {
    "MYR": 1.60, "THB": 0.21, "IDR": 0.00045, "PHP": 0.125, "VND": 0.00028,
    "SGD": 5.35, "USD": 7.10, "GBP": 9.05, "BRL": 1.30, "MXN": 0.38,
    "SAR": 1.89, "JPY": 0.047, "KRW": 0.0050, "TWD": 0.222, "EUR": 7.75,
    "AED": 1.93, "CNY": 1.0, "CNY_": 1.0,
}


# ---------------------------------------------------------------- 基础工具
def _root() -> Path:
    return Path(__file__).resolve().parent.parent


def _cache_dir() -> Path:
    d = _root() / "runtime" / "rates"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return d


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _now_ts() -> float:
    return time.time()


def _http_json(url: str, timeout: float = 8.0, max_bytes: int = 400_000) -> Optional[Dict[str, Any]]:
    """取 JSON：失败按统一退避重试一次（免 key 的公开源也不保证每次都通）。"""
    def _once() -> Optional[Dict[str, Any]]:
        req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(max_bytes)
        data = json.loads(raw.decode("utf-8", "replace"))
        return data if isinstance(data, dict) else None

    try:
        from .retry import call_with_retry
        ok, value, _reason = call_with_retry(_once, tries=2, base=0.6, cap=1.5)
        return value if ok else None
    except Exception:
        return None


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    """原子写：先写临时文件再 replace，避免半截 JSON 被下次启动读到。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except Exception:
                    pass
    except Exception:
        pass


def country_code(country: str) -> str:
    """中文国家名/代码 → ISO 代码；认不出返回空串（调用方据此跳过，不乱猜）。"""
    raw = str(country or "").strip()
    if not raw:
        return ""
    up = raw.upper()
    # 只有两位 ASCII 字母才当成 ISO 代码；中文国名两位（越南/泰国）不能走这条，
    # 否则 "泰国".isalpha() 也为 True，"越南" 会被当成币种代码 VN... 之类的假代码。
    if len(up) == 2 and up.isascii() and up.isalpha():
        return up
    for name, code in COUNTRY_CODE.items():
        if name in raw or raw in name:
            return code
    return ""


def currency_of(country: str) -> str:
    return CODE_CURRENCY.get(country_code(country), "")


# ---------------------------------------------------------------- 汇率
def fx_rate(local_code: str = "MYR", quote: str = "CNY",
            ttl_hours: float = FX_TTL_HOURS,
            allow_network: bool = True) -> Dict[str, Any]:
    """取「1 本币 = ? CNY」，带数据日期与来源。

    返回：{ok, rate, as_of, source, stale, error}
    ok=False 表示连离线表都没有这个币种（不臆造）。
    """
    base = str(local_code or "").strip().upper()
    quo = str(quote or "CNY").strip().upper()
    out: Dict[str, Any] = {"ok": False, "rate": 0.0, "as_of": "", "source": "", "stale": False, "error": ""}
    if not base:
        out["error"] = "币种为空"
        return out
    if base == quo:
        out.update(ok=True, rate=1.0, as_of=_today(), source="同币种")
        return out

    cache_path = _cache_dir() / f"fx_{base}_{quo}.json"
    with _LOCK:
        cached = _read_json(cache_path)
        fresh = False
        if cached:
            try:
                age_h = (_now_ts() - float(cached.get("fetched_at") or 0)) / 3600.0
                # 缺数据日期或来源的缓存视为不完整：不能当当天值静默沿用
                incomplete = not (cached.get("as_of") and cached.get("source"))
                fresh = age_h <= float(ttl_hours) and not incomplete
            except Exception:
                fresh = False
        if cached and fresh:
            return {"ok": True, "rate": float(cached.get("rate") or 0.0),
                    "as_of": str(cached.get("as_of") or ""),
                    "source": str(cached.get("source") or ""), "stale": False, "error": ""}

        fresh_data = _fetch_fx(base, quo) if allow_network else None
        if fresh_data:
            fresh_data["fetched_at"] = _now_ts()
            _write_json(cache_path, fresh_data)
            return {"ok": True, "rate": float(fresh_data["rate"]),
                    "as_of": str(fresh_data.get("as_of") or _today()),
                    "source": str(fresh_data.get("source") or ""), "stale": False, "error": ""}

        if cached:
            return {"ok": True, "rate": float(cached.get("rate") or 0.0),
                    "as_of": str(cached.get("as_of") or ""),
                    "source": str(cached.get("source") or "") + "（过期缓存）",
                    "stale": True, "error": "网络刷新失败，沿用上次成功值"}

        offline = OFFLINE_FX.get(base, 0.0)
        if offline > 0:
            return {"ok": True, "rate": float(offline), "as_of": "离线表",
                    "source": "内置离线汇率表", "stale": True, "error": "无网络且无缓存"}
        out["error"] = f"没有 {base} 的汇率来源"
        return out


def _fetch_fx(base: str, quote: str) -> Optional[Dict[str, Any]]:
    """联网取汇率：主源 open.er-api.com，备源 frankfurter.app。"""
    data = _http_json(f"https://open.er-api.com/v6/latest/{base}")
    if data:
        rates = data.get("rates") or {}
        rate = rates.get(quote)
        if rate:
            upd = str(data.get("time_last_update_utc") or "")
            as_of = _today()
            try:
                # 形如 "Mon, 07 Dec 2026 00:02:31 +0000"
                as_of = datetime.strptime(upd[:16].strip(), "%a, %d %b %Y").strftime("%Y-%m-%d")
            except Exception:
                pass
            return {"rate": float(rate), "as_of": as_of, "source": "open.er-api.com"}

    data = _http_json(f"https://api.frankfurter.app/latest?from={base}&to={quote}")
    if data:
        rates = data.get("rates") or {}
        rate = rates.get(quote)
        if rate:
            return {"rate": float(rate), "as_of": str(data.get("date") or _today()),
                    "source": "frankfurter.app(ECB)"}
    return None


# ---------------------------------------------------------------- 费率
# ---------------------------------------------------------------- 当日税率（走仓库自带表）
def _tax_file() -> Path:
    return _root() / "docs" / "data" / "tax-rates.json"


def local_tax(country: str) -> Dict[str, Any]:
    """取目标国**今天**适用的流转税（VAT/GST/SST），带生效区间与来源。

    数据来自仓库里的 docs/data/tax-rates.json（前端利润计算器同源），
    带 from/to/next：过了 to 就自动切到 next 档，不靠人记「今年该用几档」。
    只做信息与可选的成本项，不默认改利润口径（VAT 一般已含在售价里）。
    """
    out: Dict[str, Any] = {"ok": False, "rate": 0.0, "name": "", "as_of": "",
                           "source": "docs/data/tax-rates.json", "note": ""}
    name = str(country or "").strip()
    if not name:
        return out
    data = _read_json(_tax_file())
    rates = (data or {}).get("rates") or {}
    row = rates.get(name)
    if not isinstance(row, dict):
        # 允许传 ISO 代码或简称：先换成中文名再查一次
        code = country_code(name)
        for cn, item in rates.items():
            if CODE_CURRENCY.get(code) and country_code(cn) == code:
                row = item
                name = cn
                break
        if not isinstance(row, dict):
            out["note"] = "税率表里没有这个国家"
            return out
    today = _today()
    try:
        rate = float(row.get("v") or 0.0)
    except Exception:
        return out
    note = str(row.get("src") or "")
    end = str(row.get("to") or "")
    if end and today > end:
        nxt = row.get("next")
        if nxt is not None:
            try:
                rate = float(nxt)
                note = f"上一档已于 {end} 到期，按新档 {rate:.0%} 计"
            except Exception:
                pass
    out.update(ok=True, rate=rate, name=str(row.get("name") or ""),
               as_of=str(data.get("updated") or ""), note=note)
    return out


def _fee_key(platform: str, code: str) -> Tuple[str, str]:
    return (str(platform or "").strip().lower(), str(code or "").strip().upper())


def fee_profile(platform: str, country: str,
                ttl_hours: float = FEE_TTL_HOURS,
                feed_url: str = "",
                allow_network: bool = True) -> Dict[str, Any]:
    """取平台费率（佣金/支付/提现/进口税/关税），带数据日期与来源。"""
    code = country_code(country)
    out: Dict[str, Any] = {"ok": False, "as_of": "", "source": "", "stale": False, "country": code}
    if not code:
        out["source"] = "国家未识别"
        return out

    cached = _read_json(_cache_dir() / "fee_feed.json")
    fresh = False
    if cached:
        try:
            age_h = (_now_ts() - float(cached.get("fetched_at") or 0)) / 3600.0
            fresh = age_h <= float(ttl_hours)
        except Exception:
            fresh = False

    if (not cached or not fresh) and allow_network and feed_url:
        fetched = _http_json(feed_url, timeout=10)
        if isinstance(fetched, dict) and isinstance(fetched.get("fees"), dict):
            fetched["fetched_at"] = _now_ts()
            _write_json(_cache_dir() / "fee_feed.json", fetched)
            cached, fresh = fetched, True

    table: Dict[str, Any] = {}
    # 内置参考表不算「过期」：它的 as_of/source 已经写在返回值里，
    # stale 只表示「本该从 fee_feed 刷新却没刷成」，别让日志把内置表说成缓存过期。
    as_of, source, stale = DEFAULT_FEE_AS_OF, DEFAULT_FEE_SOURCE, False
    if cached and isinstance(cached.get("fees"), dict):
        table = cached["fees"]
        as_of = str(cached.get("as_of") or "")
        source = str(cached.get("source") or "fee_feed")
        stale = not fresh

    key = f"{_fee_key(platform, code)[0]}:{code}"
    row = table.get(key) if isinstance(table, dict) else None
    if not isinstance(row, dict):
        row = DEFAULT_FEES.get((str(platform or "").lower(), code))
        if row is None:
            row = DEFAULT_FEES.get(("tiktok", code))
    if not isinstance(row, dict):
        out["source"] = "该平台/国家没有费率数据"
        return out

    out.update(ok=True, as_of=as_of, source=source, stale=stale)
    for k in ("platform_rate", "payment_rate", "withdraw_rate", "tax_rate", "duty_rate"):
        if k in row:
            try:
                out[k] = float(row[k])
            except Exception:
                pass
    return out


# ---------------------------------------------------------------- 接到利润模型
def apply_to_profit_cfg(cfg: Dict[str, Any], platform: str = "", country: str = "",
                        feed_url: str = "", allow_network: bool = True) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """把当日汇率/费率合并进 profit 配置段；返回 (新配置, 元信息)。

    规则：
    - profit.rate_source == "manual" → 完全尊重手填，不覆盖，只做汇率兜底；
    - 否则：汇率与费率按当日值覆盖，取不到就保留原值（不写 0）；
    - 元信息带 as_of/source/stale，供日志和界面说明“这是哪天的数”。
    """
    cfg = dict(cfg or {})
    meta: Dict[str, Any] = {"fx": {}, "fee": {}, "applied": []}
    manual = str(cfg.get("rate_source") or "").strip().lower() == "manual"

    code = country_code(country)
    cur = CODE_CURRENCY.get(code, "")

    if not manual and cur:
        fx = fx_rate(cur, "CNY", allow_network=allow_network)
        meta["fx"] = fx
        if fx.get("ok") and float(fx.get("rate") or 0) > 0:
            cfg["fx_cny_per_local"] = round(float(fx["rate"]), 4)
            meta["applied"].append(f"汇率 {fx['rate']:.4f}（{fx.get('as_of')} · {fx.get('source')}）")

    fee = fee_profile(platform, country, feed_url=feed_url, allow_network=allow_network)
    meta["fee"] = fee
    if fee.get("ok"):
        for k in ("platform_rate", "payment_rate", "withdraw_rate", "tax_rate", "duty_rate"):
            if k in fee and not manual:
                cfg[k] = round(float(fee[k]), 4)
        if not manual:
            meta["applied"].append(
                f"费率 {fee.get('as_of')}（{fee.get('source')}）：佣金 {fee.get('platform_rate')} "
                f"税 {fee.get('tax_rate')}")

    # 当日流转税：默认只报“今天该用几档”，不擅自改利润口径；
    # 只有显式打开 profit.auto_tax 才把税率写进成本项（沿用 tax_rate 按营收计的口径）。
    tax = local_tax(country)
    meta["tax"] = tax
    if tax.get("ok"):
        txt = f"今日税率 {tax['rate']:.0%}"
        if tax.get("name"):
            txt += f"（{tax['name']}"
            txt += f"，表更新 {tax['as_of']}）" if tax.get("as_of") else "）"
        if bool(cfg.get("auto_tax")):
            cfg["tax_rate"] = round(float(tax["rate"]), 4)
            meta["applied"].append(txt + "已计入成本")
        else:
            meta["applied"].append(txt + "，未计入成本（售价一般已含税）")
    return cfg, meta


def describe(meta: Dict[str, Any]) -> str:
    """把元信息拼成一行人话，用于日志。"""
    if not meta:
        return ""
    parts = list(meta.get("applied") or [])
    fx = meta.get("fx") or {}
    fee = meta.get("fee") or {}
    if fx and fx.get("stale"):
        parts.append("汇率用了过期缓存：" + str(fx.get("error") or ""))
    if fee and fee.get("stale") and fee.get("ok"):
        parts.append("费率不是当天最新，已沿用缓存")
    return "；".join(parts)