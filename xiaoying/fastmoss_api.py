# -*- coding: utf-8 -*-
"""FastMoss 官方 OpenAPI 接入（小莹内置浏览器 / 流程节点共用）。

官方接口文档：https://developers.fastmoss.com/docs/product/v1/search
- 地址：https://openapi.fastmoss.com
- 认证：Authorization: Bearer <client_secret>
- 商品搜索：POST /product/v1/search

API Key 只保存在本机 runtime/fastmoss_api.json，不会写日志、不会外发。
"""
from __future__ import annotations

import csv
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import ROOT
from . import secret_vault
from . import __version__

RUNTIME = ROOT / "runtime"
KEY_PATH = RUNTIME / "fastmoss_api.json"
BASE_URL = "https://openapi.fastmoss.com"
SEARCH_PATH = "/product/v1/search"
RANK_PATHS = {
    "销量榜": "/product/v1/rank/topSelling",
    "新品榜": "/product/v1/rank/newListed",
}
REGIONS = ["MY", "US", "GB", "ID", "VN", "TH", "PH", "SG", "ES", "MX", "DE", "FR", "IT", "BR", "JP"]
ORDER_FIELDS = {
    "day7_units_sold": "近7天销量",
    "day7_gmv": "近7天销售额",
    "commission_rate": "佣金比例",
    "total_units_sold": "总销量",
    "total_gmv": "总销售额",
    "creator_count": "关联达人数",
}


class FastMossApiError(RuntimeError):
    pass


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _clean_key(raw: str) -> str:
    key = str(raw or "").strip()
    if key.lower().startswith("bearer "):
        key = key[7:].strip()
    return key


def load_key() -> str:
    env = _clean_key(os.environ.get("FASTMOSS_API_KEY", ""))
    if env:
        return env
    data = _read_json(KEY_PATH)
    raw = data.get("client_secret", "")
    if not raw:
        return ""
    if secret_vault.is_sealed(raw):
        try:
            return _clean_key(secret_vault.unseal_text(raw))
        except Exception:
            return ""
    # 兼容旧版本明文 Key：读到即迁移，不把明文继续留在磁盘上。
    key = _clean_key(raw)
    if key:
        try:
            _write_json(KEY_PATH, {
                "client_secret": secret_vault.seal_text(key),
                "updated": data.get("updated") or time.strftime("%Y-%m-%d %H:%M:%S"),
                "storage": "dpapi",
            })
        except Exception:
            pass
    return key


def save_key(raw: str) -> Dict[str, Any]:
    key = _clean_key(raw)
    if len(key) < 8:
        raise FastMossApiError("API Key 太短，请粘贴完整的 client_secret")
    try:
        sealed = secret_vault.seal_text(key)
    except Exception as exc:
        raise FastMossApiError(f"DPAPI 加密失败，已拒绝明文落盘：{exc}") from exc
    _write_json(KEY_PATH, {
        "client_secret": sealed,
        "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "storage": "dpapi",
    })
    return status()


def clear_key() -> Dict[str, Any]:
    try:
        KEY_PATH.unlink()
    except Exception:
        pass
    return status()


def mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return key[:2] + "****"
    return key[:4] + "****" + key[-4:]


def status() -> Dict[str, Any]:
    key = load_key()
    return {
        "ok": True,
        "configured": bool(key),
        "masked": mask_key(key),
        "key_path": str(KEY_PATH),
        "storage": "dpapi",
        "base_url": BASE_URL,
        "regions": REGIONS,
        "order_fields": ORDER_FIELDS,
    }


def _num(value: Any) -> float:
    text = str(value or "").replace(",", "").replace("\u00a0", "").strip()
    mult = 1.0
    for unit, factor in (("亿", 1e8), ("万", 1e4), ("千", 1e3)):
        if unit in text:
            mult = factor
            break
    m = re.search(r"-?[0-9]+(?:\.[0-9]+)?", text)
    try:
        return float(m.group(0)) * mult if m else 0.0
    except Exception:
        return 0.0


