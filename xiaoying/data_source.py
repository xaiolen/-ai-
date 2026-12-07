"""数据源能力表：先证明「能拿到真数据」，才允许界面显示数字。

这个模块解决一个具体隐患：界面上的数字可能是示例/占位，而标签却写着"实时"。
选品是拿钱做决定的，数字没有出处比没有数字更危险。所以这里定三条规矩：

1. **每个平台必须登记来源**（官方 API / 公开页 / 账号后台），登记不出来的平台
   不允许出现在候选池里。
2. **能不能显示数字，由一次真实探测决定**，不由配置里的开关决定。
   探测结果落 `runtime/sources.json`，带时间戳，过期即失效。
3. **没有出处的行不救、不补、不猜**，直接剔掉并计数。
   宁可界面上少一条，也不要多一条假的。

对外接口：`probe` / `probe_all` / `capability` / `can_show_numbers` /
`require_valid_rows` / `table`。全部不抛异常。
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

from . import app_log
from . import swallow

ROOT = Path(__file__).resolve().parent.parent
STATE_PATH = ROOT / "runtime" / "sources.json"
PROBE_TTL = 6 * 3600  # 探测结果 6 小时内有效，过期要重测
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

# 市场主流第三方数据源。mode: api=有官方接口 / page=页面抓取 / backstage=账号后台
SOURCES: Dict[str, Dict[str, Any]] = {
    "fastmoss": {
        "name": "FastMoss",
        "market": "TikTok Shop 全球",
        "mode": "api",
        "login": False,
        "base": "https://www.fastmoss.com/",
        "ranks": ["销量榜", "新品榜", "热推榜"],
        "detail": ["售价", "销量", "佣金", "达人", "流量结构", "运费"],
        "note": "有官方接口，配好 key 即为真实数据；无 key 时只能读公开页。",
    },
    "feigua": {
        "name": "飞瓜数据",
        "market": "国内抖音",
        "mode": "page",
        "login": True,
        "base": "https://www.feigua.cn/",
        "ranks": ["销量榜", "新品榜"],
        "detail": ["售价", "销量", "佣金", "达人", "流量结构"],
        "note": "榜单与详情多为登录可见，游客态只能看榜单前几条。",
    },
    "chanmama": {
        "name": "蝉妈妈",
        "market": "国内抖音",
        "mode": "page",
        "login": True,
        "base": "https://www.chanmama.com/",
        "ranks": ["销量榜", "新品榜", "类目榜"],
        "detail": ["售价", "销量", "佣金", "达人", "流量结构"],
        "note": "核心数据在登录后，游客态榜单可读、详情受限。",
    },
    "kalodata": {
        "name": "Kalodata",
        "market": "TikTok Shop 全球",
        "mode": "page",
        "login": True,
        "base": "https://www.kalodata.com/",
        "ranks": ["销量榜", "新品榜", "类目榜"],
        "detail": ["售价", "销量", "佣金", "达人", "流量结构"],
        "note": "面向跨境的榜单工具，多数维度需订阅账号。",
    },
    "echotik": {
        "name": "EchoTik",
        "market": "TikTok Shop 全球",
        "mode": "page",
        "login": True,
        "base": "https://echotik.live/",
        "ranks": ["销量榜", "新品榜"],
        "detail": ["售价", "销量", "佣金", "达人"],
        "note": "同类跨境榜单工具，详情接口需登录。",
    },
    "juliang": {
        "name": "巨量算数",
        "market": "国内抖音大盘",
        "mode": "page",
        "login": True,
        "base": "https://trendinsight.oceanengine.com/",
        "ranks": ["行业榜", "热点榜"],
        "detail": ["类目热度", "搜索指数"],
        "note": "只做类目大盘参考，不提供单品佣金与流量结构。",
    },
    "doudian": {
        "name": "抖店罗盘",
        "market": "自有店铺（回传）",
        "mode": "backstage",
        "login": True,
        "base": "https://fxg.jinritemai.com/",
        "ranks": ["商品榜", "类目榜"],
        "detail": ["售价", "销量", "佣金", "流量结构", "运费"],
        "note": "官方后台，只有自己店铺的真实经营数据，不含竞品。",
    },
    "shopee": {
        "name": "Shopee 卖家中心",
        "market": "Shopee 自有店铺（回传）",
        "mode": "backstage",
        "login": True,
        "base": "https://seller.shopee.cn/",
        "ranks": ["商品榜"],
        "detail": ["售价", "销量", "转化"],
        "note": "自有店铺数据；竞品榜需第三方工具。",
    },
}


def _now() -> float:
    return time.time()


def _read_state() -> Dict[str, Any]:
    try:
        if STATE_PATH.exists():
            raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
    except Exception as e:
        swallow.note("data_source:_read_state", e)
    return {}


def _write_state(data: Dict[str, Any]) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(STATE_PATH)
    except Exception as e:
        swallow.note("data_source:_write_state", e)


def probe(key: str, timeout: float = 8.0) -> Dict[str, Any]:
    """对一个平台做一次真实请求。返回能不能通、耗时、状态码；不通也说清原因。"""
    src = SOURCES.get(key)
    if not src:
        return {"key": key, "ok": False, "why": "没有登记这个数据源", "at": _now()}
    url = str(src.get("base") or "")
    out: Dict[str, Any] = {
        "key": key,
        "url": url,
        "ok": False,
        "status": 0,
        "ms": 0,
        "why": "",
        "at": _now(),
    }
    t0 = time.perf_counter()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "text/html,*/*"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read(2048)
            out["status"] = int(getattr(resp, "status", 200) or 200)
        out["ok"] = out["status"] < 400
        out["why"] = "" if out["ok"] else "HTTP %d" % out["status"]
    except urllib.error.HTTPError as e:
        out["status"] = int(getattr(e, "code", 0) or 0)
        out["why"] = "HTTP %d，通常是需要登录或被拦" % out["status"]
    except Exception as e:
        out["why"] = type(e).__name__ + ": " + str(e)[:80]
    out["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    try:
        state = _read_state()
        state[key] = out
        _write_state(state)
    except Exception as e:
        swallow.note("data_source:probe:save", e)
    app_log.info("data-source", "%s 探测：%s（%sms）%s" % (key, "通" if out["ok"] else "不通", out["ms"], out["why"]))
    return out


def probe_data(key: str, timeout: float = 20.0) -> Dict[str, Any]:
    """能不能真的取到数据（不是首页能不能打开）。这是唯一有意义的判据。

    - 有官方接口的（FastMoss）：真发一次最小请求，通了才算通。
    - 页面类 / 后台类：需要登录态，脚本无法替你验证；
      没验证就是没验证，绝不假设"首页能开 = 数据能拿"。
    """
    src = SOURCES.get(key) or {}
    out: Dict[str, Any] = {
        "key": key,
        "data_ok": False,
        "sample": 0,
        "why": "",
        "at": _now(),
    }
    mode = str(src.get("mode") or "")
    if mode == "api":
        try:
            from . import fastmoss_api

            secret = fastmoss_api.load_key() if key == "fastmoss" else ""
            if not secret:
                out["why"] = "没有配置 API Key（在设置里填，或用环境变量 FASTMOSS_API_KEY）"
            else:
                res = fastmoss_api.test_key(secret)
                out["data_ok"] = bool(res.get("ok"))
                out["sample"] = 1 if out["data_ok"] else 0
                out["why"] = "" if out["data_ok"] else "接口返回异常"
        except Exception as e:
            out["why"] = type(e).__name__ + ": " + str(e)[:90]
    elif mode == "page":
        out["why"] = "页面类数据源需要登录态，未登录无法验证；配好账号后再测"
    else:
        out["why"] = "后台类数据源需要你的账号登录，脚本无法代为验证"
    try:
        state = _read_state()
        cur = dict(state.get(key) or {})
        cur.update({"data_ok": out["data_ok"], "data_sample": out["sample"]})
        cur["data_at"] = out["at"]
        cur["data_why"] = out["why"]
        state[key] = cur
        _write_state(state)
    except Exception as e:
        swallow.note("data_source:probe_data:save", e)
    app_log.info(
        "data-source",
        "%s 数据探测：%s %s" % (key, "可取" if out["data_ok"] else "取不到", out["why"]),
    )
    return out


def probe_all(keys: Iterable[str] | None = None, timeout: float = 8.0) -> Dict[str, Dict[str, Any]]:
    """按顺序探测多个平台：先看站点通不通，再看数据能不能取。串行是故意的，并发容易触发风控。"""
    out: Dict[str, Dict[str, Any]] = {}
    for k in list(keys or SOURCES.keys()):
        site = probe(k, timeout=timeout)
        data = probe_data(k)
        out[k] = {"site": site, "data": data}
    return out


def capability(key: str) -> Dict[str, Any]:
    """这个平台现在到底能拿到什么。静态登记 + 站点探测 + 数据探测，三者分开看。"""
    src = SOURCES.get(key) or {}
    last = _read_state().get(key) or {}
    fresh = bool(last) and (_now() - float(last.get("at") or 0)) < PROBE_TTL
    data_at = float(last.get("data_at") or 0)
    data_fresh = bool(data_at) and (_now() - data_at) < PROBE_TTL
    return {
        "key": key,
        "name": src.get("name", key),
        "market": src.get("market", ""),
        "mode": src.get("mode", ""),
        "login": bool(src.get("login")),
        "ranks": list(src.get("ranks") or []),
        "detail": list(src.get("detail") or []),
        "probed": bool(last),
        "reachable": bool(last.get("ok")) if fresh else None,
        "status": last.get("status", 0) if fresh else 0,
        "ms": last.get("ms", 0) if fresh else 0,
        "why": last.get("why", "") if fresh else "还没探测过",
        "stale": bool(last) and not fresh,
        "data_probed": bool(data_at),
        "data_ok": bool(last.get("data_ok")) if data_fresh else None,
        "data_sample": int(last.get("data_sample") or 0) if data_fresh else 0,
        "data_why": last.get("data_why", "") if data_fresh else "还没做数据探测",
        "note": src.get("note", ""),
    }


def can_show_numbers(key: str) -> Tuple[bool, str]:
    """能不能在界面上显示这个平台的数字。唯一判据：最近一次「数据探测」通过。"""
    cap = capability(key)
    if not cap["data_probed"]:
        return False, "未做数据探测"
    if cap["data_ok"] is None:
        return False, "数据探测结果已过期（超过 6 小时），请重测"
    if not cap["data_ok"]:
        return False, "取不到真实数据：%s" % (cap["data_why"] or "原因未知")
    return True, "数据可取（样本 %d 条）" % cap["data_sample"]


_REQUIRED = ("平台", "商品ID", "抓取时间")

# 同一件事在不同层叫不同的名字：抓取层写「抓取时间」，选品库列叫「采集时间」，
# 所以闸门必须认别名，否则一条真数据也会被当成没出处剔掉。
_PROVENANCE_ALIASES = {
    "平台": ("平台", "platform"),
    "商品ID": ("商品ID", "商品id", "product_id", "product_key"),
    "抓取时间": ("抓取时间", "采集时间", "最近采集时间", "observed_at", "fetched_at"),
    "来源": ("来源", "source", "采集方式", "采集来源"),
}


def _pick(row: Dict[str, Any], field: str) -> str:
    for name in _PROVENANCE_ALIASES.get(field, (field,)):
        value = row.get(name)
        if value is not None and str(value).strip() and str(value).strip() != "0":
            return str(value).strip()
    return ""


def provenance_gap(row: Dict[str, Any]) -> List[str]:
    """这条数据缺哪些出处字段。空列表＝出处齐全。不抛异常。"""
    if not isinstance(row, dict):
        return ["平台", "商品ID", "抓取时间"]
    return [f for f in ("平台", "商品ID", "抓取时间") if not _pick(row, f)]


def stamp_provenance(row: Dict[str, Any], gap: List[str] | None = None) -> str:
    """把缺失项写进「数据校验」，让人一眼看到这条数字缺什么，而不是悄悄补 0。"""
    gaps = provenance_gap(row) if gap is None else list(gap)
    if not gaps:
        return str(row.get("数据校验") or "")
    note = "出处缺:" + "/".join(gaps)
    old = str(row.get("数据校验") or "").strip().strip("；;")
    if note in old:
        return old
    return (old + "；" + note).strip("；; ") if old else note


def require_valid_rows(rows: Iterable[Dict[str, Any]], key: str = "") -> Tuple[List[Dict[str, Any]], int]:
    """只留「有出处」的行：平台、商品 ID、抓取时间缺一不可。返回 (保留, 剔掉数)。"""
    kept: List[Dict[str, Any]] = []
    dropped = 0
    for row in rows or []:
        if not isinstance(row, dict):
            dropped += 1
            continue
        if provenance_gap(row):
            dropped += 1
            continue
        if key and not _pick(row, "来源"):
            dropped += 1
            continue
        kept.append(row)
    if dropped:
        app_log.warn("data-source", "剔掉 %d 条没有出处的数据（平台/商品ID/抓取时间缺失）" % dropped)
    return kept, dropped


def strict_gate() -> bool:
    """是否把「缺出处」从标注升级为拦截。默认关，配置里显式打开才生效。

    默认关的理由：真拦住会让一整批数据都进不来，你反而看不到到底缺在哪。
    先跑一段时间看缺口比例，再决定要不要开。
    """
    try:
        from .config import load_config
        cfg = load_config() or {}
        node = cfg.get("data_source") or {}
        if isinstance(node, dict):
            value = node.get("strict_gate")
            if isinstance(value, bool):
                return value
            return str(value or "").strip().lower() in ("1", "true", "yes", "on")
    except Exception:
        return False
    return False


def should_block(row: Dict[str, Any]) -> Tuple[bool, str]:
    """严格模式下要不要真的丢掉这条。只丢「连是什么商品都认不出」的行。

    有标题没 ID 也不丢：标题+店铺还能定位，只是标一句出处缺。
    """
    gap = provenance_gap(row)
    if not gap:
        return False, ""
    if not isinstance(row, dict):
        return True, "不是一条数据（类型错误），无法定位商品"
    has_title = bool(str(row.get("标题") or "").strip())
    if "商品ID" in gap and not has_title:
        return True, "无商品ID且无标题，无法定位商品"
    return False, ""


def table() -> List[Dict[str, Any]]:
    """给报告/界面用的一张表：每个平台能不能跑、缺什么。"""
    out = []
    for k in SOURCES:
        cap = capability(k)
        ok, why = can_show_numbers(k)
        cap["usable"] = ok
        cap["reason"] = why
        out.append(cap)
    return out


def summary() -> str:
    rows = table()
    ok = [r["name"] for r in rows if r["usable"]]
    no = [r["name"] for r in rows if not r["usable"]]
    return "数据源：%d 个可显示真实数字（%s）；%d 个未接通（%s）" % (
        len(ok),
        "、".join(ok) or "无",
        len(no),
        "、".join(no) or "无",
    )