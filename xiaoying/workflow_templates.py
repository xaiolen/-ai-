# -*- coding: utf-8 -*-
"""高频选品流程模板库（S1 工具链固化编排）。

背景：原子动作集与 Runner 编排引擎已具备（顺序 / IF / 循环 / 重试 / 幂等 / 检查点），
但高频跨境选品链路此前要靠模型逐步现场拼节点，3B 底座容易拆错、漏步。这里把反复要跑的
链路固化成确定性 Step 序列：模板只负责「选哪条链路、填什么参数」，具体动作仍交现有
Runner / OP_MAP 执行，模型只在选模板、填参数这一层做分流判断，不再逐节点编排。

纯本地、无外部副作用：build 只生成 Step 对象，不联网、不操作屏幕，可离线自检。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from .ops import OP_MAP
from .workflow import Step, Workflow

# ---- 模板参数默认值（与各原子节点默认口径对齐）----
_DEFAULTS: Dict[str, str] = {
    "keywords": "car phone holder",
    "region": "MY",
    "pagesize": "20",
    "orderby": "day7_units_sold",
    "max": "30",
    "top": "10",
    "commission_min": "0",
    "price_min": "0",
    "price_max": "0",
    "sales7_min": "0",
    "gmv7_min": "0",
    "sort_by": "近7天GMV",
    "wait": "25",
    "wait_text": "商品",
}

# 合法地区枚举（FastMoss 在售站点 + 俄区/国内兜底）。非法地区回落默认，不拼进 URL。
REGIONS = ["MY", "US", "ID", "GB", "VN", "TH", "PH", "ES", "MX", "DE", "FR",
           "IT", "BR", "JP", "SG", "RU", "CN"]

# 排序依据合法值（对齐 product_clean 节点实读口径）。
SORT_OPTIONS = ["近7天GMV", "近7天销量", "佣金估算", "售价下限", "带货达人数"]

# 数值/整数字段的合法区间（含端点）；越界或解析失败回落默认值。
_PCT_KEYS = {"commission_min"}
_NUM_KEYS = {"price_min", "price_max", "sales7_min", "gmv7_min"}
_INT_KEYS = {"pagesize", "max", "top", "wait"}
_NUM_RANGE: Dict[str, tuple] = {
    "commission_min": (0.0, 100.0),
    "price_min": (0.0, 100000.0),
    "price_max": (0.0, 100000.0),
    "sales7_min": (0.0, 1e9),
    "gmv7_min": (0.0, 1e9),
}
_INT_RANGE: Dict[str, tuple] = {
    "pagesize": (1, 200),
    "max": (1, 500),
    "top": (0, 500),
    "wait": (1, 120),
}

# 参数表单定义（供后续积木页「从模板新建」渲染；本轮先暴露接口，UI 挂载属下一批）。
PARAM_FIELDS: Dict[str, Dict[str, Any]] = {
    "keywords": {"label": "搜索关键词", "type": "text", "default": _DEFAULTS["keywords"],
                 "hint": "商品搜索词；多关键词轮询模板里用逗号分隔，如 phone holder, car mount"},
    "region": {"label": "地区", "type": "enum", "default": _DEFAULTS["region"],
               "options": REGIONS, "hint": "MY / US / JP / RU / CN 等"},
    "pagesize": {"label": "每页数量", "type": "int", "default": _DEFAULTS["pagesize"]},
    "orderby": {"label": "排序字段", "type": "text", "default": _DEFAULTS["orderby"]},
    "max": {"label": "最多提取商品", "type": "int", "default": _DEFAULTS["max"]},
    "top": {"label": "只留前 N 条", "type": "int", "default": _DEFAULTS["top"], "hint": "0=全部"},
    "commission_min": {"label": "佣金≥(%)", "type": "pct", "default": _DEFAULTS["commission_min"]},
    "price_min": {"label": "价格≥", "type": "num", "default": _DEFAULTS["price_min"]},
    "price_max": {"label": "价格≤", "type": "num", "default": _DEFAULTS["price_max"]},
    "sales7_min": {"label": "近7天销量≥", "type": "num", "default": _DEFAULTS["sales7_min"]},
    "gmv7_min": {"label": "近7天GMV≥", "type": "num", "default": _DEFAULTS["gmv7_min"]},
    "sort_by": {"label": "排序依据", "type": "enum", "default": _DEFAULTS["sort_by"],
                "options": SORT_OPTIONS},
    "wait": {"label": "打开后等待(秒)", "type": "int", "default": _DEFAULTS["wait"]},
    "wait_text": {"label": "等待页面文字", "type": "text", "default": _DEFAULTS["wait_text"]},
}


def _to_num(raw: str, lo: float, hi: float, default: float) -> float:
    try:
        v = float(str(raw or "").strip().replace(",", ""))
    except Exception:
        return default
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def _to_int(raw: str, lo: int, hi: int, default: int) -> int:
    try:
        v = int(round(float(str(raw or "").strip().replace(",", ""))))
    except Exception:
        return default
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def normalize_params(params: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """规整模板参数：枚举白名单回落、数值/整数区间 clamp、价格区间反向纠正。

    纯本地、无外部副作用；非法输入不抛错，回落默认值并 clamp，保证 build 可闭环。
    返回规整后的字符串字典（与 _DEFAULTS 键对齐）。
    """
    raw = params or {}
    out: Dict[str, str] = {}

    region = str(raw.get("region") or "").strip().upper()
    out["region"] = region if region in REGIONS else _DEFAULTS["region"]

    sort_by = str(raw.get("sort_by") or "").strip()
    out["sort_by"] = sort_by if sort_by in SORT_OPTIONS else _DEFAULTS["sort_by"]

    for key in _PCT_KEYS:
        lo, hi = _NUM_RANGE[key]
        out[key] = f"{_to_num(raw.get(key), lo, hi, float(_DEFAULTS[key])):g}"
    for key in _NUM_KEYS:
        lo, hi = _NUM_RANGE[key]
        out[key] = f"{_to_num(raw.get(key), lo, hi, float(_DEFAULTS[key])):g}"
    for key in _INT_KEYS:
        lo, hi = _INT_RANGE[key]
        out[key] = str(_to_int(raw.get(key), lo, hi, int(_DEFAULTS[key])))

    # 价格区间反向纠正：下限高于上限时交换，避免清洗段筛不出结果。
    pmin = float(out["price_min"] or 0)
    pmax = float(out["price_max"] or 0)
    if pmin > pmax > 0:
        out["price_min"], out["price_max"] = out["price_max"], out["price_min"]

    for key in ("keywords", "orderby", "wait_text"):
        v = str(raw.get(key) or "").strip()
        out[key] = v if v else _DEFAULTS[key]
    return out


def _clean(params: Optional[Dict[str, Any]]) -> Dict[str, str]:
    return normalize_params(params)


def _clean_steps(f: Dict[str, str], source: str, platform: str) -> List[Step]:
    """整理筛选 + 导出收尾段；各条采集链路共用。"""
    return [
        Step(type="product_clean", name="整理去重与筛选", params={
            "source": source, "platform": platform, "market": f["region"],
            "keyword": "", "commission_min": f["commission_min"],
            "price_min": f["price_min"], "price_max": f["price_max"],
            "sales7_min": f["sales7_min"], "gmv7_min": f["gmv7_min"],
            "sort_by": f["sort_by"], "top": f["top"], "save_to": "products_clean",
        }),
        Step(type="log", name="完成提示", params={
            "message": "选品整理完成：结果见 products_clean 变量与 runtime/products 下 CSV/JSON",
        }),
    ]


def _browser_steps(f: Dict[str, str], url: str) -> List[Step]:
    """内置浏览器采集段：打开 → 等待列表 → 提取商品。"""
    return [
        Step(type="browser_open", name="打开内置浏览器",
             params={"url": url, "wait": f["wait"]}),
        Step(type="browser_wait", name="等待商品列表加载",
             params={"text": f["wait_text"], "timeout": "20"}),
        Step(type="browser_products", name="提取商品数据",
             params={"keyword": f["keywords"], "max": f["max"], "save_to": "products"}),
    ]


def _build_api(params: Optional[Dict[str, Any]]) -> List[Step]:
    f = _clean(params)
    steps: List[Step] = [
        Step(type="fastmoss_api_status", name="检查 FastMoss API Key", params={}),
        Step(type="fastmoss_api_search", name="API 搜索商品", params={
            "keywords": f["keywords"], "region": f["region"],
            "pagesize": f["pagesize"], "orderby": f["orderby"], "save_to": "products",
        }),
    ]
    steps.extend(_clean_steps(f, source="products", platform="FastMoss"))
    return steps


def _build_browser(params: Optional[Dict[str, Any]]) -> List[Step]:
    f = _clean(params)
    url = (f"https://www.fastmoss.com/zh/e-commerce/search"
           f"?region={quote(f['region'])}&words={quote(f['keywords'])}")
    steps = _browser_steps(f, url)
    steps.extend(_clean_steps(f, source="products", platform="FastMoss"))
    return steps


def _build_data_site(params: Optional[Dict[str, Any]], platform: str, url: str) -> List[Step]:
    """第三方数据站榜单采集：榜单 URL 不带关键词，关键词仅用于提取阶段标题匹配。"""
    f = _clean(params)
    f["region"] = str((params or {}).get("region") or "CN")
    steps = _browser_steps(f, url)
    steps.extend(_clean_steps(f, source="products", platform=platform))
    return steps


def _build_1688(params: Optional[Dict[str, Any]]) -> List[Step]:
    """1688 货源比价：关键词搜索采购价，作为上游货源对照；市场默认 CN。"""
    f = _clean(params)
    f["region"] = "CN"
    url = f"https://s.1688.com/selloffer/offer_search.htm?keywords={quote(f['keywords'])}"
    steps = _browser_steps(f, url)
    steps.extend(_clean_steps(f, source="products", platform="1688"))
    return steps


# 多关键词轮询：单次模板最多展开的词数（避免流程过长 / 浏览器重复打开过多）。
_MAX_KEYWORDS = 8


def _split_keywords(raw: str) -> List[str]:
    """按逗号/顿号/分号/换行拆分搜索词；英文短语内的空格保留在词内，词数超上限截断。"""
    parts = re.split(r"[,，、;；\n]+", str(raw or ""))
    return [p.strip() for p in parts if p.strip()][:_MAX_KEYWORDS]


def _build_multi_keyword(params: Optional[Dict[str, Any]]) -> List[Step]:
    """多关键词轮询：逐词打开 FastMoss 搜索、各自提取到独立变量，末尾合并去重后再整理筛选。

    引擎目前没有「遍历列表逐项换参」的注册节点，这里在模板层确定性展开成 N 段采集段，
    用 merge_lists 合并；纯本地 build，不联网、不操作屏幕。
    """
    f = _clean(params)
    kws = _split_keywords(f["keywords"]) or [f["keywords"]]
    steps: List[Step] = []
    sources: List[str] = []
    for i, kw in enumerate(kws, start=1):
        save_to = f"products_{i}"
        sources.append(save_to)
        url = (f"https://www.fastmoss.com/zh/e-commerce/search"
               f"?region={quote(f['region'])}&words={quote(kw)}")
        steps.append(Step(type="browser_open", name=f"打开关键词：{kw}",
                          params={"url": url, "wait": f["wait"]}))
        steps.append(Step(type="browser_wait", name=f"等待「{kw}」列表加载",
                          params={"text": f["wait_text"], "timeout": "20"}))
        steps.append(Step(type="browser_products", name=f"提取「{kw}」商品",
                          params={"keyword": kw, "max": f["max"], "save_to": save_to}))
    steps.append(Step(type="merge_lists", name="合并多关键词结果",
                      params={"sources": ",".join(sources), "save_to": "products",
                              "dedupe": "true"}))
    steps.extend(_clean_steps(f, source="products", platform="FastMoss"))
    return steps


# 模板注册表：build 接收参数字典，返回 Step 列表。
TEMPLATES: List[Dict[str, Any]] = [
    {
        "key": "api_product_scan",
        "name": "FastMoss API 关键词选品",
        "category": "跨境选品",
        "desc": "API 直连搜索 → 整理去重筛选 → 导出 CSV/JSON；不依赖浏览器登录态，需配 FastMoss Key。",
        "params": ["keywords", "region", "pagesize", "orderby", "commission_min",
                   "price_min", "price_max", "sales7_min", "gmv7_min", "sort_by", "top"],
        "build": _build_api,
    },
    {
        "key": "browser_product_scan",
        "name": "内置浏览器榜单采集",
        "category": "跨境选品",
        "desc": "内置浏览器打开榜单 → 等待加载 → 提取商品 → 整理筛选；需在内置浏览器已登录 FastMoss。",
        "params": ["keywords", "region", "max", "wait", "wait_text", "commission_min",
                   "price_min", "price_max", "sales7_min", "gmv7_min", "sort_by", "top"],
        "build": _build_browser,
    },
    {
        "key": "feigua_scan",
        "name": "飞瓜商品榜采集",
        "category": "国内选品",
        "desc": "内置浏览器打开飞瓜数据 → 等待加载 → 提取商品 → 整理筛选；需飞瓜会员登录，SPU 销售榜/类目路径可在打开节点改 URL。",
        "params": ["keywords", "region", "max", "wait", "wait_text", "commission_min",
                   "price_min", "price_max", "sales7_min", "gmv7_min", "sort_by", "top"],
        "build": lambda p: _build_data_site(
            p, "飞瓜", "https://dy.feigua.cn/home/Product"),
    },
    {
        "key": "kaogujia_scan",
        "name": "考古加好货库采集",
        "category": "国内选品",
        "desc": "内置浏览器打开考古加 → 等待加载 → 提取商品 → 整理筛选；需考古加会员登录，抖音好货商品库路径可在打开节点改 URL。",
        "params": ["keywords", "region", "max", "wait", "wait_text", "commission_min",
                   "price_min", "price_max", "sales7_min", "gmv7_min", "sort_by", "top"],
        "build": lambda p: _build_data_site(
            p, "考古加", "https://www.kaogujia.com/"),
    },
    {
        "key": "ali1688_scan",
        "name": "1688 货源比价采集",
        "category": "货源对照",
        "desc": "内置浏览器打开 1688 关键词搜索 → 等待加载 → 提取供货价 → 整理筛选；作为上游采购价对照，佣金/销量阈值不适用可留 0。",
        "params": ["keywords", "region", "max", "wait", "wait_text",
                   "price_min", "price_max", "sort_by", "top"],
        "build": _build_1688,
    },
    {
        "key": "multi_keyword_scan",
        "name": "多关键词轮询选品",
        "category": "跨境选品",
        "desc": "多个搜索词用逗号分隔，逐词打开 FastMoss 搜索并提取，合并去重后统一整理筛选；需内置浏览器已登录 FastMoss，单次最多 8 个词。",
        "params": ["keywords", "region", "max", "wait", "wait_text", "commission_min",
                   "price_min", "price_max", "sales7_min", "gmv7_min", "sort_by", "top"],
        "build": _build_multi_keyword,
    },
]


def list_templates() -> List[Dict[str, Any]]:
    """返回可展示的模板清单（不含内部 build 函数）。"""
    out: List[Dict[str, Any]] = []
    for t in TEMPLATES:
        fields = [PARAM_FIELDS[k] for k in t["params"] if k in PARAM_FIELDS]
        out.append({"key": t["key"], "name": t["name"], "category": t["category"],
                     "desc": t["desc"], "params": fields})
    return out


def get_template(key: str) -> Optional[Dict[str, Any]]:
    key = str(key or "").strip()
    return next((t for t in TEMPLATES if t["key"] == key), None)


# ---- 自然语言 → 模板的确定性关键词分流（纯本地、不调模型）----
# 每条规则：模板 key -> 命中关键词（小写子串，包含即命中）。平台专属词优先，
# 通用选品词兜底；都不命中返回 None，交回对话/执行路由。
_TEMPLATE_KEYWORDS: List[tuple] = [
    ("ali1688_scan", ["1688", "阿里巴巴", "货源", "拿货价", "采购价", "批发价", "供货价"]),
    ("feigua_scan", ["飞瓜", "feigua"]),
    ("kaogujia_scan", ["考古加", "kaogujia"]),
    ("multi_keyword_scan", ["多关键词", "多个关键词", "轮询", "批量关键词", "多个词"]),
    ("api_product_scan", ["api 选品", "api选品", "接口选品", "fastmoss api", "直连选品"]),
    ("browser_product_scan", ["选品", "找品", "找爆款", "爆款", "商品榜", "采集商品",
                              "采集榜单", "榜单采集", "选爆款", "带货商品", "热门商品"]),
]

# 纯问答/闲聊词：命中则不触发模板分流，避免“飞瓜是什么”被误当成采集指令。
_QUESTION_MARKERS = ("是什么", "怎么", "为什么", "介绍", "说说", "什么是", "谁是", "区别", "好不好")


def match_template_by_text(text: str) -> Optional[str]:
    """按确定性关键词把一句自然语言映射到模板 key；无把握返回 None。

    纯函数：只做小写子串匹配，不联网、不调模型。平台专属词优先于通用选品词；
    句子明显是在提问（是什么/怎么/介绍…）时不触发，避免误开模板弹窗。
    """
    s = str(text or "").strip().lower()
    if not s:
        return None
    if any(m in s for m in _QUESTION_MARKERS):
        return None
    for key, words in _TEMPLATE_KEYWORDS:
        if any(w in s for w in words):
            return key
    return None


def build_workflow(key: str, params: Optional[Dict[str, Any]] = None) -> Workflow:
    """按模板 key 生成确定性 Workflow；模板不存在或节点类型未注册时抛 ValueError。"""
    tpl = get_template(key)
    if tpl is None:
        raise ValueError(f"未知流程模板：{key}")
    steps = tpl["build"](params)
    for st in steps:
        if st.type not in OP_MAP:
            raise ValueError(f"模板「{tpl['name']}」含未注册节点：{st.type}")
    wf = Workflow(name=tpl["name"])
    wf.steps = steps
    return wf
