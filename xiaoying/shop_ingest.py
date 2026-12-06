# -*- coding: utf-8 -*-
"""店铺真实数据落库与读取（v2）。

设计底线（用户反复强调）：
- 只存店铺后台真实回传的数，读不到就是没有，绝不补 0、不填示例值；
- 平台、店铺、国家、日期、口径 各自成列且进主键，任何维度不同都不许互相覆盖；
- 金额、百分比保留平台原值与原单位，不在服务端做跨口径换算。

三张表各司其职：
- shop_daily       当天口径的日值，一条主键只留一个数（会被同口径新值更新）；
- shop_page_metric 每次抓取、每个页面读到的原值，只追加（可回溯是哪页哪刻）；
- ingest_log       每次写入的流水与结果，便于核对「这批数从哪来」。

v2 变更：主键加入 shop/country/scope；金额区间与去重；/state 与 /ingest 都要令牌。
"""
from __future__ import annotations

import json
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from .config import ROOT
from . import swallow

RUNTIME = ROOT / "runtime"
DB_PATH = RUNTIME / "shop_ingest.db"
TOKEN_PATH = RUNTIME / "ingest_token.txt"
HOST = "127.0.0.1"
PORT = 8787
SCHEMA_VERSION = 3

# 语义 → 表内 metric 名；只收这些，别的一律不入库
METRICS = ("gmv", "orders", "units", "exposure", "visitors", "cvr",
           "aov", "click_rate", "stay", "fans")

METRIC_LABELS = {
    "gmv": "成交金额", "orders": "订单数", "units": "成交件数",
    "exposure": "商品曝光", "visitors": "商品访客", "cvr": "转化率",
    "aov": "客单价", "click_rate": "点击率", "stay": "停留时长", "fans": "新增粉丝",
}