def _commission_rate(value: Any) -> float:
    text = str(value or "")
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)", text)
    return float(m.group(1)) if m else 0.0


def _blank_num(value: Any) -> bool:
    """接口字段是否缺失/占位：None、空串、--/-、无数字都算缺失。

    与网页路径口径一致：缺失留空（None），不能落 0，避免把缺数据误读成真实零销量/零达人。
    """
    if value is None:
        return True
    text = str(value or "").replace(",", "").replace("\u00a0", "").strip()
    if not text or text in ("--", "-", "—", "N/A", "n/a"):
        return True
    return re.search(r"-?[0-9]+(?:\.[0-9]+)?", text) is None


def _int_or_blank(value: Any):
    return "" if _blank_num(value) else int(_num(value))


def _float_or_blank(value: Any, ndigits: int = 2):
    return "" if _blank_num(value) else round(_num(value), ndigits)


def _category_text(category: Any) -> str:
    if not isinstance(category, dict):
        return str(category or "")
    parts: List[str] = []
    for key in ("l1", "l2", "l3"):
        node = category.get(key) or {}
        name = node.get("name") if isinstance(node, dict) else ""
        if name:
            parts.append(str(name))
    return " > ".join(parts)


def normalize_product(item: Dict[str, Any], region: str = "MY") -> Dict[str, Any]:
    price_text = str(item.get("price") or "")
    price = _num(price_text)
    commission = _commission_rate(item.get("commission_rate"))
    # 销量/GMV/达人：接口没返回就留空（None→""），不补 0，避免缺数据被当成真实零值。
    day7_sold = _int_or_blank(item.get("day7_units_sold"))
    day7_gmv = _float_or_blank(item.get("day7_gmv"))
    total_sold = _int_or_blank(item.get("total_units_sold"))
    total_gmv = _float_or_blank(item.get("total_gmv"))
    creators = _int_or_blank(item.get("creator_count"))
    shop = item.get("shop") if isinstance(item.get("shop"), dict) else {}
    shop_sales = _int_or_blank(shop.get("total_units_sold"))
    # 单件佣金/佣金池：价格或佣金缺失时不强行估算，留空，不产出虚假单件佣金。
    unit_comm = round(price * commission / 100.0, 2) if price and commission else ""
    day7_pool = (round(day7_gmv * commission / 100.0, 2)
                 if isinstance(day7_gmv, (int, float)) and commission else "")
    return {
        "商品ID": str(item.get("product_id") or ""),
        "标题": str(item.get("title") or ""),
        "地区": str(item.get("region") or region),
        "售价": price_text,
        "售价数值": round(price, 2) if price_text.strip() else "",
        "类目": _category_text(item.get("category")),
        "评分": round(_num(item.get("product_rating")), 2) if not _blank_num(item.get("product_rating")) else "",
        "佣金比例": commission if not _blank_num(item.get("commission_rate")) else "",
        "单件佣金估算": unit_comm,
        "店铺": str(shop.get("name") or ""),
        "店铺ID": str(shop.get("seller_id") or ""),
        "店铺销量": shop_sales,
        "近7天销量": day7_sold,
        "近7天销售额": day7_gmv,
        "总销量": total_sold,
        "总销售额": total_gmv,
        "关联达人数": creators,
        "近7天佣金池估算": day7_pool,
        "选品分": "",
        "商品链接": str(item.get("fastmoss_url") or (f"https://www.fastmoss.com/zh/e-commerce/detail/{item.get('product_id')}" if item.get("product_id") else "")),
        "TikTok链接": str(item.get("tiktok_url") or ""),
        "数据源": "FastMoss OpenAPI",
    }


