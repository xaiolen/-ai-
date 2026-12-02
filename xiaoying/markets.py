# -*- coding: utf-8 -*-
"""多国家市场配置：币种符号、汇率口径、头程/履约文案随所选国家联动。

汇率为参考买入/卖出近似中值（1 外币 = ? 人民币），离线内置默认值；
后续接入实时汇率接口后，只需要刷新 MARKETS 字典即可，界面结构不用改。
人民币站点汇率恒为 1，采购/履约成本全部按本币（CNY）计。
"""
from __future__ import annotations

from typing import Any, Dict

# key: 界面国家名；currency: 本币代码；symbol: 价格前缀；fx: 1 外币 = ? CNY
MARKETS: Dict[str, Dict[str, Any]] = {
    "中国": {
        "currency": "CNY",
        "symbol": "¥",
        "fx": 1.0,
        "lang": "zh",
        "head_route": "国内仓 · 同城/跨区分拨分摊",
        "platform_note": "按国内电商后台实际佣金；示例 6%",
        "tax_note": "按增值税/平台代扣；没有填 0",
        "last_hint": "正向一程尾程配送费；回程在计算中追加",
        "wh_hint": "打包、上架、入库操作分摊",
        "cod_hint": "拒收出程+回程+操作（国内 COD 少见，非 COD 填 0）",
    },
    "马来西亚": {
        "currency": "MYR",
        "symbol": "RM",
        "fx": 1.70,
        "lang": "ms",
        "head_route": "中国到马来西亚头程分摊",
        "platform_note": "按 TikTok Shop 后台实际佣金；示例 6%",
        "tax_note": "按 SST/GST/平台代扣；没有填 0",
        "last_hint": "只填正向一程；回程在计算中追加",
        "wh_hint": "打包、上架、操作分摊",
        "cod_hint": "出程+回程+操作",
    },
    "俄罗斯": {
        "currency": "RUB",
        "symbol": "₽",
        "fx": 0.078,
        "lang": "ru",
        "head_route": "中国到俄罗斯头程（空运/陆运）分摊",
        "platform_note": "按 OZON/Wildberries 后台实际佣金；示例 12%",
        "tax_note": "按 VAT/平台代扣；没有填 0",
        "last_hint": "只填正向一程；回程在计算中追加",
        "wh_hint": "打包、上架、操作分摊",
        "cod_hint": "出程+回程+操作",
    },
    "美国": {
        "currency": "USD",
        "symbol": "$",
        "fx": 7.24,
        "lang": "en",
        "head_route": "中国到美国头程（海运/空运）分摊",
        "platform_note": "按 Amazon/TikTok Shop 后台实际佣金；示例 15%",
        "tax_note": "按 Sales Tax/平台代扣；没有填 0",
        "last_hint": "只填正向一程；回程在计算中追加",
        "wh_hint": "打包、上架、海外仓操作分摊",
        "cod_hint": "出程+回程+操作（美国非 COD，填 0）",
    },
    "日本": {
        "currency": "JPY",
        "symbol": "¥",
        "fx": 0.048,
        "lang": "ja",
        "head_route": "中国到日本头程（海运/空运）分摊",
        "platform_note": "按 TikTok Shop 日本站后台实际佣金；示例 10%",
        "tax_note": "按 JCT/平台代扣；没有填 0",
        "last_hint": "只填正向一程；回程在计算中追加",
        "wh_hint": "打包、上架、入库操作分摊",
        "cod_hint": "出程+回程+操作（日本非 COD，填 0）",
    },
}