SCOPES = ("today", "yesterday", "7d", "30d", "unknown")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS shop_daily (
    platform TEXT NOT NULL,
    shop     TEXT NOT NULL DEFAULT '',
    country  TEXT NOT NULL DEFAULT '',
    date     TEXT NOT NULL,
    scope    TEXT NOT NULL DEFAULT 'unknown',
    metric   TEXT NOT NULL,
    value    REAL,
    unit     TEXT DEFAULT '',
    currency TEXT DEFAULT '',
    source   TEXT DEFAULT '',
    source_url TEXT DEFAULT '',
    api_url  TEXT DEFAULT '',
    captured_at TEXT DEFAULT '',
    raw_json TEXT DEFAULT '{}',
    batch_id TEXT DEFAULT '',
    PRIMARY KEY (platform, shop, country, date, scope, metric)
);
CREATE INDEX IF NOT EXISTS idx_shop_daily_date ON shop_daily(platform, country, date);
CREATE TABLE IF NOT EXISTS shop_page_metric (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT DEFAULT '', shop TEXT DEFAULT '', country TEXT DEFAULT '',
    page_url TEXT DEFAULT '', title TEXT DEFAULT '', scope TEXT DEFAULT 'unknown',
    metric   TEXT NOT NULL,
    value    REAL,
    unit     TEXT DEFAULT '',
    currency TEXT DEFAULT '',
    raw      TEXT DEFAULT '',
    captured_at TEXT DEFAULT '',
    batch_id TEXT DEFAULT '',
    minute   TEXT DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_page_metric
    ON shop_page_metric(platform, shop, page_url, metric, minute);
CREATE INDEX IF NOT EXISTS idx_page_metric ON shop_page_metric(platform, metric, captured_at);
CREATE TABLE IF NOT EXISTS shop_product (
    platform TEXT NOT NULL, shop TEXT NOT NULL DEFAULT '', country TEXT NOT NULL DEFAULT '',
    date TEXT NOT NULL, scope TEXT NOT NULL DEFAULT 'unknown',
    name TEXT NOT NULL, pid TEXT DEFAULT '', url TEXT DEFAULT '',
    exposure REAL, clicks REAL, orders REAL, gmv REAL, cvr REAL,
    currency TEXT DEFAULT '', raw TEXT DEFAULT '', captured_at TEXT DEFAULT '',
    batch_id TEXT DEFAULT '',
    PRIMARY KEY (platform, shop, country, date, scope, name)
);
CREATE INDEX IF NOT EXISTS idx_shop_product ON shop_product(platform, shop, date);
CREATE TABLE IF NOT EXISTS ingest_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT DEFAULT '', shop TEXT DEFAULT '', country TEXT DEFAULT '',
    scope TEXT DEFAULT '', got INTEGER DEFAULT 0, skipped INTEGER DEFAULT 0,
    status TEXT DEFAULT 'ok', error TEXT DEFAULT '',
    page_url TEXT DEFAULT '', at TEXT DEFAULT '', batch_id TEXT DEFAULT ''
);
"""


# ---------------------------------------------------------------- 时间
def _now() -> str:
    """带时区的本地时间（Asia/Shanghai）。"""
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def _today() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d")


def _minute(ts: str = "") -> str:
    """把各种时间串压到分钟，用于原值档去重；解析不了就用当前分钟。"""
    if ts:
        try:
            s = ts.replace("Z", "+00:00")
            return datetime.fromisoformat(s).astimezone().strftime("%Y-%m-%dT%H:%M")
        except Exception:
            pass
    return datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M")


# ---------------------------------------------------------------- 令牌 / 连接
def ensure_token() -> str:
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    if TOKEN_PATH.exists():
        tk = TOKEN_PATH.read_text("utf-8", "ignore").strip()
        if tk:
            return tk
    tk = secrets.token_hex(16)
    TOKEN_PATH.write_text(tk, encoding="utf-8")
    return tk


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    # 顺序很重要：老结构先挪走/补齐，否则 _SCHEMA 里的唯一索引会因为缺列建不出来
    _pre_migrate(conn)
    conn.executescript(_SCHEMA)
    _migrate(conn)
    return conn


# v2 结构相对 v1 新增的列；缺任何一列都要先处理，不能硬跑建库脚本
_REQUIRED_COLS = {
    "shop_daily": ("shop", "country", "scope", "batch_id", "source", "source_url", "api_url"),
    "shop_page_metric": ("shop", "country", "scope", "minute", "batch_id"),
    "ingest_log": ("shop", "country", "scope", "status", "error", "batch_id"),
}
_SCHEMA_INDEXES = ("idx_shop_daily_date", "uq_page_metric", "idx_page_metric")


def _pre_migrate(conn: sqlite3.Connection) -> None:
    """v1 老表：有数据就改名留档（*_v1），空表直接重建；ingest_log 只补列。

    改名/删表时连同旧索引一起清掉，否则新表建索引会被 IF NOT EXISTS 挡住。
    """
    for table, need in _REQUIRED_COLS.items():
        try:
            have = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)]
        except Exception as e:
            swallow.note("shop_ingest:preinfo", e)
            continue
        if not have:
            continue
        lack = [c for c in need if c not in have]
        if not lack:
            continue
        if table == "ingest_log":
            for c in lack:
                _type = "INTEGER DEFAULT 0" if c in ("got", "skipped") else "TEXT DEFAULT ''"
                conn.execute("ALTER TABLE ingest_log ADD COLUMN %s %s" % (c, _type))
            continue
        n = conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
        if n:
            conn.execute("ALTER TABLE %s RENAME TO %s_v1" % (table, table))
        else:
            conn.execute("DROP TABLE %s" % table)
        for idx in _SCHEMA_INDEXES:
            conn.execute("DROP INDEX IF EXISTS %s" % idx)
    conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """只负责把版本号推到当前；结构差异已在 _pre_migrate 处理过。"""
    try:
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        if ver < SCHEMA_VERSION:
            conn.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)
            conn.commit()
    except Exception as e:
        swallow.note("shop_ingest:migrate", e)


# ---------------------------------------------------------------- 解析
_NUM_CLEAN = str.maketrans({"（": "(", "）": ")", "﹣": "-", "－": "-", "，": ","})


def _parse_value(v: Any) -> Tuple[Optional[float], str, str]:
    """把平台原值解析成 (数值, 单位, 币种)，不做任何跨口径换算。

    为什么不在接收端把 0.0313 换算成 3.13%：比率字段两种写法都存在，
    低于 1 到底是「0.5%」还是「50%」无法从数字本身判断，猜一次就错 100 倍。
    这里只剥掉货币符号和百分号，把单位单独记下来，展示层按单位显示。
    """
    if isinstance(v, bool) or v is None:
        return None, "", ""
    if isinstance(v, (int, float)):
        return float(v), "", ""
    s = unicodedata.normalize("NFKC", str(v)).translate(_NUM_CLEAN)
    s = s.replace(",", "").replace("\u00a0", "").replace(" ", "").strip()
    if not s or s in ("--", "-", "—", "暂无", "无", "/"):
        return None, "", ""
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg, s = True, s[1:-1]
    if s.startswith("-"):
        neg, s = True, s[1:]
    elif s.startswith("+"):
        s = s[1:]
    unit, currency = "", ""
    m = re.match(r"^(RM|USD|THB|IDR|PHP|VND|SGD|CNY|MYR|EUR|GBP|JPY|KRW|BRL|MXN)\s*", s, re.I)
    if m:
        currency = m.group(1).upper()
        if currency == "MYR":
            currency = "RM"
        s = s[m.end():]
    elif s[:1] in ("¥", "$", "฿", "€", "£", "₩"):
        currency = {"¥": "CNY", "$": "USD", "฿": "THB", "€": "EUR",
                    "£": "GBP", "₩": "KRW"}[s[:1]]
        s = s[1:]
    mult = 1.0
    mm = re.search(r"(万|亿)$", s)
    if mm:
        mult = 1e4 if mm.group(1) == "万" else 1e8
        s = s[:mm.start()]
    if s.endswith("%"):
        unit, s = "%", s[:-1]
    s = s.strip("+")
    try:
        val = float(s) * mult
    except ValueError:
        return None, "", ""
    if neg:
        val = -val
    return val, unit, currency


def normalize_scope(raw: Any) -> str:
    """把页面区间文案归一成四个口径之一；认不出就是 unknown，不假设「今日」。"""
    s = str(raw or "").strip().lower()
    if not s:
        return "unknown"
    table = (
        ("30d", ("近30日", "近30天", "过去30天", "30天", "30d", "last30")),
        ("7d", ("近7日", "近7天", "近七日", "过去7天", "7天", "7d", "last7", "week")),
        ("yesterday", ("昨日", "昨天", "yesterday")),
        ("today", ("今日", "今天", "today", "实时")),
    )
    for code, words in table:
        if any(w in s for w in words):
            return code
    return "unknown"


def parse_shop_country(payload: Dict[str, Any]) -> Tuple[str, str]:
    """店铺与国家：优先用采集端显式给的字段，其次从页面地址/标题里取，取不到留空。

    宁可留空，也不猜一个默认国家——猜出来的会把 A 国数据算到 B 国头上。
    """
    shop = str(payload.get("shop") or "").strip()[:40]
    country = str(payload.get("country") or "").strip().upper()[:8]
    text = " ".join([str(payload.get("title") or ""), str(payload.get("page_url") or "")])
    low = text.lower()
    if not country:
        for code, words in (("MY", ("马来西亚", "malaysia", "myr", "rm ")),
                            ("US", ("美国", "united states", "usd")),
                            ("TH", ("泰国", "thailand", "thb")),
                            ("VN", ("越南", "vietnam", "vnd")),
                            ("ID", ("印尼", "印度尼西亚", "indonesia", "idr")),
                            ("PH", ("菲律宾", "philippines", "php")),
                            ("GB", ("英国", "united kingdom", "gbp")),
                            ("SG", ("新加坡", "singapore", "sgd")),
                            ("BR", ("巴西", "brazil", "brl")),
                            ("MX", ("墨西哥", "mexico", "mxn")),
                            ("CN", ("中国", "国内", "china"))):
            if any(w in low for w in words):
                country = code
                break
    return shop, country


def _metric_values(metrics: Dict[str, Any]) -> Tuple[List[Tuple[str, float, str, str, Any]], int]:
    """把指标字典解析成可写行；解析不了的计入 skipped，绝不补 0。"""
    rows: List[Tuple[str, float, str, str, Any]] = []
    skipped = 0
    for name in METRICS:
        if name not in metrics:
            continue
        raw = metrics.get(name)
        val, unit, cur = _parse_value(raw)
        if val is None:
            skipped += 1
            continue
        rows.append((name, val, unit, cur, raw))
    return rows, skipped


# ---------------------------------------------------------------- 写入
def _new_batch() -> str:
    return datetime.now().astimezone().strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(2)


def ingest(payload: Dict[str, Any]) -> Dict[str, Any]:
    """写当天日表。platform/shop/country/scope/date 五维相同才覆盖，其余各自成行。"""
    platform = str(payload.get("platform") or "").strip()
    if platform not in ("douyin", "tiktok"):
        return {"ok": False, "why": "unknown_platform"}
    metrics = payload.get("metrics") or {}
    if not isinstance(metrics, dict) or not metrics:
        return {"ok": False, "why": "no_metrics"}

    shop, country = parse_shop_country(payload)
    if not shop:
        shop = "未识别店铺"          # 占位标签，明确告知是没读到，不冒充真名
    scope = normalize_scope(payload.get("scope"))
    date = str(payload.get("date") or _today())[:10]
    source = str(payload.get("source") or "dom")
    src = str(payload.get("page_url") or "")
    api = str(payload.get("api_url") or "")
    at = str(payload.get("captured_at") or _now())
    batch = str(payload.get("batch_id") or _new_batch())
    rows, skipped = _metric_values(metrics)
    raw = json.dumps({k: metrics.get(k) for k in METRICS if k in metrics}, ensure_ascii=False)

    got = 0
    conn = connect()
    try:
        for name, val, unit, cur, _raw in rows:
            conn.execute(
                "INSERT INTO shop_daily(platform,shop,country,date,scope,metric,value,unit,"
                "currency,source,source_url,api_url,captured_at,raw_json,batch_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(platform,shop,country,date,scope,metric) DO UPDATE SET "
                "value=excluded.value, unit=excluded.unit, currency=excluded.currency, "
                "source=excluded.source, source_url=excluded.source_url, api_url=excluded.api_url, "
                "captured_at=excluded.captured_at, raw_json=excluded.raw_json, "
                "batch_id=excluded.batch_id",
                (platform, shop, country, date, scope, name, val, unit, cur, source,
                 src, api, at, raw, batch))
            got += 1
        conn.execute(
            "INSERT INTO ingest_log(platform,shop,country,scope,got,skipped,status,error,"
            "page_url,at,batch_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (platform, shop, country, scope, got, skipped, "ok", "", src, _now(), batch))
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "got": got, "skipped": skipped, "platform": platform,
            "shop": shop, "country": country, "scope": scope, "date": date,
            "batch_id": batch}


def record_page(payload: Dict[str, Any]) -> Dict[str, Any]:
    """页面级原值落档（只追加，不覆盖）。给「一键抓取」与接口旁听用。

    和 ingest 的区别：ingest 写「当天口径」的日值；这里每页每指标都留一行，
    防止「概览页的今日」被「交易分析页的近 30 天」盖掉还看不出来。
    """
    platform = str(payload.get("platform") or "").strip()
    if platform not in ("douyin", "tiktok"):
        return {"ok": False, "why": "unknown_platform"}
    metrics = payload.get("metrics") or {}
    if not isinstance(metrics, dict) or not metrics:
        return {"ok": False, "why": "no_metrics"}
    shop, country = parse_shop_country(payload)
    scope = normalize_scope(payload.get("scope"))
    page_url = str(payload.get("page_url") or "")
    title = str(payload.get("title") or "")[:120]
    at = str(payload.get("captured_at") or _now())
    batch = str(payload.get("batch_id") or "")
    minute = _minute(at)
    rows, skipped = _metric_values(metrics)
    got = 0
    conn = connect()
    try:
        for name, val, unit, cur, raw in rows:
            cur_obj = conn.execute(
                "INSERT OR IGNORE INTO shop_page_metric(platform,shop,country,page_url,title,"
                "scope,metric,value,unit,currency,raw,captured_at,batch_id,minute) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (platform, shop, country, page_url, title, scope, name, val, unit, cur,
                 str(raw)[:120], at, batch, minute))
            got += int(cur_obj.rowcount or 0)
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "got": got, "skipped": skipped, "platform": platform, "scope": scope}


# ---------------------------------------------------------------- 读取
def _pick_scope(rows: List[sqlite3.Row]) -> str:
    """同一店铺同一天可能有多个口径，展示时优先 today，其次其它，避免混算。"""
    have = {r["scope"] for r in rows}
    for s in ("today", "yesterday", "7d", "30d", "unknown"):
        if s in have:
            return s
    return "unknown"


def state(platform: str = "", country: str = "", scope: str = "", date: str = "") -> Dict[str, Any]:
    """给驾驶舱读的快照：按 平台|国家|店铺 分组，只回真实存在的行。"""
    scope = normalize_scope(scope) if scope else ""
    day = (date or "")[:10]
    conn = connect()
    try:
        latest = day
        if not latest:
            row = conn.execute("SELECT MAX(date) AS d FROM shop_daily").fetchone()
            latest = (row["d"] if row and row["d"] else "") or ""
        if not latest:
            return {"ok": True, "date": "", "data": {}, "lists": {"platforms": [], "countries": [],
                    "shops": [], "scopes": []}, "missing": list(METRICS), "recent": []}
        sql = ("SELECT platform,shop,country,scope,metric,value,unit,currency,source,captured_at "
               "FROM shop_daily WHERE date=?")
        args: List[Any] = [latest]
        if platform:
            sql += " AND platform=?"
            args.append(platform)
        if country:
            sql += " AND country=?"
            args.append(country)
        rows = conn.execute(sql, args).fetchall() if not scope else \
            conn.execute(sql + " AND scope=?", args + [scope]).fetchall()

        # 每个 (平台,国家,店铺) 只展示一个口径，避免今日与近7日混在一个卡片里
        grouped: Dict[Tuple[str, str, str], List[sqlite3.Row]] = {}
        for r in rows:
            grouped.setdefault((r["platform"], r["shop"], r["country"]), []).append(r)

        data: Dict[str, Any] = {}
        for (pf, sh, ct), group in grouped.items():
            use_scope = _pick_scope(group)
            key = "%s|%s|%s" % (pf, ct or "-", sh or "-")
            bucket = data.setdefault(key, {"platform": pf, "shop": sh, "country": ct,
                                           "scope": use_scope, "metrics": {}})
            for r in group:
                if r["scope"] != use_scope:
                    continue
                bucket["metrics"][r["metric"]] = {
                    "v": r["value"], "unit": r["unit"] or "", "cur": r["currency"] or "",
                    "src": r["source"] or "", "at": r["captured_at"] or ""}

        lists = {
            "platforms": sorted({r["platform"] for r in rows}),
            "countries": sorted({r["country"] for r in rows if r["country"]}),
            "shops": sorted({r["shop"] for r in rows if r["shop"]}),
            "scopes": sorted({r["scope"] for r in rows}),
        }
        missing = sorted(m for m in METRICS if not any(m in b["metrics"] for b in data.values()))
        recent = conn.execute(
            "SELECT platform,shop,country,scope,got,skipped,status,page_url,at "
            "FROM ingest_log ORDER BY id DESC LIMIT 8").fetchall()
        return {"ok": True, "date": latest, "data": data, "lists": lists,
                "missing": missing, "recent": [dict(x) for x in recent]}
    except Exception as e:
        swallow.note("shop_ingest:state", e)
        return {"ok": False, "data": {}, "lists": {}, "missing": [], "recent": [],
                "error": str(e)}
    finally:
        conn.close()


# ---------------------------------------------------------------- 趋势
def series(platform: str = "", shop: str = "", country: str = "",
           metric: str = "gmv", days: int = 14, scope: str = "") -> List[Dict[str, Any]]:
    """按天取某个指标的序列，供选品判断趋势；只回库里真有的天，不补缺日。

    同一天同店可能同时存在 today / 7d / 30d 三种口径，跨口径相加毫无意义，
    所以这里默认只取 today 口径；要别的口径显式传 scope。
    """
    metric = str(metric or "gmv")
    scope = normalize_scope(scope) if scope else "today"
    n = max(1, min(120, int(days or 14)))
    conn = connect()
    try:
        sql = ("SELECT date, value, scope, captured_at FROM shop_daily "
               "WHERE metric=? AND scope=?")
        args: List[Any] = [metric, scope]
        if platform:
            sql += " AND platform=?"
            args.append(platform)
        if shop:
            sql += " AND shop=?"
            args.append(shop)
        if country:
            sql += " AND country=?"
            args.append(country)
        sql += " ORDER BY date DESC LIMIT ?"
        args.append(n)
        rows = conn.execute(sql, args).fetchall()
        out = [{"date": r["date"], "value": r["value"], "scope": r["scope"],
                "at": r["captured_at"] or ""} for r in rows if r["value"] is not None]
        out.reverse()
        return out
    except Exception as e:
        swallow.note("shop_ingest:series", e)
        return []
    finally:
        conn.close()


def trend(platform: str = "", shop: str = "", country: str = "",
          metric: str = "gmv", days: int = 14, scope: str = "today") -> Dict[str, Any]:
    """两点以上才算趋势；只有一个点或为空时 ok=False，绝不拿单点编增长率。"""
    pts = series(platform, shop, country, metric, days, scope)
    if len(pts) < 2:
        return {"ok": False, "why": "not_enough_days", "points": len(pts), "series": pts}
    first, last = pts[0]["value"], pts[-1]["value"]
    change = None
    if first:
        change = round((last - first) / first * 100.0, 2)
    return {"ok": True, "metric": metric, "points": len(pts), "from": first, "to": last,
            "change_pct": change, "start": pts[0]["date"], "end": pts[-1]["date"],
            "series": pts}


def record_products(payload: Dict[str, Any]) -> Dict[str, Any]:
    """写商品级原值：一行一个商品，同名覆盖当天同口径。

    只认页面上真的出现的数字；某列读不到就留 NULL（不是 0），
    展示与打分时按「没这个数」处理，不参与求和。
    """
    platform = str(payload.get("platform") or "").strip()
    if platform not in ("douyin", "tiktok"):
        return {"ok": False, "why": "unknown_platform"}
    items = payload.get("products") or []
    if not isinstance(items, list) or not items:
        return {"ok": False, "why": "no_products"}
    shop, country = parse_shop_country(payload)
    scope = normalize_scope(payload.get("scope"))
    date = str(payload.get("date") or _today())[:10]
    at = str(payload.get("captured_at") or _now())
    batch = str(payload.get("batch_id") or _new_batch())
    cur = str(payload.get("currency") or "")
    got = skipped = 0
    conn = connect()
    try:
        for it in items[:300]:
            if not isinstance(it, dict):
                skipped += 1
                continue
            name = str(it.get("name") or it.get("title") or "").strip()[:120]
            if not name or name in ("商品", "商品名称", "商品信息"):
                skipped += 1
                continue
            vals = {}
            for k in ("exposure", "clicks", "orders", "gmv", "cvr"):
                if it.get(k) in (None, ""):
                    vals[k] = None
                    continue
                v, _unit, c = _parse_value(it.get(k))
                vals[k] = v
                if not cur and c:
                    cur = c
            if all(v is None for v in vals.values()):
                skipped += 1
                continue
            conn.execute(
                "INSERT INTO shop_product(platform,shop,country,date,scope,name,pid,url,"
                "exposure,clicks,orders,gmv,cvr,currency,raw,captured_at,batch_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(platform,shop,country,date,scope,name) DO UPDATE SET "
                "pid=excluded.pid,url=excluded.url,exposure=excluded.exposure,"
                "clicks=excluded.clicks,orders=excluded.orders,gmv=excluded.gmv,"
                "cvr=excluded.cvr,currency=excluded.currency,raw=excluded.raw,"
                "captured_at=excluded.captured_at,batch_id=excluded.batch_id",
                (platform, shop, country, date, scope, name,
                 str(it.get("pid") or "")[:64], str(it.get("url") or "")[:500],
                 vals["exposure"], vals["clicks"], vals["orders"], vals["gmv"], vals["cvr"],
                 cur, json.dumps(it, ensure_ascii=False)[:2000], at, batch))
            got += 1
        conn.commit()
    except Exception as e:
        swallow.note("shop_ingest:record_products", e)
        return {"ok": False, "why": str(e), "got": got}
    finally:
        conn.close()
    return {"ok": True, "got": got, "skipped": skipped, "shop": shop,
            "country": country, "scope": scope, "date": date, "batch_id": batch}


def products(platform: str = "", shop: str = "", country: str = "",
             limit: int = 30, order: str = "gmv") -> List[Dict[str, Any]]:
    """取最近一天的商品榜；没有数值的列保持 None，让上层显示「—」。"""
    order = order if order in ("gmv", "orders", "exposure", "clicks") else "gmv"
    conn = connect()
    try:
        row = conn.execute("SELECT MAX(date) AS d FROM shop_product").fetchone()
        day = (row["d"] if row and row["d"] else "") or ""
        if not day:
            return []
        sql = ("SELECT name,pid,url,exposure,clicks,orders,gmv,cvr,currency,scope,"
               "shop,country,captured_at FROM shop_product WHERE date=?")
        args: List[Any] = [day]
        if platform:
            sql += " AND platform=?"
            args.append(platform)
        if shop:
            sql += " AND shop=?"
            args.append(shop)
        if country:
            sql += " AND country=?"
            args.append(country)
        sql += " ORDER BY %s DESC NULLS LAST LIMIT ?" % order
        args.append(max(1, min(200, int(limit or 30))))
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    except Exception as e:
        swallow.note("shop_ingest:products", e)
        return []
    finally:
        conn.close()


# ---------------------------------------------------------------- HTTP
_LOCAL_ORIGIN = re.compile(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$", re.I)
_MAX_BODY = 1 << 20          # 1MB
_rate = {"t": 0.0, "n": 0}


class _Handler(BaseHTTPRequestHandler):
    server_version = "XYIngest/2.0"

    def log_message(self, fmt, *args):        # 不往控制台喷访问日志
        pass

    # ---- 公共
    def _cors(self):
        """只给本机页面放行；不再用 *，避免任意网页读走经营数据。"""
        origin = self.headers.get("Origin", "") or ""
        if origin and _LOCAL_ORIGIN.match(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-XY-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def _json(self, code: int, obj: Dict[str, Any]):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host", "") or "").split(":")[0].lower()
        return host in ("127.0.0.1", "localhost", "")

    def _token_ok(self, query: Dict[str, List[str]]) -> bool:
        tok = self.headers.get("X-XY-Token", "") or (query.get("token") or [""])[0]
        return bool(tok) and secrets.compare_digest(tok, ensure_token())

    # ---- 路由
    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/health":
            self._json(200, {"ok": True, "port": PORT, "schema": SCHEMA_VERSION})
            return
        if not self._host_ok():
            self._json(403, {"ok": False, "why": "bad_host"})
            return
        if u.path == "/state":
            if not self._token_ok(q):
                self._json(401, {"ok": False, "why": "bad_token"})
                return
            self._json(200, state((q.get("platform") or [""])[0], (q.get("country") or [""])[0],
                                  (q.get("scope") or [""])[0], (q.get("date") or [""])[0]))
            return
        self._json(404, {"ok": False, "why": "not_found"})

    def do_POST(self):
        if urlparse(self.path).path != "/ingest":
            self._json(404, {"ok": False, "why": "not_found"})
            return
        if not self._host_ok():
            self._json(403, {"ok": False, "why": "bad_host"})
            return
        q = parse_qs(urlparse(self.path).query)
        if not self._token_ok(q):
            self._json(401, {"ok": False, "why": "bad_token"})
            return
        now = time.time()
        if now - _rate["t"] > 1.0:
            _rate["t"], _rate["n"] = now, 0
        _rate["n"] += 1
        if _rate["n"] > 30:
            self._json(429, {"ok": False, "why": "too_many"})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > _MAX_BODY:
            self._json(413, {"ok": False, "why": "bad_size"})
            return
        try:
            payload = json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            self._json(400, {"ok": False, "why": "bad_json"})
            return
        self._json(200, ingest(payload))


_server: Optional[ThreadingHTTPServer] = None
_lock = threading.Lock()


def start(port: int = PORT) -> bool:
    """起接收服务（幂等）。端口被占返回 False，不再假装成功。"""
    global _server
    with _lock:
        if _server is not None:
            return True
        try:
            srv = ThreadingHTTPServer((HOST, port), _Handler)
        except OSError:
            return False
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, name="shop-ingest", daemon=True).start()
        _server = srv
        ensure_token()
        return True


def stop() -> None:
    global _server
    with _lock:
        if _server is not None:
            try:
                _server.shutdown()
            except Exception as e:
                swallow.note("shop_ingest:stop", e)
            _server = None


if __name__ == "__main__":
    ok = start()
    print("数据桥 %s http://%s:%s" % ("已监听" if ok else "启动失败（端口被占）", HOST, PORT))
    print("令牌：%s" % ensure_token())
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        stop()