def _post(path: str, payload: Dict[str, Any], key: str, timeout: float = 30.0,
          retries: int = 2) -> Dict[str, Any]:
    """POST OpenAPI，对可重试错误做有限次指数退避。

    重试：429 限流、5xx 服务端、URLError 网络抖动 / 超时、返回非 JSON。
    不重试：401 / 403（凭据或权限问题，重试无意义）、其它 4xx、业务 code 报错。
    """
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_exc: Optional[Exception] = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            BASE_URL + path,
            data=raw,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": "Bearer " + key,
                "User-Agent": f"XiaoyingAI/{__version__} (+Windows; FastMoss OpenAPI)",
            },
        )
        body = ""
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
            data = json.loads(body)
            if not isinstance(data, dict):
                raise FastMossApiError("FastMoss 返回格式异常")
            if data.get("code") not in (0, "0", None):
                msg = data.get("message") or data.get("msg") or data.get("error") or f"code={data.get('code')}"
                raise FastMossApiError(f"FastMoss 接口错误：{msg}")
            return data
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            try:
                data = json.loads(body)
            except Exception:
                data = {}
            msg = data.get("message") or data.get("msg") or body[:200] or f"HTTP {e.code}"
            if e.code == 401:
                msg = "API Key 无效或已过期（401）：请到 FastMoss 控制台重新复制 client_secret"
            elif e.code == 403:
                msg = "当前套餐/权限不允许该接口（403）：请确认已开通 OpenAPI 试用或套餐"
            elif e.code == 429:
                msg = "请求太频繁（429）：稍等几秒再试"
            last_exc = FastMossApiError(str(msg))
            if (e.code == 429 or 500 <= e.code < 600) and attempt < retries:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise last_exc from None
        except urllib.error.URLError as e:
            last_exc = FastMossApiError(f"连不上 FastMoss OpenAPI：{e.reason}")
            if attempt < retries:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise last_exc from None
        except ValueError:
            last_exc = FastMossApiError("FastMoss 返回的不是 JSON：" + body[:200])
            if attempt < retries:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise last_exc from None
    raise last_exc or FastMossApiError("请求失败")


def search_products(keywords: str, region: str = "MY", pagesize: int = 10,
                    orderby: str = "day7_units_sold", page: int = 1,
                    key: str = "", timeout: float = 30.0) -> Dict[str, Any]:
    """调用官方 /product/v1/search，返回统一商品字典列表。"""
    secret = _clean_key(key) or load_key()
    if not secret:
        raise FastMossApiError(
            "还没有配置 FastMoss API Key。请在浏览器里的「FastMoss API 控制台」粘贴 client_secret，"
            "或设置环境变量 FASTMOSS_API_KEY。"
        )
    region = (str(region or "MY").strip().upper() or "MY")
    pagesize = max(1, min(100, int(pagesize or 10)))
    page = max(1, int(page or 1))
    orderby = str(orderby or "day7_units_sold").strip()
    if orderby not in ORDER_FIELDS:
        orderby = "day7_units_sold"
    payload = {
        "keywords": str(keywords or "").strip(),
        "filter": {"region": region},
        "orderby": [{"field": orderby, "order": "desc"}],
        "page": page,
        "pagesize": pagesize,
    }
    data = _post(SEARCH_PATH, payload, secret, timeout=timeout)
    body = data.get("data") if isinstance(data.get("data"), dict) else {}
    rows = body.get("list") if isinstance(body.get("list"), list) else []
    products = [normalize_product(x, region) for x in rows if isinstance(x, dict)]
    return {
        "ok": True,
        "keywords": payload["keywords"],
        "region": region,
        "page": page,
        "pagesize": pagesize,
        "orderby": orderby,
        "total": int(_num(body.get("total"))),
        "count": len(products),
        "products": products,
        "request_id": data.get("request_id", ""),
        "raw_code": data.get("code"),
    }


