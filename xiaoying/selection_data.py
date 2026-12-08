# -*- coding: utf-8 -*-
"""小莹半自动选品：平台元数据、商品标准化、AI 评分与导出。

FastMoss 与郑和数据的类目体系不同，不能共用一套类目：
- FastMoss 商品榜基本是一级类目（汽车与摩托车、手机与数码等）；
- 郑和是另一套一级类目（家居用品、厨具、汽车和摩托车相关等）。
"""
from __future__ import annotations

import csv
import json
import re
import time
from pathlib import Path
from urllib.parse import urljoin
from typing import Any, Dict, Iterable, List, Optional

from .config import ROOT
from . import markets, selection_calibration, potential

# 高频数值/文本正则预编译：选品行逐条解析时避免每行重复 re.compile。
_RE_NUM = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
_RE_DIGIT = re.compile(r"[0-9]")
_RE_CJK = re.compile(r"[一-龥]")
_RE_SPACES = re.compile(r"\s+")
_RE_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}.*")
RE_PCT = re.compile(r"([0-9]+(?:\.[0-9]+)?)")
_RE_SHOP_SCORE = re.compile(r"\s*[0-9]\.[0-9]\s*分$")
_RE_LAUNCH_DATE = re.compile(r"首次上架[：:]\s*([0-9]{4}/[0-9]{2}/[0-9]{2})")
_RE_PRICE = re.compile(r"(?:RM|Rp|\$|฿|₫|€|£|¥)\s*[0-9][0-9.,]*(?:\s*-\s*(?:RM|Rp|\$|฿|₫|€|£|¥)?\s*[0-9][0-9.,]*)?")
_RE_LAUNCH_ISO = re.compile(r"上架时间[：:]\s*([0-9]{4}-[0-9]{2}-[0-9]{2})")
# 光秃秃的日期：详情页里日期常单独占一行，前面不带「上架时间」四个字
_RE_DATE_ONLY = re.compile(r"(20[0-9]{2}-[0-9]{2}-[0-9]{2})")
_RE_URL_ID = re.compile(r"/(?:detail|product)/([0-9A-Za-z_-]{6,})")
_RE_TEXT_ID = re.compile(r"(?:商品ID|product_id)[：:\s]*([0-9]{8,})")
_RE_NUM_TOKEN = re.compile(r"[0-9][0-9,]*(?:\.[0-9]+)?")
_RE_RATING = re.compile(r"[0-9]\.[0-9]")
_RE_SKU_PATS = [re.compile(p, re.I) for p in (
    r"SKU(?:数量|数)?[：:\s]*([0-9]+)",
    r"([0-9]+)\s*个\s*(?:SKU|规格)",
)]
_RE_YEN = re.compile(r"[¥￥]")
_RE_YEN_NUM = re.compile(r"[¥￥]\s*[0-9]")

RUNTIME = ROOT / "runtime"
OUTPUT_DIR = RUNTIME / "selection"
IMAGE_DIR = OUTPUT_DIR / "images"

FASTMOSS_COUNTRIES = [
    ("马来西亚", "MY"), ("美国", "US"), ("印度尼西亚", "ID"), ("英国", "GB"),
    ("越南", "VN"), ("泰国", "TH"), ("菲律宾", "PH"),
    ("西班牙", "ES"), ("墨西哥", "MX"), ("德国", "DE"), ("法国", "FR"),
    ("意大利", "IT"), ("巴西", "BR"), ("日本", "JP"), ("新加坡", "SG"),
    ("奥地利", "AT"), ("比利时", "BE"), ("荷兰", "NL"), ("波兰", "PL"),
    ("葡萄牙", "PT"),
]

FASTMOSS_CATEGORIES = [
    "全部", "美妆个护", "女装与女士内衣", "保健", "时尚配件", "运动与户外",
    "手机与数码", "居家日用", "食品饮料", "汽车与摩托车", "男装与男士内衣",
    "收藏品", "玩具和爱好", "厨房用品", "家装建材", "电脑办公", "箱包",
    "鞋靴", "五金工具", "家纺布艺", "家电", "宠物用品", "珠宝与衍生品",
    "图书&杂志&音频", "母婴用品", "家具", "儿童时尚", "穆斯林时尚",
    "二手", "预订和优惠券", "虚拟商品",
]

ZHENGHE_COUNTRIES = [
    ("全球", ""), ("美国", "US"), ("印尼", "ID"), ("英国", "GB"),
    ("菲律宾", "PH"), ("泰国", "TH"), ("马来西亚", "MY"), ("越南", "VN"),
    ("新加坡", "SG"), ("墨西哥", "MX"), ("西班牙", "ES"), ("德国", "DE"),
    ("意大利", "IT"), ("法国", "FR"), ("巴西", "BR"), ("日本", "JP"),
    ("波兰", "PL"), ("荷兰", "NL"), ("比利时", "BE"), ("捷克", "CZ"),
    ("奥地利", "AT"), ("希腊", "GR"), ("葡萄牙", "PT"), ("匈牙利", "HU"),
]

ZHENGHE_CATEGORIES = [
    "全部", "家居用品", "厨具", "家纺布艺", "家用电器", "女装和内衣",
    "穆斯林时尚", "鞋靴", "美妆个护", "手机和电子产品", "电脑和办公设备",
    "宠物用品", "母婴用品", "运动户外", "玩具和爱好", "家具", "工具及五金",
    "家居装修", "汽车和摩托车相关", "时尚配饰", "食品饮料", "健康保健",
    "图书、杂志和音乐", "儿童时尚", "男装与男士内衣", "箱包", "虚拟商品",
    "二手", "收藏品", "珠宝配饰和衍生品", "预约与优惠券",
]

# 飞瓜数据（抖音选品）：国内抖音商品榜，网页流水线，需会员登录。
FEIGUA_BASE = "https://dy.feigua.cn"
_BASE_URL = {"fastmoss": "https://www.fastmoss.com",
             "zhenghe": "https://zhenghedata.com",
             "feigua": FEIGUA_BASE}
FEIGUA_COUNTRIES = [("中国", "CN")]
FEIGUA_RANKS = [
    "商品销量榜", "商品浏览量榜", "热销商品榜", "新品榜",
    "潜力爆品榜", "品牌自营榜", "达人带货榜", "商品投放榜",
]
# 子榜单（成交渠道）：全部 / 直播 / 视频 / 商品卡。各渠道路由待会员态复测。
FEIGUA_SUB_RANKS = ["全部", "直播", "视频", "商品卡"]
FEIGUA_SUB_RANK_PATHS = {}
FEIGUA_CATEGORIES = [
    "全部", "服饰内衣", "鞋靴箱包", "食品饮料", "美妆护肤", "运动户外", "日用百货",
    "家居家纺", "母婴用品", "医药保健", "3C数码", "厨卫家电", "家具建材", "珠宝饰品",
    "玩具乐器", "图书教育", "礼品文创", "生鲜蔬果", "鲜花绿植", "宠物用品", "汽配摩托",
    "钟表配饰", "本地生活", "二手商品", "奢侈品", "原料包装", "其他",
]

# 二级/三级类目：点一级后给出二级，再点二级给出三级；后端按最终选择值筛选。
FASTMOSS_SUBCATEGORIES = {
    "美妆个护": {
        "护肤": ["面部护理", "面膜", "洁面", "防晒", "身体护理"],
        "彩妆": ["唇妆", "眼妆", "底妆", "美甲", "化妆工具"],
        "美发": ["洗发护发", "造型工具", "染发"],
        "香水": ["女士香水", "男士香水", "香氛"],
        "个人护理": ["身体清洁", "剃须", "女性护理", "手部护理"],
        "口腔护理": ["牙膏", "牙刷", "漱口水", "牙齿美白"],
    },
    "女装与女士内衣": {
        "连衣裙": ["长裙", "短裙", "吊带裙"],
        "上衣": ["T恤", "衬衫", "针织衫", "卫衣"],
        "裤装": ["牛仔裤", "休闲裤", "运动裤"],
        "内衣": ["文胸", "内裤", "家居服", "塑身衣"],
        "泳装": ["连体泳衣", "分体泳衣", "泳衣配件"],
        "套装": ["职业套装", "休闲套装", "运动套装"],
    },
    "手机与数码": {
        "手机": ["智能手机", "手机配件", "手机壳", "保护膜"],
        "耳机": ["蓝牙耳机", "头戴耳机", "有线耳机"],
        "智能手表": ["智能手表", "表带", "手表配件"],
        "手机壳": ["硅胶壳", "透明壳", "磁吸壳"],
        "充电器": ["充电头", "数据线", "移动电源", "无线充"],
        "平板电脑": ["平板", "平板保护套", "触控笔"],
    },
    "居家日用": {
        "收纳": ["收纳盒", "收纳架", "衣柜收纳", "桌面收纳"],
        "清洁": ["清洁剂", "清洁工具", "垃圾袋", "抹布"],
        "厨房": ["厨房收纳", "保鲜用品", "烹饪工具"],
        "纸品": ["抽纸", "卷纸", "湿巾"],
        "家纺": ["床品", "毛巾", "地毯", "窗帘"],
    },
    "汽车与摩托车": {
        "车载配件": ["手机支架", "车载充电", "行车记录仪", "车载香薰"],
        "汽车清洁": ["洗车液", "清洁工具", "车蜡", "内饰清洁"],
        "摩托车配件": ["头盔", "骑行服", "摩托改装", "摩托锁"],
        "汽车电子": ["CarPlay", "车载屏幕", "倒车影像", "胎压监测"],
    },
    "宠物用品": {
        "猫粮": ["干粮", "湿粮", "零食", "营养品"],
        "狗粮": ["干粮", "湿粮", "零食", "营养品"],
        "猫砂": ["豆腐砂", "膨润土", "混合砂"],
        "宠物玩具": ["逗猫棒", "球类", "磨牙玩具"],
        "宠物服饰": ["宠物衣服", "宠物牵引", "宠物窝"],
    },
    "运动与户外": {
        "健身": ["健身器材", "瑜伽用品", "护具", "运动补剂"],
        "露营": ["帐篷", "露营灯", "折叠椅", "炊具"],
        "骑行": ["骑行服", "骑行头盔", "骑行配件"],
        "球类": ["足球", "篮球", "羽毛球", "网球"],
        "户外服饰": ["冲锋衣", "速干衣", "登山鞋"],
    },
    "厨房用品": {
        "锅具": ["炒锅", "汤锅", "平底锅", "蒸锅"],
        "餐具": ["碗盘", "筷子", "刀叉", "餐具套装"],
        "水杯": ["保温杯", "玻璃杯", "运动水壶"],
        "烘焙": ["烤盘", "模具", "烘焙工具", "原料"],
        "厨房小工具": ["削皮器", "开瓶器", "量具", "收纳架"],
    },
    "家电": {
        "小家电": ["吹风机", "电动牙刷", "剃须刀", "按摩仪"],
        "大家电": ["冰箱", "洗衣机", "空调", "电视"],
        "厨房电器": ["空气炸锅", "电饭煲", "破壁机", "咖啡机"],
        "生活电器": ["吸尘器", "加湿器", "风扇", "取暖器"],
    },
    "家具": {
        "桌椅": ["办公椅", "餐桌", "书桌", "茶几"],
        "收纳家具": ["衣柜", "鞋柜", "置物架", "储物柜"],
        "照明": ["台灯", "吊灯", "氛围灯", "落地灯"],
        "床品": ["床架", "床垫", "床头柜", "四件套"],
    },
}

PLATFORMS: Dict[str, Dict[str, Any]] = {
    "fastmoss": {
        "key": "fastmoss",
        "name": "FastMoss",
        "title": "FastMoss 全自动选品",
        "subtitle": "TikTok 商品榜 · 7 个榜单 · 接口仅支持销量/新品",
        "url": "https://www.fastmoss.com/zh/e-commerce/saleslist?region=MY",
        "rank_types": ["销量榜", "新品榜", "热推榜", "商品搜索榜",
                       "店铺销量榜", "店铺热推榜", "店铺搜索榜"],
        "api_rank_types": ["销量榜", "新品榜"],
        "rank_paths": {
            "销量榜": "/zh/e-commerce/saleslist",
            "新品榜": "/zh/e-commerce/newProducts",
            "热推榜": "/zh/e-commerce/hotlist",
            "商品搜索榜": "/zh/e-commerce/search",
            "店铺销量榜": "/zh/shop/saleslist",
            "店铺热推榜": "/zh/shop/hotlist",
            "店铺搜索榜": "/zh/shop/search",
            "视频商品榜": "/zh/e-commerce/hotvideo",
            "品类大盘": "/zh/market/market-analyze",
            "商品搜索": "/zh/e-commerce/search",
        },
        "countries": FASTMOSS_COUNTRIES,
        "categories": FASTMOSS_CATEGORIES,
        "shop_types": ["全部", "跨境店", "本土店"],
        "has_date_range": True,
        "has_api": True,
        "category_mode": "level1",
        "default_country": "马来西亚",
        "default_category": "全部",
    },
    "zhenghe": {
        "key": "zhenghe",
        "name": "郑和",
        "title": "郑和选品",
        "subtitle": "郑和数据 · 独立类目体系 · 网页逐条流水线",
        "url": "https://zhenghedata.com/product/sales",
        "rank_types": ["畅销商品榜", "新品榜"],
        "rank_periods": ["日榜", "周榜", "月榜", "年榜"],
        "rank_paths": {
            "畅销商品榜": "/product/sales",
            "新品榜": "/product/new",
            "全托管商品榜": "/product/fullManaged",
            "抖音商品榜": "/product/douyin",
            "国家/地区": "/product/sales",
        },
        "countries": ZHENGHE_COUNTRIES,
        "categories": ZHENGHE_CATEGORIES,
        "shop_types": ["全部", "本土店", "跨境店"],
        "has_date_range": False,
        "has_api": False,
        "category_mode": "zhenghe",
        "default_country": "全球",
        "default_category": "全部",
    },
    "feigua": {
        "key": "feigua",
        "name": "飞瓜数据",
        "title": "飞瓜数据 · 抖音选品",
        "subtitle": "抖音商品榜 / 浏览量 / 热销 / 新品 / 潜力爆品 / 投放榜 · 网页逐条流水线",
        "url": "https://dy.feigua.cn/home/Product",
        "rank_types": FEIGUA_RANKS,
        "sub_ranks": FEIGUA_SUB_RANKS,
        "rank_paths": {},
        "countries": FEIGUA_COUNTRIES,
        "categories": FEIGUA_CATEGORIES,
        "shop_types": [],
        "has_date_range": False,
        "has_api": False,
        "category_mode": "feigua",
        "default_country": "中国",
        "default_category": "全部",
    },
}

FIELDS = [
    "排名", "平台", "榜单", "国家/地区", "商品ID", "标题", "店铺", "类目",
    "售价下限", "售价上限", "币种", "运费", "物流类型", "库存",
    "总销量", "总销售额", "总GMV", "近7天销量", "近7天销售额", "佣金比例",
    "关联达人", "视频数", "商品卡占比", "店铺自营占比", "达人分销占比",
    "视频占比", "直播占比", "广告流量占比", "成交占比可信", "评分", "评论数",
    "人气指标", "SKU数", "商品简介", "广告消耗", "广告ROI", "广告曝光",
    "好评摘要", "差评摘要", "增长稳定性", "价格趋势",
    "上架时间", "主图", "商品链接", "TikTok链接", "采集时间", "采集方式",
    "AI分", "AI等级", "AI标签", "AI评分口径", "数据完整度",
    "规则分", "AI分校准", "AI补全", "AI置信度", "店铺适配", "店铺适配说明",
    "单件佣金估算", "7天佣金池估算", "估算单件净利", "估算净利率", "利润口径",
    "1688采购价", "采购价来源",
    "跟品建议", "跟品理由", "风险提示",
    "销量口径", "筛选口径",
    "7天数据来源", "数据可信度", "GMV校验", "缺失字段", "数据校验",
    "首次采集时间", "最近采集时间", "采集次数", "更新状态",
    "上次排名", "排名变化", "上次总销量", "总销量增量",
    "上次总销售额", "总销售额增量", "上次近7天销量", "近7天销量增量",
    "上次近7天销售额", "近7天销售额增量",
    "上次售价下限", "上次售价上限", "售价变化",
]

_FIELD_ALIASES = {
    "rank": "排名", "排名": "排名",
    "platform": "平台", "平台": "平台",
    "榜单": "榜单",
    "country": "国家/地区", "国家": "国家/地区", "地区": "国家/地区",
    "product_id": "商品ID", "商品id": "商品ID", "id": "商品ID",
    "title": "标题", "商品标题": "标题",
    "shop": "店铺", "店铺名称": "店铺", "商店": "店铺",
    "category": "类目", "商品分类": "类目", "类目": "类目",
    "price_min": "售价下限", "售价下限": "售价下限",
    "price_max": "售价上限", "售价上限": "售价上限",
    "currency": "币种", "币种": "币种",
    "shipping": "运费", "运费": "运费",
    "total_sales": "总销量", "总销量": "总销量", "近1年销量": "总销量", "年销量": "总销量",
    "total_gmv": "总销售额", "总销售额": "总销售额",
    "总gmv": "总GMV", "总GMV": "总GMV", "gmv": "总GMV",
    "sales7": "近7天销量", "近7天销量": "近7天销量", "销量": "近7天销量",
    "日销量": "近7天销量", "近30日销量": "近7天销量", "三日销量": "近7天销量",
    "gmv7": "近7天销售额", "近7天销售额": "近7天销售额",
    "commission": "佣金比例", "佣金比例": "佣金比例", "佣金率": "佣金比例",
    "佣金": "佣金比例", "公开佣金": "佣金比例",
    "creators": "关联达人", "关联达人": "关联达人", "带货达人数": "关联达人", "关联达人数": "关联达人",
    "videos": "视频数", "视频数": "视频数", "视频数量": "视频数", "关联视频数": "视频数",
    "card_share": "商品卡占比", "商品卡占比": "商品卡占比",
    "shop_share": "店铺自营占比", "店铺自营占比": "店铺自营占比",
    "creator_share": "达人分销占比", "达人分销占比": "达人分销占比",
    "video_share": "视频占比", "视频占比": "视频占比",
    "live_share": "直播占比", "直播占比": "直播占比",
    "ad_share": "广告流量占比", "广告流量占比": "广告流量占比",
    "rating": "评分", "评分": "评分",
    "reviews": "评论数", "评论数": "评论数",
    "launch_time": "上架时间", "上架时间": "上架时间",
    "image": "主图", "主图": "主图", "封面": "主图",
    "url": "商品链接", "商品链接": "商品链接", "链接": "商品链接",
    "tiktok_url": "TikTok链接", "TikTok链接": "TikTok链接", "TK链接": "TikTok链接",
    "popularity": "人气指标", "人气指标": "人气指标", "热度指数": "人气指标",
    "浏览量": "人气指标", "近30日浏览量": "人气指标", "浏览量指数": "人气指标",
    "sku": "SKU数", "SKU数": "SKU数", "SKU数量": "SKU数",
    "description": "商品简介", "商品简介": "商品简介", "商品描述": "商品简介",
    "ad_spend": "广告消耗", "广告消耗": "广告消耗",
    "ad_roi": "广告ROI", "广告ROI": "广告ROI",
    "ad_impressions": "广告曝光", "广告曝光": "广告曝光",
    "captured_at": "采集时间", "采集时间": "采集时间",
    "source": "采集方式", "采集方式": "采集方式",
}


def _cm_exact(text: str) -> str:
    """国内榜单数值单元格是“区间前缀 + 精确值”（如 5w~10w 11,999），取末尾精确值。"""
    t = str(text or "").strip()
    if not t:
        return ""
    for tok in reversed(t.split()):
        if _RE_NUM_TOKEN.fullmatch(tok):
            return tok
    return t


def _cm_after(lines: List[str], label: str, span: int = 3) -> str:
    """国内榜单详情：标签独占一行，取值在其后若干行内。"""
    for i, ln in enumerate(lines):
        if ln == label:
            for j in range(i + 1, min(i + 1 + span, len(lines))):
                v = lines[j].strip()
                if v and v not in ("-", "：", ":"):
                    return v
    return ""


def _cm_num_after(lines: List[str], label: str, span: int = 4) -> str:
    """标签后取数值行；区间(10w+)与精确值(68,505)分行时，取末尾精确值。"""
    def _is_num(v: str) -> bool:
        return bool(_RE_DIGIT.search(v)) and not _RE_CJK.search(v)
    for i, ln in enumerate(lines):
        if ln == label:
            vals = []
            for j in range(i + 1, min(i + 1 + span, len(lines))):
                v = lines[j].strip()
                if _is_num(v):
                    vals.append(v)
                elif vals:
                    break
            for v in reversed(vals):
                t = _cm_exact(v)
                if _RE_DIGIT.search(t):
                    return t
    return ""