def rank_products(rank_type: str = "销量榜", region: str = "MY",
                  category_id: str = "", pagesize: int = 100, page: int = 1,
                  date_start: str = "", date_end: str = "", key: str = "",
                  timeout: float = 30.0) -> Dict[str, Any]:
    """官方商品榜：/product/v1/rank/topSelling 与 /newListed。

    page*pagesize <= 500；pagesize <= 100。用于“额度模式”的顺序榜单拉取。
    """
    secret = _clean_key(key) or load_key()
    if not secret:
        raise FastMossApiError("未配置 FastMoss API Key，无法使用额度模式")
    path = RANK_PATHS.get(str(rank_type or "").strip())
    if not path:
        raise FastMossApiError(f"官方榜单暂不支持：{rank_type}")
    region = (str(region or "MY").strip().upper() or "MY")
    pagesize = max(1, min(100, int(pagesize or 100)))
    page = max(1, int(page or 1))
    if page * pagesize > 500:
        raise FastMossApiError("官方榜单最多取到 500 名（page × pagesize ≤ 500）")
    filters: Dict[str, Any] = {"region": region}
    if category_id:
        filters["category_id"] = str(category_id)
    if date_start and date_end:
        filters["date_info"] = {"start_date": date_start, "end_date": date_end}
    data = _post(path, {"filter": filters, "page": page, "pagesize": pagesize}, secret, timeout=timeout)
    body = data.get("data") if isinstance(data.get("data"), dict) else {}
    rows = body.get("list") if isinstance(body.get("list"), list) else []
    products = [normalize_product(x, region) for x in rows if isinstance(x, dict)]
    return {
        "ok": True,
        "rank_type": rank_type,
        "region": region,
        "page": page,
        "pagesize": pagesize,
        "total": int(_num(body.get("total"))),
        "count": len(products),
        "products": products,
        "request_id": data.get("request_id", ""),
    }


def fetch_categories(region: str = "MY", key: str = "", timeout: float = 20.0) -> Dict[str, Any]:
    """读取官方一级类目树，用于把中文一级类目映射成 category_id。"""
    secret = _clean_key(key) or load_key()
    if not secret:
        return {"ok": False, "categories": [], "error": "未配置 API Key"}
    try:
        data = _post("/product/v1/category", {"filter": {"region": str(region or "MY").upper()}}, secret, timeout=timeout)
    except FastMossApiError as e:
        return {"ok": False, "categories": [], "error": str(e)}
    body = data.get("data") if isinstance(data.get("data"), dict) else {}
    rows = body.get("list") if isinstance(body.get("list"), list) else (data.get("data") if isinstance(data.get("data"), list) else [])
    out: List[Dict[str, str]] = []

    def walk(items: Any, depth: int = 1) -> None:
        for it in items if isinstance(items, list) else []:
            if not isinstance(it, dict):
                continue
            name = str(it.get("name") or it.get("category_name") or "")
            cid = str(it.get("category_id") or it.get("id") or "")
            if name and cid:
                out.append({"name": name, "id": cid, "level": str(depth)})
            for k in ("children", "sub", "list"):
                if isinstance(it.get(k), list):
                    walk(it.get(k), depth + 1)

    walk(rows)
    return {"ok": True, "categories": out}


def export_csv(products: List[Dict[str, Any]], path: str = "") -> str:
    if not products:
        raise FastMossApiError("没有可导出的商品")
    out = Path(path) if path else (RUNTIME / time.strftime("fastmoss_api_%Y%m%d_%H%M%S.csv"))
    if not out.is_absolute():
        text = str(out).replace("/", "\\").lower()
        out = (ROOT / out) if text.startswith("runtime\\") else (RUNTIME / out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fields = list(products[0].keys())
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(products)
    return str(out)


def test_key(key: str = "") -> Dict[str, Any]:
    """用最小请求验证 Key 是否可用（不消耗搜索额度太多）。"""
    secret = _clean_key(key) or load_key()
    if not secret:
        raise FastMossApiError("还没有配置 FastMoss API Key")
    data = _post("/product/v1/category", {}, secret, timeout=20)
    return {"ok": True, "code": data.get("code"), "request_id": data.get("request_id", "")}