def num(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").replace(",", "").replace("\u00a0", "").strip()
    if not text or text in ("--", "-", "—"):
        return 0.0
    mult = 1.0
    if "亿" in text:
        mult = 1e8
    elif "万" in text:
        mult = 1e4
    elif "千" in text:
        mult = 1e3
    m = _RE_NUM.search(text)
    try:
        return float(m.group(0)) * mult if m else 0.0
    except Exception:
        return 0.0


def _num_or_blank(value: Any) -> Any:
    """缺失/占位时留空（None），不补 0；展示层把空当“—”，避免把缺数据误当真实 0 销量/价格。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").replace(",", "").replace("\u00a0", "").strip()
    if not text or text in ("--", "-", "—"):
        return None
    m = _RE_NUM.search(text)
    if not m:
        return None
    mult = 1.0
    if "亿" in text:
        mult = 1e8
    elif "万" in text:
        mult = 1e4
    elif "千" in text:
        mult = 1e3
    return float(m.group(0)) * mult


def pct(value: Any) -> float:
    m = RE_PCT.search(str(value or "").replace("，", ","))
    return float(m.group(1)) if m else 0.0


def money(value: Any) -> float:
    return num(value)


_STRONG_LABELS = {
    "总销量": "总销量", "总sales": "总销量", "total sales": "总销量",
    "总gmv": "总销售额", "总GMV": "总销售额", "总销售额": "总销售额",
    "近7天销量": "近7天销量", "7天销量": "近7天销量",
    "近7天销售额": "近7天销售额", "近7天gmv": "近7天销售额",
    "带货达人数": "关联达人", "关联达人": "关联达人",
    "视频数量": "视频数", "带货视频数": "视频数",
    "商品卡": "商品卡占比", "店铺自营": "店铺自营占比",
    "达人分销": "达人分销占比", "视频": "视频占比",
    "直播": "直播占比", "广告流量": "广告流量占比",
}


def value_after(lines: List[str], label: str, window: int = 4) -> str:
    for i, line in enumerate(lines):
        if line == label or line.startswith(label + "：") or line.startswith(label + ":"):
            rest = line[len(label):].lstrip("：: ")
            if rest and not rest.startswith(("：", ":")):
                return rest.strip()
            for j in range(i + 1, min(i + 1 + window, len(lines))):
                v = lines[j].strip()
                if v and v not in ("：", ":"):
                    return v
    return ""


def value_before(lines: List[str], label: str, window: int = 4) -> str:
    """FastMoss 详情页是“数值在上、标签在下”，这里向上取值。"""
    for i, line in enumerate(lines):
        if line == label or line.startswith(label + "：") or line.startswith(label + ":"):
            if line.startswith(label + "：") or line.startswith(label + ":"):
                rest = line[len(label):].lstrip("：: ")
                if rest:
                    return rest.strip()
            for j in range(i - 1, max(-1, i - 1 - window), -1):
                v = lines[j].strip()
                if not v or v in ("：", ":"):
                    continue
                if _RE_DIGIT.search(v) and not _RE_DATE.fullmatch(v):
                    return v
    return ""


def metric(lines: List[str], label: str, window: int = 4) -> str:
    """兼容两种版式：标签在上取值，或数值在上、标签在下。"""
    before = value_before(lines, label, window)
    after = value_after(lines, label, window)
    if before and _RE_DIGIT.search(before):
        return before
    if after and _RE_DIGIT.search(after):
        return after
    return before or after


def metric_pct(lines: List[str], label: str, window: int = 3) -> str:
    """百分比字段专用：只认带 % 的那个数。

    详情页是「数值在上、标签在下」，往上抓 3 行常抓到隔壁的销量、播放量，
    于是佣金率变成 6000、转化率变成几十万（真实踩过）。比例字段天生带 %，
    不带 % 的一律不认——宁可留空，也不把数量当比例。
    """
    for i, line in enumerate(lines):
        if line == label or line.startswith(label + "：") or line.startswith(label + ":"):
            rest = line[len(label):].lstrip("：: ").strip()
            if "%" in rest:
                return rest
            for j in range(i - 1, max(-1, i - 1 - window), -1):
                cand = lines[j].strip()
                if "%" in cand:
                    return cand
            return ""
    return ""


def metric_date(lines: List[str], label: str, window: int = 3) -> str:
    """日期字段专用：只认 2026-09-07 这种真日期。

    以前「预估上架日期」往上抓，抓到过 4840、1.20万（那是隔壁的销量），
    上架时间就变成了一个数字。日期长得跟数字不一样，认不出来就留空。
    """
    for i, line in enumerate(lines):
        if line == label or line.startswith(label + "：") or line.startswith(label + ":"):
            rest = line[len(label):].lstrip("：: ").strip()
            hit = _RE_DATE_ONLY.search(rest)
            if hit:
                return hit.group(1)
            for j in range(i - 1, max(-1, i - 1 - window), -1):
                hit = _RE_DATE_ONLY.search(lines[j])
                if hit:
                    return hit.group(1)
            return ""
    return ""


def parse_ad_text(text: str) -> Dict[str, Any]:
    """解析投流分析页签；页面没有的字段一律留空，不用 0 冒充。"""
    lines = [_RE_SPACES.sub(" ", x).strip() for x in str(text or "").splitlines()]
    lines = [x for x in lines if x]
    return {
        "广告消耗": metric(lines, "广告消耗", 4) or metric(lines, "投放消耗", 4)
                    or metric(lines, "消耗", 4),
        "广告ROI": metric(lines, "广告ROI", 4) or metric(lines, "ROI", 4),
        "广告曝光": metric(lines, "广告曝光", 4) or metric(lines, "曝光量", 4),
        "广告流量占比": pct(metric(lines, "广告流量占比", 4)
                           or metric(lines, "广告流量", 4)),
    }


def _pick_title(lines_all: List[str], title: str) -> str:
    """标题三路兜底：传进来的 > 「商品详情」下方最长的像标题的行 > 页面里最像标题的一行。

    以前这段和字段解析混在 271 行里，改一个判断要看半天上下文；单独拎出来后
    「标题为什么取错了」只需要看这一个函数。
    """
    if not title:
        for i, line in enumerate(lines_all):
            if i > 20 and len(line) > 30 and "FastMoss" not in line and "郑和" not in line:
                title = line[:300]
                break

    title = title.strip()
    for i, line in enumerate(lines_all):
        if line == "商品详情" or line.endswith("商品详情"):
            for nxt in lines_all[i + 1: i + 5]:
                if len(nxt) > 20 and "生成带货视频" not in nxt and "FastMoss" not in nxt:
                    if not title or len(nxt) > len(title):
                        title = nxt
                    break
            break

    return title or value_after(lines_all, "商品详情", 2) or "未命名商品"


def _parse_price(lines_all: List[str], full: str, platform: str) -> tuple:
    """售价原文 + 币种。币种只按货币符号判，判不出就留空（不默认 MYR）。"""
    price = value_after(lines_all, "价格", 2).replace("：", "")
    if not price:
        m = _RE_PRICE.search(full)
        price = m.group(0) if m else ""
    currency = "MYR" if "RM" in price else ("USD" if "$" in price else "")
    if platform == "zhenghe":
        currency = "USD" if "$" in full and "RM" not in price else currency
    return price, currency


def _parse_basic_metrics(lines_all: List[str], full: str) -> Dict[str, Any]:
    """基础数值：销量、GMV、达人、视频、佣金、评分、人气、SKU、简介、广告。

    一条铁律写在注释里也守在这儿：7 天数据只认 7 天标签，缺了就留空，
    绝不拿总销量/总GMV 冒充（否则利润模型会把"累计"当成"近一周"）。
    """
    d: Dict[str, Any] = {}
    # 数值字段一律用 metric：FastMoss 是「数值在上、标签在下」，只看下一行会把
    # 库存读成后面那条总销量（v3.24.35 修的就是这个，golden 里能看到差异）。
    d["shipping"] = metric(lines_all, "运费", 2)
    d["logistics"] = value_after(lines_all, "物流类型", 2)
    d["stock"] = metric(lines_all, "库存", 2)
    d["total_sales"] = metric(lines_all, "总销量", 5)
    d["total_gmv"] = metric(lines_all, "总GMV", 5)
    d["total_revenue"] = metric(lines_all, "总销售额", 5)
    d["sales7"] = metric(lines_all, "近7天销量", 5) or metric(lines_all, "7天销量", 5)
    d["gmv7"] = (metric(lines_all, "近7天销售额", 5) or metric(lines_all, "7天销售额", 5)
                 or metric(lines_all, "近7天GMV", 5) or metric(lines_all, "7天GMV", 5))
    d["creators"] = metric(lines_all, "带货达人数", 4) or value_after(lines_all, "关联达人", 3)
    d["videos"] = metric(lines_all, "视频数量", 4) or metric(lines_all, "带货视频数", 4)
    d["commission"] = (metric_pct(lines_all, "佣金率", 3)
                       or metric_pct(lines_all, "佣金比例", 3))
    d["launch"] = metric_date(lines_all, "预估上架日期", 3)
    if not d["launch"]:
        m = _RE_LAUNCH_ISO.search(full)
        d["launch"] = m.group(1) if m else ""

    rating = ""
    for line in lines_all[:80]:
        if line == "商品详情":
            continue
        if _RE_RATING.fullmatch(line):
            rating = line
            break
    d["rating"] = rating
    d["reviews"] = metric(lines_all, "评论数", 2)

    # 详情页里比较"藏"的字段：有就采，没有就留空，绝不用猜测值糊弄。
    d["popularity"] = (metric(lines_all, "人气指标", 4)
                       or metric(lines_all, "热度指数", 4)
                       or metric(lines_all, "人气值", 4))

    sku_count = ""
    for pat in _RE_SKU_PATS:
        m = pat.search("\n".join(lines_all))
        if m:
            sku_count = m.group(1)
            break
    if not sku_count:
        sku_count = value_after(lines_all, "SKU", 2)
    d["sku_count"] = sku_count

    intro = ""
    for label in ("商品简介", "商品描述", "商品介绍"):
        start = None
        for i, x in enumerate(lines_all):
            if x == label or x.startswith(label + "："):
                start = i
                break
        if start is None:
            continue
        chunk = []
        for x in lines_all[start + 1: start + 9]:
            if x in ("商品详情", "数据总览", "成交渠道占比", "SKU", "商品卡"):
                break
            if 8 <= len(x) <= 300:
                chunk.append(x)
            if len(" ".join(chunk)) >= 240:
                break
        intro = " ".join(chunk)[:500]
        break
    d["intro"] = intro

    d["ad_spend"] = metric(lines_all, "广告消耗", 4) or metric(lines_all, "投放消耗", 4)
    d["ad_roi"] = metric(lines_all, "广告ROI", 4) or metric(lines_all, "ROI", 4)
    d["ad_views"] = metric(lines_all, "广告曝光", 4) or metric(lines_all, "曝光量", 4)
    return d


def _parse_category(lines_all: List[str]) -> str:
    """类目：优先「A / B」这种面包屑，其次认一级类目名。"""
    category = ""
    for i, line in enumerate(lines_all):
        if line and " / " in line and len(line) < 80 and i < 60:
            parts = [x.strip() for x in line.split(" / ") if x.strip()]
            if len(parts) >= 2 and not any(p in ("商品详情",) for p in parts):
                category = " / ".join(parts)
                break
    if not category:
        for line in lines_all:
            if line in ("食品饮料", "美妆个护", "居家日用", "手机与数码", "保健"):
                category = line
                break
    return category


def _parse_shop(lines_all: List[str]) -> str:
    """店铺名：优先「店铺详情」下一行，其次「小店」下一行（飞瓜）。"""
    shop = ""
    if "店铺详情" in lines_all:
        idx = lines_all.index("店铺详情")
        for line in lines_all[idx + 1: idx + 5]:
            if line and line not in ("店铺详情", "数据总览"):
                shop = line
                break
    return shop


def _apply_feigua(d: Dict[str, Any], lines_all: List[str], full: str,
                  platform: str, title: str, category: str) -> tuple:
    """飞瓜版式：字段名和 FastMoss 不同，且同一字段要「先按行取、再按 _cm_ 取」。

    这一段原来是两连 `if platform == "feigua"` 各改一遍，故意保持顺序一致：
    后一段的 _cm_* 取值优先级更高。
    """
    if platform != "feigua":
        return title, category

    d["commission"] = metric(lines_all, "公开佣金", 3) or d["commission"]
    d["total_sales"] = _cm_exact(metric(lines_all, "近30日销量", 3)) or d["total_sales"]
    d["total_revenue"] = _cm_exact(metric(lines_all, "销售额", 3)) or d["total_revenue"]
    d["popularity"] = metric(lines_all, "近30日浏览量", 3) or d["popularity"]
    d["creators"] = metric(lines_all, "关联达人数", 3) or d["creators"]
    d["videos"] = metric(lines_all, "关联视频数", 3) or d["videos"]
    shop_raw = value_after(lines_all, "小店", 3)
    if shop_raw:
        d["shop"] = _RE_SHOP_SCORE.sub("", shop_raw).strip()
    m_launch = _RE_LAUNCH_DATE.search(full)
    if m_launch:
        d["launch"] = m_launch.group(1).replace("/", "-")

    d["commission"] = _cm_after(lines_all, "公开佣金", 2) or d["commission"]
    d["popularity"] = _cm_num_after(lines_all, "近30日浏览量", 2) or d["popularity"]
    d["total_sales"] = _cm_num_after(lines_all, "近30日销量", 3) or d["total_sales"]
    d["total_revenue"] = _cm_num_after(lines_all, "销售额", 3) or d["total_revenue"]
    d["creators"] = _cm_num_after(lines_all, "关联达人数", 2) or d["creators"]
    d["videos"] = _cm_num_after(lines_all, "关联视频数", 2) or d["videos"]
    shop_idxs = [i for i, x in enumerate(lines_all) if x == "小店"]
    if shop_idxs:
        si = shop_idxs[-1]
        for j in range(si + 1, min(si + 3, len(lines_all))):
            v = lines_all[j].strip()
            if v and v not in ("-",):
                d["shop"] = _RE_SHOP_SCORE.sub("", v).strip()
                break
    m_launch = _RE_LAUNCH_DATE.search(full)
    if m_launch:
        d["launch"] = m_launch.group(1).replace("/", "-")

    nav = {"助理", "首页", "达人", "商品", "直播", "视频", "小店", "品牌",
           "工具", "千川素材", "APP", "开放平台", "企业服务", "复制"}
    if not title:
        for ln in lines_all[:25]:
            if len(ln) > 15 and ln not in nav and not ln.startswith("..."):
                title = ln
                break
    if not category:
        for ln in lines_all[:25]:
            if "/" in ln and len(ln) < 80 and not ln.startswith("http"):
                category = ln.lstrip(".").strip()
                break
    return title, category


_CURRENCY_SIGNS = [("Rp", "IDR"), ("₫", "VND"), ("฿", "THB"),
                   ("RM", "MYR"), ("$", "USD"), ("€", "EUR"), ("£", "GBP")]


def _zh_currency(text: str) -> str:
    for sign, code in _CURRENCY_SIGNS:
        if sign in str(text or ""):
            return code
    return ""


def _zh_share(lines_all: List[str], label: str, lo: int, hi: int) -> float:
    """带货方式/销售渠道表：标签行下面紧跟「占比、销量」，取百分数。"""
    for i in range(max(lo, 0), min(hi, len(lines_all))):
        if lines_all[i].strip() != label:
            continue
        for j in range(i + 1, min(i + 4, hi)):
            if "%" in lines_all[j]:
                return pct(lines_all[j])
    return 0.0


def _apply_zhenghe(d: Dict[str, Any], lines_all: List[str], full: str,
                   title: str, category: str, price: str, currency: str) -> tuple:
    """郑和版式：字段名与 FastMoss 完全不同，且表头/正文是「标签:值」混排。

    只在 zhenghe 分支调用；取不到的一律留空，绝不拿别的字段顶替。
    """
    # 类目：「商品类目:美妆个护 - 化妆品 - 假睫毛与胶水」
    for line in lines_all:
        if line.startswith("商品类目"):
            rest = line[len("商品类目"):].lstrip("：: ")
            if rest:
                category = rest.strip()
                break

    # 售价：标签行下面那行才是价格（再下一行是划线原价）
    for i, line in enumerate(lines_all):
        if line.rstrip("：:") == "售价":
            for j in range(i + 1, min(i + 3, len(lines_all))):
                v = lines_all[j]
                if _zh_currency(v) and _RE_DIGIT.search(v):
                    price, currency = v, _zh_currency(v)
                    break
            break

    for line in lines_all:
        # 佣金:6%
        if line.startswith("佣金"):
            rest = line[len("佣金"):].lstrip("：: ")
            if rest:
                d["commission"] = rest
        # 库存: 1018678 SKU
        elif line.startswith("库存"):
            rest = re.sub(r"SKU.*$", "", line[len("库存"):].lstrip("：: "), flags=re.I).strip()
            if rest:
                d["stock"] = rest
        # 评价数量:8.31万
        elif line.startswith("评价数量"):
            rest = line[len("评价数量"):].lstrip("：: ")
            if rest:
                d["reviews"] = rest
        # 预估上架时间: 2026-08-24 12:35:08
        elif line.startswith("预估上架时间"):
            rest = line[len("预估上架时间"):].lstrip("：: ")
            if rest[:4].isdigit():
                d["launch"] = rest[:10]

    # 商品评分：页面是「4.7 / 5.0」，通用逻辑会抓成店铺分 5.0
    for line in lines_all:
        m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*/\s*5(?:\.0)?", line.strip())
        if m:
            d["rating"] = m.group(1)
            break

    # 店铺：紧挨在「店铺类型: 本土店」上面那行
    for i, line in enumerate(lines_all):
        if not line.startswith("店铺类型"):
            continue
        for j in range(i - 1, max(i - 4, -1), -1):
            v = lines_all[j].strip()
            if v and not re.fullmatch(r"[0-9.,]+", v) and "评分" not in v and "/" not in v:
                d["shop"] = v
                break
        break

    def _pair(label: str) -> tuple:
        """「关联达人 / 2,413/6,119」→ (新增, 总量)。"""
        for i, line in enumerate(lines_all):
            if line.strip() != label:
                continue
            for j in range(i + 1, min(i + 3, len(lines_all))):
                v = lines_all[j].strip()
                if "/" in v:
                    a, b = v.split("/", 1)
                    return _num_or_blank(a), _num_or_blank(b)
        return None, None

    _, total_creators = _pair("关联达人")
    if total_creators:
        d["creators"] = total_creators
    _, total_videos = _pair("关联视频")
    if total_videos:
        d["videos"] = total_videos

    # 成交占比：从「带货方式」表头起，到页面底部 Agent 卡片前；
    # 不能用「销售分析」定位，那个词在顶部 tab 里先出现，圈出的区间是空的。
    try:
        ana = lines_all.index("带货方式")
    except ValueError:
        ana = -1
    if ana >= 0:
        end = len(lines_all)
        for k in ("郑和Agent", "商品评论"):
            if k in lines_all[ana:]:
                end = min(end, lines_all.index(k, ana))
        d["video"] = _zh_share(lines_all, "视频", ana, end)
        d["live"] = _zh_share(lines_all, "直播", ana, end)
        d["share_shop"] = _zh_share(lines_all, "自营账号", ana, end)
        d["share_creator"] = _zh_share(lines_all, "带货达人", ana, end)
        d["share_card"] = _zh_share(lines_all, "商品卡", ana, end)
    _zh_overview(d, full)
    return title, category, price, currency


# 概览卡片：销量 / 销售额 / 最低售价 / 曝光量 / 转化率 / 关联达人 / 关联视频 / 关联直播
# 页签里也有「关联视频」四个字，所以不能只搜第一次；这里逐处往后试，第一处能接上
# 11 个值的才是卡片。
_ZH_N = r"\d{1,3}(?:,\d{3})*(?:\.\d+)?\s*[万亿]?"
_ZH_MONEY = r"(?:RM|Rp|USD|THB|₫|฿|\$)\s*" + _ZH_N

_RE_ZH_TAIL = re.compile(
    r"\s*(" + _ZH_N + r")\s*"
    r"(" + _ZH_MONEY + r")\s*"
    r"((?:RM|Rp|USD|THB|₫|฿|\$)\s*\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?)\s*"
    r"(" + _ZH_N + r")\s*"
    r"(\d{1,3}(?:\.\d+)?%)\s*"
    r"(" + _ZH_N + r")\s*/\s*(" + _ZH_N + r")\s*"
    r"(" + _ZH_N + r")\s*/\s*(" + _ZH_N + r")\s*"
    r"(" + _ZH_N + r")\s*/\s*(" + _ZH_N + r")"
)

# 投流分析：视频播放量 / 素材数 / 销量 / 销售额 / 预估广告消耗 / ROAS
_RE_ZH_AD = re.compile(
    r"视频播放量\s*([\d\.,]+\s*[万亿]?)\s*"
    r"素材数\s*([\d\.,]+)\s*"
    r"销量\s*([\d\.,]+\s*[万亿]?)\s*"
    r"销售额\s*((?:RM|Rp|USD|THB|₫|฿|\$)\s*[\d\.,]+)\s*"
    r"预估广告消耗\s*((?:RM|Rp|USD|THB|₫|฿|\$)\s*[\d\.,]+)\s*"
    r"ROAS\s*([\d\.,]+)"
)


def _zh_overview(d: Dict[str, Any], full: str) -> None:
    """补齐郑和「商品概览 / 投流分析」里的指标。

    这两个区块在页签里，正文文本只有登录后才带得出来；取不到就全留空，
    绝不用总销量去顶 30 天销量 —— 两个口径差着 2 倍以上。
    """
    text = _RE_SPACES.sub(" ", str(full or ""))
    for hit in re.finditer(r"关联视频", text):
        m = _RE_ZH_TAIL.match(text[hit.end():hit.end() + 260])
        if not m:
            continue
        d["sales30"] = m.group(1).strip()
        d["gmv30"] = m.group(2).strip()
        d["low_price"] = m.group(3).strip()
        d["impressions"] = m.group(4).strip()
        d["cvr"] = m.group(5).strip()
        d["creators_new"], d["creators"] = m.group(6).strip(), m.group(7).strip()
        d["videos_new"], d["videos"] = m.group(8).strip(), m.group(9).strip()
        d["lives_new"], d["lives"] = m.group(10).strip(), m.group(11).strip()
        break
    m = _RE_ZH_AD.search(text)
    if m:
        d["ad_play"] = m.group(1)
        d["ad_materials"] = m.group(2)
        d["ad_spend"] = m.group(5)
        d["ad_roi"] = m.group(6)


def _parse_shares(lines_all: List[str]) -> Dict[str, float]:
    """成交渠道占比 / 成交占比 / 成交投放占比 三块，各在自己的区块里找。

    三块互不干扰：找不到就全 0，不能因为一块缺失把另一块也清掉。
    """
    out = {"card": 0.0, "shop": 0.0, "creator": 0.0,
           "video": 0.0, "live": 0.0, "ad": 0.0}

    start = None
    for i, x in enumerate(lines_all):
        if "成交渠道占比" in x:
            start = i
            break
    if start is not None:
        seg = lines_all[start: start + 30]
        for i, line in enumerate(seg):
            for key, label in (("card", "商品卡"), ("shop", "店铺自营"), ("creator", "达人分销")):
                if line == label or line.startswith(label + "："):
                    val = line.split("：")[-1] if "：" in line else (seg[i + 1] if i + 1 < len(seg) else "")
                    out[key] = pct(val)

    start = None
    for i, x in enumerate(lines_all):
        if "成交占比" in x:
            start = i
            break
    if start is not None:
        seg = lines_all[start: start + 30]
        for i, line in enumerate(seg):
            for key, label in (("video", "视频"), ("live", "直播")):
                if line == label or line.startswith(label + "："):
                    val = line.split("：")[-1] if "：" in line else (seg[i + 1] if i + 1 < len(seg) else "")
                    out[key] = pct(val)

    start = None
    for i, x in enumerate(lines_all):
        if "成交投放占比" in x:
            start = i
            break
    if start is not None:
        seg = lines_all[start: start + 20]
        for i, line in enumerate(seg):
            if line.startswith("广告流量"):
                val = line.split("：")[-1] if "：" in line else (seg[i + 1] if i + 1 < len(seg) else "")
                out["ad"] = pct(val)
                break
    return out


def _share_trusted(shares: Dict[str, float]) -> bool:
    """FastMoss 普通会员的「成交渠道占比」是固定占位图，多个商品完全一样。

    这组数字（18/34/48/71/11/0）一旦原样出现，就判定为占位图：
    宁可标记「未采信」并清零，也不喂给 AI 评 fake 数据。
    """
    return not (shares.get("card") == 18.0 and shares.get("shop") == 34.0
                and shares.get("creator") == 48.0 and shares.get("video") == 71.0
                and shares.get("live") == 11.0 and shares.get("ad") == 0.0)


def _split_price(price: str) -> tuple:
    """「RM 12.90 - 18.50」拆成上下限；只有一个数时上下限相同。

    带「万/亿」的（郑和：Rp1.29万-Rp2.70万）先按区间切开再按单位换算，
    否则会读成 1.29/2.70。
    """
    raw = str(price or "")
    if re.search(r"[万亿千]", raw):
        vals = [v for v in (_num_or_blank(p) for p in re.split(r"\s*[-~至]\s*", raw)) if v]
        if vals:
            return float(min(vals)), float(max(vals))
    prices = re.findall(r"[0-9]+(?:\.[0-9]+)?", price)
    price_min = float(prices[0]) if prices else 0.0
    price_max = float(prices[1]) if len(prices) > 1 else price_min
    return price_min, price_max


def parse_detail_text(text: str, platform: str = "fastmoss", title: str = "",
                      url: str = "", rank: int = 0, rank_type: str = "",
                      country: str = "") -> Dict[str, Any]:
    """把商品详情页正文解析成标准商品字典。

    结构（原来是一个 271 行、圈复杂度 137 的函数，本站点一改版就得改它）：

        1. 规整文本        —— 去空行、压空白
        2. 标题            —— _pick_title
        3. 售价与币种      —— _parse_price
        4. 基础数值        —— _parse_basic_metrics
        5. 类目 / 店铺     —— _parse_category / _parse_shop
        6. 平台差异        —— _apply_feigua（其他平台留空跑）
        7. 成交占比        —— _parse_shares + _share_trusted（占位图判定）
        8. 组装            —— 只做类型转换与取整，不再做判断

    站点改版时：新版式 = 加一个 `_parse_<站点>`，不要往这个函数里塞 if。
    改动前后必须跑 tests/test_parse_golden.py，它钉着改版前的输出。
    """
    lines = [_RE_SPACES.sub(" ", x).strip() for x in str(text or "").splitlines()]
    lines = [x for x in lines if x]
    full = "\n".join(lines)
    lines_all = full.splitlines()

    title = _pick_title(lines_all, title)
    price, currency = _parse_price(lines_all, full, platform)
    d = _parse_basic_metrics(lines_all, full)
    d["shop"] = _parse_shop(lines_all)
    category = _parse_category(lines_all)
    title, category = _apply_feigua(d, lines_all, full, platform, title, category)
    if platform == "zhenghe":
        title, category, price, currency = _apply_zhenghe(
            d, lines_all, full, title, category, price, currency)
    shares = _parse_shares(lines_all)
    if platform == "zhenghe":
        # 郑和的占比在「销售分析」块里，键名与通用块不同，单独回填
        for key, src in (("video", "video"), ("live", "live"),
                         ("card", "share_card"), ("shop", "share_shop"),
                         ("creator", "share_creator")):
            if d.get(src):
                shares[key] = float(d[src])
    trusted = _share_trusted(shares)
    if not trusted:
        shares = {k: 0.0 for k in shares}
    price_min, price_max = _split_price(price)

    row_out = {
        "排名": rank,
        "平台": PLATFORMS.get(platform, {}).get("name", platform),
        "榜单": rank_type,
        "国家/地区": country,
        "商品ID": _product_id(url, full),
        "标题": title.strip(),
        "店铺": d["shop"],
        "类目": category,
        "售价下限": round(price_min, 2),
        "售价上限": round(price_max, 2),
        "币种": currency,
        "运费": d["shipping"],
        "物流类型": d["logistics"],
        "库存": d["stock"],
        "总销量": int(_num_or_blank(d["total_sales"]) or 0),
        "总销售额": round(_num_or_blank(d["total_revenue"]) or 0.0, 2),
        "总GMV": round(_num_or_blank(d["total_gmv"]) or 0.0, 2),
        "近7天销量": int(num(d["sales7"])) if d["sales7"] else 0,
        "近7天销售额": round(num(d["gmv7"]), 2) if d["gmv7"] else 0.0,
        "佣金比例": pct(d["commission"]),
        "关联达人": int(num(d["creators"])),
        "视频数": int(num(d["videos"])),
        "商品卡占比": round(shares["card"], 2),
        "店铺自营占比": round(shares["shop"], 2),
        "达人分销占比": round(shares["creator"], 2),
        "视频占比": round(shares["video"], 2),
        "直播占比": round(shares["live"], 2),
        "广告流量占比": round(shares["ad"], 2),
        "成交占比可信": 1 if trusted else 0,
        "评分": num(d["rating"]),
        "评论数": int(num(d["reviews"])),
        "人气指标": d["popularity"],
        "SKU数": int(num(d["sku_count"])) if str(d["sku_count"]).strip() else 0,
        "商品简介": d["intro"],
        "广告消耗": d["ad_spend"],
        "广告ROI": d["ad_roi"],
        "广告曝光": d["ad_views"],
        "好评摘要": "",
        "差评摘要": "",
        "增长稳定性": "",
        "价格趋势": "",
        "上架时间": d["launch"],
        "主图": "",
        "商品链接": (urljoin(_BASE_URL[platform], url)
                     if url.startswith("/") and platform in _BASE_URL else url),
        "TikTok链接": "",
        "采集时间": time.strftime("%Y-%m-%d %H:%M:%S"),
        "采集方式": "网页逐条",
        "7天数据来源": "详情页" if (d["sales7"] or d["gmv7"]) else "",
        "销量口径": "详情近7天" if d["sales7"] else "",
        "数据可信度": "高" if (d["total_sales"] and d["sales7"]) else "中",
        "GMV校验": "",
    }
    # 概览卡（曝光量/转化率/新增与总量）只有郑和有。别的站点不给这些键，
    # 免得前端把「没有这个字段」显示成「真的是 0」。
    if platform == "zhenghe":
        row_out.update({
            "达人新增": int(_num_or_blank(d.get("creators_new")) or 0),
            "达人总数": int(_num_or_blank(d.get("creators")) or 0),
            "视频新增": int(_num_or_blank(d.get("videos_new")) or 0),
            "视频总数": int(_num_or_blank(d.get("videos")) or 0),
            "直播新增": int(_num_or_blank(d.get("lives_new")) or 0),
            "直播总数": int(_num_or_blank(d.get("lives")) or 0),
            "曝光量": int(_num_or_blank(d.get("impressions")) or 0),
            "转化率": round(pct(d["cvr"]), 2) if d.get("cvr") else 0.0,
            "近30天销量": int(_num_or_blank(d.get("sales30")) or 0),
            "近30天销售额": round(_num_or_blank(d.get("gmv30")) or 0.0, 2),
            "最低售价": round(_num_or_blank(d.get("low_price")) or 0.0, 2),
            "投流播放量": int(_num_or_blank(d.get("ad_play")) or 0),
            "投流素材数": int(_num_or_blank(d.get("ad_materials")) or 0),
        })
    return row_out


def _product_id(url: str, text: str) -> str:
    # 郑和这类 SPA 详情页是 /product/search/detail?id=1750...，id 在查询串里，
    # 按路径抓会把 "search" 当成商品ID（同一榜单 20 条全会撞成一个 key）。
    m = re.search(r"[?&]id=([0-9A-Za-z_-]{6,})", str(url or ""))
    if m:
        return m.group(1)
    m = _RE_URL_ID.search(url)
    if m:
        return m.group(1)
    m = _RE_TEXT_ID.search(text)
    return m.group(1) if m else ""


def list_row(headers: List[str], cells: List[str], platform: str = "fastmoss",
             rank: int = 0, rank_type: str = "", country: str = "",
             url: str = "", extra_aliases: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """把榜单表格行转成标准商品字典（详情页打不开时的兜底）。

    extra_aliases：运行时自适应学到的表头别名（改版自愈），优先级高于内置别名表。
    """
    hmap: Dict[str, str] = {}
    for i, h in enumerate(headers):
        if i < len(cells):
            hmap[_RE_SPACES.sub("", str(h))] = str(cells[i] or "").strip()
    # 表头别名化：原始表头（日销量/浏览量/公开佣金等）映射到标准字段，兜底取值。
    # 自适应别名优先，内置别名兜底；同一表头自适应学到的映射覆盖内置。
    extra = extra_aliases or {}
    hmap_a: Dict[str, str] = {}
    for k, v in hmap.items():
        mapped = (extra.get(k) or extra.get(k.lower().replace(" ", ""))
                  or _FIELD_ALIASES.get(k) or _FIELD_ALIASES.get(k.lower().replace(" ", "")))
        if mapped:
            hmap_a.setdefault(mapped, v)
    lines = lambda text: [_RE_SPACES.sub(" ", x).strip() for x in str(text or "").splitlines() if x.strip()]

    raw: Dict[str, Any] = {
        "排名": rank,
        "平台": PLATFORMS.get(platform, {}).get("name", platform),
        "榜单": rank_type,
        "国家/地区": country,
        "商品链接": url,
        "采集方式": "网页榜单行",
    }
    if platform == "fastmoss":
        prod = lines(hmap.get("商品", ""))
        title = prod[0] if prod else ""
        price = next((x.replace("售价：", "").replace("售价:", "") for x in prod if "售价" in x), "")
        shop = lines(hmap.get("所属店铺", ""))[0] if hmap.get("所属店铺") else ""
        raw.update({
            "标题": title,
            "店铺": shop,
            "类目": hmap.get("商品分类", ""),
            "售价文本": price,
            "佣金比例": hmap.get("佣金比例", ""),
            "近7天销量": hmap.get("销量") or hmap.get("三日销量") or "",
            "近7天销售额": hmap.get("销售额") or hmap.get("三日销售额") or "",
            "总销量": hmap.get("总销量", ""),
            "总销售额": hmap.get("总销售额", ""),
            "销量口径": "3天榜单" if hmap.get("三日销量") else "榜单口径",
        })
    if platform == "feigua":
        prod = lines(hmap.get("排行商品", "") or hmap.get("商品", ""))
        title = prod[0] if prod else ""
        # 商品列常把价格/店铺压在多行里：逐行兜底提取，缺列时不再整段留空。
        price_text = ""
        shop = ""
        for ln in prod[1:]:
            if not price_text and _RE_YEN_NUM.search(ln):
                price_text = ln
            if not shop and ("店" in ln or "旗舰" in ln) and len(ln) < 24 and not _RE_YEN.search(ln):
                shop = ln
        price_text = price_text or hmap_a.get("售价下限", "") or hmap.get("售价", "") or hmap.get("价格", "")
        shop = shop or hmap_a.get("店铺", "")
        raw.update({
            "标题": title,
            "店铺": shop,
            "类目": hmap.get("商品分类", "") or hmap_a.get("类目", ""),
            "售价文本": price_text,
            "佣金比例": hmap_a.get("佣金比例", "") or hmap.get("公开佣金", ""),
            "近7天销量": _cm_exact(hmap_a.get("近7天销量", "")),
            "近7天销售额": _cm_exact(hmap_a.get("近7天销售额", "")),
            "总销量": _cm_exact(hmap_a.get("总销量", "")),
            "总销售额": "",
            "关联达人": hmap_a.get("关联达人", ""),
            "视频数": hmap_a.get("视频数", ""),
            "人气指标": hmap_a.get("人气指标", ""),
            "销量口径": "日榜榜单口径",
        })
    else:
        prod = lines(hmap.get("商品信息", ""))
        title = ""
        category = ""
        for x in prod:
            if x == "预览":
                continue
            if not title:
                title = x
            elif len(x) < 40 and not x.startswith("总销量"):
                category = x
        shop_lines = lines(hmap.get("店铺信息", ""))
        shop = next((x for x in shop_lines
                     if x not in ("预览", "店铺信息")
                     and not x.startswith(("总销量", "总销售额", "销售额"))), "")
        raw.update({
            "标题": title,
            "店铺": shop,
            "类目": category,
            "售价文本": hmap.get("售价", ""),
            "佣金比例": hmap.get("佣金", ""),
            "近7天销量": hmap.get("销量", ""),
            "近7天销售额": hmap.get("销售额", ""),
            "总销量": hmap.get("总销量", ""),
            "关联达人": hmap.get("关联达人", ""),
            "销量口径": "榜单口径",
        })
    return raw


def normalize_row(raw: Dict[str, Any], platform: str = "fastmoss") -> Dict[str, Any]:
    out = {k: raw.get(k, "") for k in FIELDS}
    for k, v in raw.items():
        key = str(k).strip()
        mapped = _FIELD_ALIASES.get(key) or _FIELD_ALIASES.get(key.lower().replace(" ", ""))
        if mapped:
            out[mapped] = v
    out["平台"] = out.get("平台") or PLATFORMS.get(platform, {}).get("name", platform)
    link = str(out.get("商品链接") or "").strip()
    if link.startswith("/") and platform in PLATFORMS:
        _base_map = {"fastmoss": "https://www.fastmoss.com",
                     "zhenghe": "https://zhenghedata.com",
                     "feigua": FEIGUA_BASE}
        base = _base_map.get(platform, "https://www.fastmoss.com")
        out["商品链接"] = urljoin(base, link)
    price_text = str(raw.get("售价文本") or raw.get("售价") or "")
    main_price = price_text.split("(")[0]
    prices = [float(x) for x in re.findall(r"[0-9]+(?:\.[0-9]+)?", main_price)]
    # 价格上下文守卫：没有货币符号（RM/$/¥/￥/€/£/价格等）时，裸数字若 ≥1000 多半是
    # 库存/编号/库存号，不当售价；避免把非价格数字写进售价下限/上限被后续当真值使用。
    has_currency = bool(re.search(r"(RM|MYR|\$|¥|￥|€|£|价格|售价|Price)", main_price, re.I))
    if prices and not has_currency:
        prices = [x for x in prices if x < 1000]
    if prices and not num(out.get("售价下限")):
        out["售价下限"] = min(prices)
        out["售价上限"] = max(prices)
    if not out.get("币种") and price_text:
        out["币种"] = "MYR" if "RM" in price_text else ("USD" if "$" in price_text else "")
    if not out.get("商品ID") and out.get("商品链接"):
        out["商品ID"] = _product_id(str(out.get("商品链接")), "")
    for key in ("排名", "总销量", "近7天销量", "关联达人", "视频数", "评论数",
                "采集次数", "上次排名", "排名变化", "上次总销量", "总销量增量",
                "上次近7天销量", "近7天销量增量"):
        raw_value = str(out.get(key, "")).strip()
        # 没抓到就留空，不要写成 0；0 会被误读成“真实为零”
        if raw_value in ("", "--", "-", "N/A", "n/a"):
            out[key] = ""
        else:
            out[key] = int(num(raw_value))
    for key in ("售价下限", "售价上限", "总销售额", "总GMV", "近7天销售额", "佣金比例",
                "商品卡占比", "店铺自营占比", "达人分销占比", "视频占比",
                "直播占比", "广告流量占比", "评分", "上次总销售额",
                "总销售额增量", "上次近7天销售额", "近7天销售额增量"):
        raw_value = str(out.get(key, "")).strip()
        if raw_value in ("", "--", "-", "N/A", "n/a"):
            out[key] = ""
        else:
            out[key] = round(num(raw_value), 2)
    out["缺失字段"] = "、".join(k for k in (
        "售价", "总销量", "近7天销量", "近7天销售额", "关联达人", "佣金比例"
    ) if (out.get("售价下限") in ("", None) if k == "售价" else out.get(k) in ("", None)))
    out["采集时间"] = out.get("采集时间") or time.strftime("%Y-%m-%d %H:%M:%S")
    out["采集方式"] = out.get("采集方式") or "网页逐条"
    if not out.get("7天数据来源"):
        out["7天数据来源"] = "榜单行" if (num(out.get("近7天销量")) or num(out.get("近7天销售额"))) else ""
    if not out.get("销量口径"):
        if out.get("7天数据来源") == "详情页":
            out["销量口径"] = "详情近7天"
        elif out.get("7天数据来源") == "榜单行":
            out["销量口径"] = "榜单口径"
    if not out.get("数据可信度"):
        if out.get("7天数据来源") and num(out.get("售价下限")):
            out["数据可信度"] = "高"
        elif out.get("7天数据来源"):
            out["数据可信度"] = "中"
        else:
            out["数据可信度"] = "低"
    return out


_PRICE_CEILING = {"IDR": 5e7, "VND": 1e7, "THB": 2e5, "PHP": 5e5,
                  "MYR": 2e4, "SGD": 5e3, "USD": 1e4, "CNY": 1e5}


def validate_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """字段级 sanity check：明显不可能的数字不采信，保留空值并写明原因。"""
    warnings: List[str] = []
    s7, gt = num(row.get("近7天销量")), num(row.get("总销量"))
    g7, gg = num(row.get("近7天销售额")), num(row.get("总销售额"))
    if s7 and gt:
        if s7 > gt * 2:
            row["近7天销量"] = ""
            row["7天数据来源"] = ""
            row["销量口径"] = ""
            warnings.append("7天销量大于总销量 2 倍，疑似抓错，已置空")
        elif s7 > gt * 1.2:
            warnings.append("7天销量略高于总销量，请核对榜单口径")
    if g7 and gg:
        if g7 > gg * 2:
            row["近7天销售额"] = ""
            row["7天数据来源"] = ""
            row["销量口径"] = ""
            warnings.append("7天销售额大于总销售额 2 倍，疑似抓错，已置空")
        elif g7 > gg * 1.2:
            warnings.append("7天销售额略高于总销售额，请核对榜单口径")
    lo, hi = num(row.get("售价下限")), num(row.get("售价上限"))
    if lo and hi and lo > hi:
        warnings.append(f"价格区间反向（{lo:g} > {hi:g}），价格不采信")
        row["售价下限"] = row["售价上限"] = ""
    # 极端价格 sanity：负价或高得离谱多半是把邮编/编号/库存号当价格，不采信。
    # 上限必须按币种给：印尼盾 Rp1.29万 是 12900，用固定 10000 会把正常售价全清掉。
    ceiling = _PRICE_CEILING.get(str(row.get("币种") or "").upper(), 10000)
    if (lo and (lo < 0 or lo > ceiling)) or (hi and (hi < 0 or hi > ceiling)):
        warnings.append(f"价格数值异常（{lo:g}~{hi:g}），疑似抓错，价格不采信")
        row["售价下限"] = row["售价上限"] = ""
    if not row.get("标题"):
        warnings.append("标题为空")
    if not row.get("商品链接") and not row.get("商品ID"):
        warnings.append("商品链接/ID 为空，无法复核")
    if warnings:
        row["数据校验"] = "；".join(warnings)
        if any("已置空" in w for w in warnings):
            row["数据可信度"] = "低"
    else:
        row["数据校验"] = ""
    return row


# 批量选品估算利润的默认成本假设。榜单拿不到 1688 真实采购价，只能按售价比例 +
# 固定单均费用估算；config.json 的 profit 段可逐项覆盖。口径与利润测算页一致，
# 但这里是简化批量版，结果必须标注“估算”，不能当真实净利率。
DEFAULT_PROFIT_ASSUMPTIONS: Dict[str, float] = {
    "goods_cost_ratio": 0.30,
    "duty_rate": 0.0,
    "platform_rate": 0.06,
    "payment_rate": 0.02,
    "withdraw_rate": 0.01,
    "creator_rate": 0.10,
    "tax_rate": 0.0,
    "last_cost_myr": 6.5,
    "wh_cost_myr": 1.5,
    "other_cost_myr": 0.5,
    "ad_cost_myr": 8.0,
    "return_rate": 0.08,
    "cod_rate": 0.05,
    "resale_ratio": 0.50,
    "cod_resale_ratio": 0.80,
    "retfee_myr": 3.0,
    "codfee_myr": 6.5,
}

_PROFIT_LABEL_ESTIMATE = "估算（成本率假设·非真实采购价）"
_PROFIT_LABEL_MISSING = "售价缺失，未估算"


def _assumption(assumptions: Optional[Dict[str, Any]], key: str, default: float) -> float:
    try:
        v = float((assumptions or {}).get(key, default))
        return v if v >= 0 else default
    except Exception:
        return default


def _fx_for_row(row: Dict[str, Any]) -> float:
    """按行内国家名取离线汇率（1 本币 = ? CNY）；对不上返回 0，由调用方回落假设。"""
    name = str(row.get("国家/地区") or "").strip()
    if not name:
        return 0.0
    for mname, market in markets.MARKETS.items():
        if mname in name or name in mname:
            try:
                return float(market.get("fx") or 0.0)
            except Exception:
                return 0.0
    return 0.0


def estimate_profit(row: Dict[str, Any],
                    assumptions: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """按成本率假设估算单件净利与净利率；缺售价则不可估算，回落佣金口径。

    返回字段：可估算 / 估算单件净利 / 估算净利率（小数）/ 利润口径。
    估算净利率是“售价”口径的利润率，缺失项不臆造，结果始终标注估算来源。
    """
    price = num(row.get("售价下限"))
    if price <= 0:
        return {"可估算": False, "估算单件净利": "", "估算净利率": "",
                "利润口径": _PROFIT_LABEL_MISSING}

    a = DEFAULT_PROFIT_ASSUMPTIONS
    goods_ratio = _assumption(assumptions, "goods_cost_ratio", a["goods_cost_ratio"])
    duty_r = _assumption(assumptions, "duty_rate", a["duty_rate"])
    platform_r = _assumption(assumptions, "platform_rate", a["platform_rate"])
    pay_r = _assumption(assumptions, "payment_rate", a["payment_rate"])
    withdraw_r = _assumption(assumptions, "withdraw_rate", a["withdraw_rate"])
    tax_r = _assumption(assumptions, "tax_rate", a["tax_rate"])
    last_myr = _assumption(assumptions, "last_cost_myr", a["last_cost_myr"])
    wh_myr = _assumption(assumptions, "wh_cost_myr", a["wh_cost_myr"])
    other_myr = _assumption(assumptions, "other_cost_myr", a["other_cost_myr"])
    ad_myr = _assumption(assumptions, "ad_cost_myr", a["ad_cost_myr"])
    ret = _assumption(assumptions, "return_rate", a["return_rate"])
    cod = _assumption(assumptions, "cod_rate", a["cod_rate"])
    resale = _assumption(assumptions, "resale_ratio", a["resale_ratio"])
    cod_resale = _assumption(assumptions, "cod_resale_ratio", a["cod_resale_ratio"])
    retfee = _assumption(assumptions, "retfee_myr", a["retfee_myr"])
    codfee = _assumption(assumptions, "codfee_myr", a["codfee_myr"])

    # 达人佣金：商品自带佣金比例优先；缺失/为 0 才回落假设达人佣金率。
    commission_pct = num(row.get("佣金比例"))
    creator_r = commission_pct / 100.0 if commission_pct > 0 else \
        _assumption(assumptions, "creator_rate", a["creator_rate"])

    eff = max(0.0, 1.0 - ret - cod)
    rev = price * eff
    # 商品成本：行内有 1688 真实采购价(CNY)且汇率可用时，按真实采购价折本币；
    # 否则回落售价成本率假设。缺汇率不臆造，仍按假设口径标注。
    profit_label = _PROFIT_LABEL_ESTIMATE
    cny_cost = num(row.get("1688采购价"))
    real_goods = 0.0
    if cny_cost > 0:
        fx = _assumption(assumptions, "fx_cny_per_local", 0.0)
        if fx <= 0:
            fx = _fx_for_row(row)
        if fx > 0:
            real_goods = cny_cost / fx
            profit_label = "真实采购价（1688 · CNY 折本币）"
    goods = real_goods if real_goods > 0 else price * goods_ratio
    duty_cost = goods * duty_r
    last_cost = last_myr * (1 + ret + cod)
    wh_cost = wh_myr * (1 + ret + cod)
    ret_cost = ret * retfee
    cod_cost = cod * codfee
    loss = ret * goods * (1 - resale) + cod * goods * (1 - cod_resale)
    comm_cost = price * platform_r * eff
    pay_cost = price * pay_r * eff
    withdraw_cost = price * withdraw_r * eff
    creator_cost = price * creator_r * eff
    tax_cost = price * tax_r * eff
    total = sum([goods, duty_cost, last_cost, wh_cost, ret_cost, cod_cost, loss,
                 comm_cost, pay_cost, withdraw_cost, creator_cost, tax_cost,
                 ad_myr, other_myr])
    profit = rev - total
    margin = profit / price if price else 0.0
    return {
        "可估算": True,
        "估算单件净利": round(profit, 2),
        "估算净利率": round(margin, 4),
        "利润口径": profit_label,
    }


# 批量选品 profit 配置段的字段分组：比率(0..1) / 固定单均费用(≥0)。
PROFIT_RATIO_KEYS = ("goods_cost_ratio", "duty_rate", "platform_rate", "payment_rate",
                     "withdraw_rate", "creator_rate", "tax_rate", "return_rate", "cod_rate",
                     "resale_ratio", "cod_resale_ratio")
PROFIT_MONEY_KEYS = ("last_cost_myr", "wh_cost_myr", "other_cost_myr", "ad_cost_myr",
                     "retfee_myr", "codfee_myr")
# 离线汇率覆盖（1 本币 = ? CNY）；0 表示未覆盖，回落按国家名匹配离线表。
PROFIT_FX_KEYS = ("fx_cny_per_local",)


def _ratio_value(raw: Any, default: float) -> float:
    """比率归一到 0..1：输入 18 或 18% 都按百分数，0.18 按小数；非法回落默认。"""
    try:
        v = float(str(raw or "").strip().replace("%", "").replace(",", ""))
    except Exception:
        return default
    v = v / 100.0 if v > 1.0 else v
    return min(1.0, max(0.0, v))


def _money_value(raw: Any, default: float) -> float:
    try:
        v = float(str(raw or "").strip().replace(",", ""))
    except Exception:
        return default
    return max(0.0, v)


def normalize_profit_cfg(raw: Optional[Dict[str, Any]],
                         defaults: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """规整 config profit 段：开关布尔、比率 0..1、固定费用 ≥0；非法/越界回落默认。

    纯本地无副作用；UI 保存与自检都走这里，避免手填 config.json 时把率写成 >1 的百分数。
    """
    raw = raw or {}
    d = dict(DEFAULT_PROFIT_ASSUMPTIONS)
    if isinstance(defaults, dict):
        d.update(defaults)
    out: Dict[str, Any] = {"enabled": bool(raw.get("enabled", False))}
    out["min_margin"] = round(_ratio_value(raw.get("min_margin", d.get("min_margin", 0.18)),
                                           float(d.get("min_margin", 0.18))), 4)
    for k in PROFIT_RATIO_KEYS:
        out[k] = round(_ratio_value(raw.get(k, d.get(k)), float(d.get(k, 0.0))), 4)
    for k in PROFIT_MONEY_KEYS:
        out[k] = round(_money_value(raw.get(k, d.get(k)), float(d.get(k, 0.0))), 2)
    for k in PROFIT_FX_KEYS:
        out[k] = round(_money_value(raw.get(k, d.get(k)), float(d.get(k, 0.0))), 4)
    return out


def ai_judge(row: Dict[str, Any]) -> Dict[str, Any]:
    """规则化跟品判断：只用能验证的字段计分，缺失项不估算、不冒充。

    输出不再只是一个模糊的 A/B/C：
    - 数据完整度：告诉用户这条数据够不够做决策；
    - 单件佣金 / 7天佣金池：直接算钱，不碰没有依据的利润；
    - 跟品建议：建议跟 / 小量试 / 观察 / 先补详情 / 放弃；
    - 跟品理由：把“为什么”写清楚，避免只给一个分数。
    """
    sales7 = num(row.get("近7天销量"))
    gmv7 = num(row.get("近7天销售额"))
    sales_total = num(row.get("总销量"))
    gmv_total = num(row.get("总销售额"))
    sales_source = str(row.get("7天数据来源") or "")
    commission = num(row.get("佣金比例"))
    price_lo = num(row.get("售价下限"))
    price_hi = num(row.get("售价上限"))
    creators = num(row.get("关联达人"))
    card = num(row.get("商品卡占比"))
    video = num(row.get("视频占比"))
    live = num(row.get("直播占比"))
    creator_dist = num(row.get("达人分销占比"))
    ad = num(row.get("广告流量占比"))
    intro = str(row.get("商品简介") or "").strip()
    sku = num(row.get("SKU数"))
    trust = str(row.get("数据可信度") or "")

    detail_ok = bool(intro) or sku > 0 or creators > 0
    checks = [
        price_lo > 0,
        sales7 > 0,
        gmv7 > 0,
        commission > 0,
        creators > 0,
        (card + video) > 0,
        bool(intro),
        sku > 0,
    ]
    completeness = int(round(100 * sum(1 for x in checks if x) / len(checks)))

    demand = min(35.0, (sales7 ** 0.5) * 0.7) if sales7 > 0 else 0.0
    commission_score = min(20.0, commission * 1.8) if commission > 0 else 0.0
    price_score = 10.0 if 8 <= price_lo <= 150 else (6.0 if 5 <= price_lo <= 250 else 0.0)
    distribution = min(12.0, (card + video) * 0.2)
    creator_score = min(8.0, creator_dist * 0.2)
    if creators > 0:
        competition = 5.0 if creators <= 100 else (3.0 if creators <= 300 else (1.0 if creators <= 800 else 0.0))
    else:
        competition = 0.0
    ad_penalty = 3.0 if ad >= 30 else 0.0
    rule_score = round(max(0.0, min(90.0, demand + commission_score + price_score
                                     + distribution + creator_score + competition - ad_penalty)), 1)
    # 用真实业务结果校准：没有模型时就是规则分，有模型时按样本量加权混合。
    calib_row = dict(row)
    calib_row["数据完整度"] = completeness
    calib = selection_calibration.apply_calibration(calib_row, rule_score)
    score = float(calib.get("score") or rule_score)

    risks: List[str] = []
    hard_risks: List[str] = []
    profit_missing = commission <= 0
    if commission <= 0:
        risks.append("佣金未返回/为0，没法算达人或自播利润")
    elif commission < 5:
        hard_risks.append("佣金低于5%")
    if price_lo and price_lo < 5:
        risks.append("客单价偏低，利润薄")
    if price_hi and price_hi > 250:
        risks.append("客单价偏高，转化门槛高")
    if sales7 and sales_total and sales7 > sales_total * 1.2:
        hard_risks.append("7天销量高于总销量，口径可疑")
    if gmv7 and gmv_total and gmv7 > gmv_total * 1.2:
        hard_risks.append("7天销售额高于总销售额，口径可疑")
    if creators >= 1000:
        risks.append(f"关联达人 {int(creators)} 个，竞争激烈")
    if live >= 50:
        risks.append("直播占比过高，依赖主播")
    if ad >= 30:
        risks.append("广告流量占比高，自然流量弱")
    if detail_ok and not row.get("运费"):
        risks.append("运费未返回，到手利润需人工确认")
    if str(row.get("成交占比可信")) == "0":
        risks.append("成交渠道是页面占位值，未采信")
    if not detail_ok:
        risks.append("详情未取到，缺商品简介/SKU/达人结构")
    if trust == "低":
        hard_risks.append("数据可信度低")
    if not sales_source:
        risks.append("7天数据来源缺失")
    if sales7 and gmv7 and price_lo and price_hi:
        avg = gmv7 / max(sales7, 1)
        if avg < price_lo * 0.5:
            hard_risks.append("GMV/销量与售价背离")
    gmv_check = str(row.get("GMV校验") or "")
    if gmv_check:
        risks.append(gmv_check)

    tags: List[str] = []
    if sales7 >= 1000:
        tags.append("近期起量")
    if commission >= 15:
        tags.append("高佣金")
    if card + video >= 60:
        tags.append("自然流量型")
    if creator_dist >= 35:
        tags.append("达人驱动")
    if 8 <= price_lo <= 150:
        tags.append("价格带可跟")
    if completeness >= 75:
        tags.append("数据较全")
    if calib.get("applied"):
        tags.append("结果校准")
    if not detail_ok:
        tags.append("待补详情")
    if not tags:
        tags.append("数据不足")

    if profit_missing:
        advice = "先补详情"
    elif completeness < 45 or trust == "低" or not sales_source:
        advice = "先补详情"
    elif hard_risks:
        advice = "放弃"
    elif score >= 68:
        advice = "建议跟"
    elif score >= 50 and sales7 >= 100:
        advice = "小量试"
    elif score >= 35:
        advice = "观察"
    else:
        advice = "放弃"

    positives: List[str] = []
    if sales7 >= 500:
        positives.append(f"近7天销量 {int(sales7):,}")
    if gmv7 >= 5000:
        positives.append(f"近7天销售额 {gmv7:,.0f}")
    if commission >= 10:
        positives.append(f"佣金 {commission:.1f}%")
    if 8 <= price_lo <= 150:
        positives.append(f"客单价 {price_lo:.2f} 在可跟带")
    if card + video >= 60:
        positives.append("商品卡/视频自然流量占比较高")
    if creator_dist >= 35:
        positives.append(f"达人分销 {creator_dist:.1f}%")
    if not positives:
        positives.append("可验证的起量/利润信号不足")

    if advice == "先补详情":
        if profit_missing:
            reason = "佣金没返回，算不出单件利润和达人佣金池；先补详情里的佣金/分销数据。"
        else:
            reason = "当前只有榜单行，缺商品简介/SKU/达人结构，不能判断利润和竞争；先补详情再决定。"
    else:
        parts = positives[:2]
        if risks:
            parts.append("风险：" + risks[0])
        elif hard_risks:
            parts.append("风险：" + hard_risks[0])
        reason = "；".join(parts)
        if advice == "放弃" and hard_risks:
            reason = "；".join(hard_risks[:2])

    grade = "A" if score >= 68 else ("B" if score >= 50 else ("C" if score >= 35 else "D"))
    basis = ("按可得字段计分：销量35 / 佣金20 / 价格10 / 渠道12 / 达人8 / 竞争5；"
             "缺失项记0，不估算。数据完整度 {}%；规则分 {}；{}".format(
                 completeness, rule_score, calib.get("note") or "未校准（规则分）"))
    # 五维拆解：让"这分为什么高"能指出具体是哪三条数字，缺哪维也写明。
    try:
        breakdown = potential.explain(row)
        basis += "；五维：" + potential.brief(row)
        if advice != "先补详情" and breakdown["理由"]:
            reason = breakdown["理由文本"]
            extra = [r for r in breakdown["风险"] if r not in risks and r not in hard_risks]
            if extra:
                reason += "；风险：" + extra[0]
    except Exception as exc:
        # 拆解失败不能影响主判断：保留原分数与原理由，只记一条日志。
        from . import app_log
        app_log.warn("selection-data", "五维拆解失败：%s %s" % (type(exc).__name__, exc))

    unit_commission = round(price_lo * commission / 100.0, 2) if price_lo and commission else ""
    commission_pool = round(gmv7 * commission / 100.0, 2) if gmv7 and commission else ""

    est = estimate_profit(row)

    return {
        "AI分": score,
        "规则分": rule_score,
        "AI分校准": calib.get("note") or "未校准（规则分）",
        "AI等级": grade,
        "AI标签": " / ".join(tags),
        "AI评分口径": basis,
        "数据完整度": completeness,
        "单件佣金估算": unit_commission,
        "7天佣金池估算": commission_pool,
        "估算单件净利": est["估算单件净利"],
        "估算净利率": est["估算净利率"],
        "利润口径": est["利润口径"],
        "跟品建议": advice,
        "跟品理由": reason,
        "风险提示": "；".join(risks + hard_risks) if (risks or hard_risks) else "暂无明显风险，仍建议人工核价",
    }


def prepare(rows: Iterable[Dict[str, Any]], platform: str = "fastmoss") -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for i, raw in enumerate(rows, 1):
        row = normalize_row(dict(raw), platform)
        if not row.get("排名"):
            row["排名"] = i
        row = validate_row(row)
        row.update(ai_judge(row))
        out.append(row)
    out.sort(key=lambda x: (num(x.get("排名")) or 9999))
    return out


def csv_cell(value: Any) -> Any:
    """防止第三方标题/店铺名以 = + - @ 开头时被 Excel 当公式执行。"""
    if not isinstance(value, str):
        return value
    s = value
    if s and s.lstrip()[:1] in ("=", "+", "-", "@"):
        return "'" + s
    if s and s[:1] in ("\t", "\r"):
        return "'" + s
    return s


def export(rows: List[Dict[str, Any]], platform: str = "fastmoss",
           rank_type: str = "销量榜", country: str = "") -> Dict[str, str]:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    safe = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "_", f"{platform}_{rank_type}_{country}_{stamp}")
    csv_path = OUTPUT_DIR / f"{safe}.csv"
    json_path = OUTPUT_DIR / f"{safe}.json"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: csv_cell(row.get(k, "")) for k in FIELDS})
    json_path.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"csv": str(csv_path), "json": str(json_path), "dir": str(OUTPUT_DIR)}


def image_path(rank: int, product_id: str, url: str = "") -> Path:
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    ext = Path(url.split("?")[0]).suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp"):
        ext = ".jpg"
    key = re.sub(r"[^0-9A-Za-z_-]+", "_", product_id or "row")[:40]
    return IMAGE_DIR / f"rank{int(rank):03d}_{key}{ext}"
