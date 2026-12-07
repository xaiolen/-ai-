# -*- coding: utf-8 -*-
"""利润测算页：马来西亚 TikTok Shop 汽车配件，单件利润（单情景）。

相比旧三情景版本：去掉了产品名/SKU、月订单量、固定成本与三档对比，
只保留单件口径的输入与自动结果；配色统一为深色面板，不再出现浅色块。
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk, font as tkfont
from typing import Any, Dict, List, Tuple

from . import theme
from . import smooth_scroll as smooth

C = theme.C
FAM = theme.pick_family()
_FONTS: Dict[tuple, Any] = {}


def _font(size: int, weight: str = "normal"):
    key = (int(size), str(weight))
    f = _FONTS.get(key)
    if f is None:
        try:
            f = tkfont.Font(family=FAM, size=int(size), weight=str(weight))
        except Exception:
            return (FAM, int(size), str(weight))
        _FONTS[key] = f
    return f


# (key, 标签, 格式, 默认值, 口径说明)
INPUTS: List[Tuple[str, str, str, float, str]] = [
    ("price", "售价（MYR/单，含买家运费）", "money", 65.90, "按订单实收：商品 + 买家运费 - 卖家优惠"),
    ("fx", "汇率（1 MYR = ? CNY）", "fx", 1.70, "商品、头程、认证从 CNY 折成 MYR"),
    ("commission", "平台佣金率", "pct", 0.06, "按 TikTok Shop 后台实际佣金；示例 6%"),
    ("payment", "支付手续费率", "pct", 0.02, "按收款渠道实际费率；示例 2%"),
    ("withdraw", "提现/结算费率", "pct", 0.01, "收款/提现渠道费率；示例 1%"),
    ("creator", "达人佣金率", "pct", 0.10, "按联盟/达人佣金；没有填 0"),
    ("tax", "销售税率", "pct", 0.0, "按 SST/GST/平台代扣；没有填 0"),
    ("ad", "广告费/单（MYR）", "money", 8.00, "广告花费 ÷ 下单数"),
    ("target", "目标净利率", "pct", 0.18, "低于此值不选；默认 18%"),
    ("p", "商品成本（CNY/件）", "money", 18.00, "1688/工厂含税采购价"),
    ("pack", "包装成本（CNY/件）", "money", 1.50, "纸箱、气泡袋、标签"),
    ("head", "头程运费（CNY/件）", "money", 6.00, "中国到马来西亚头程分摊"),
    ("duty", "关税/进口税率", "pct", 0.0, "按（商品+头程）计；没有填 0"),
    ("last", "尾程配送费（MYR/单，正向）", "money", 6.50, "只填正向一程；回程在计算中追加"),
    ("wh", "仓储/操作费（MYR/单，正向）", "money", 1.50, "打包、上架、操作分摊"),
    ("cert", "认证/检测分摊（CNY/件）", "money", 0.00, "一次性认证费按预计销量分摊"),
    ("other", "其他变动成本（MYR/单）", "money", 0.50, "耗材、赠品、资金占用等"),
    ("ret", "退货率", "pct", 0.08, "退款/退货订单占比；新品类用保守值"),
    ("resale", "退货可售比例", "pct", 0.50, "退回后可二次销售的比例"),
    ("retfee", "退货处理费（MYR/次）", "money", 3.00, "质检、重新包装、回程补贴"),
    ("cod", "COD 拒收率", "pct", 0.05, "COD 订单被拒收占比；非 COD 填 0"),
    ("codfee", "COD 拒收处理费（MYR/次）", "money", 6.50, "出程+回程+操作"),
    ("codresale", "拒收商品可售比例", "pct", 0.80, "拒收退回后可二次销售的比例"),
]

OUTPUTS: List[Tuple[str, str, str]] = [
    ("eff", "有效成交率", "pct"),
    ("rev", "有效收入/单", "money"),
    ("goods", "商品+包装+头程+认证（MYR）", "money"),
    ("duty_cost", "关税/进口税（MYR）", "money"),
    ("last_cost", "正向尾程配送（MYR）", "money"),
    ("wh_cost", "仓储/操作（MYR）", "money"),
    ("ret_cost", "退货处理（MYR）", "money"),
    ("cod_cost", "COD 拒收处理（MYR）", "money"),
    ("loss", "退货/拒收商品损耗（MYR）", "money"),
    ("comm_cost", "平台佣金（MYR）", "money"),
    ("pay_cost", "支付手续费（MYR）", "money"),
    ("wd_cost", "提现/结算费（MYR）", "money"),
    ("creator_cost", "达人佣金（MYR）", "money"),
    ("tax_cost", "销售税（MYR）", "money"),
    ("ad_cost", "广告费（MYR）", "money"),
    ("other_cost", "其他变动成本（MYR）", "money"),
    ("total", "总成本（MYR/单）", "money"),
    ("gross", "粗毛利润（MYR/单）", "money"),
    ("gross_margin", "粗毛利率", "pct"),
    ("profit", "单均净利（MYR/单）", "money"),
    ("margin", "单均净利率", "pct"),
    ("be_price", "保本售价（MYR/单）", "money"),
    ("be_ad", "保本广告费/单（MYR）", "money"),
    ("be_roas", "保本 ROAS", "roas"),
    ("status", "是否达到目标净利率", "text"),
]

SECTIONS = {
    "price": "一、商品与售价",
    "p": "二、商品与履约成本",
    "ret": "三、退货与 COD",
    "eff": "四、利润计算（自动）",
}

KEY_ROWS = {"profit", "margin", "be_price", "be_ad", "be_roas", "status"}

# 目标国：名称 -> (币种代码, 符号, 1 当地币 = ? CNY, 各成本项口径提示)。人民币口径 fx=1，此时全表按 CNY 计。
COUNTRIES: List[Tuple[str, str, str, float, Dict[str, str]]] = [
    ("中国", "CNY", "¥", 1.0, {
        "head": "国内头程/调拨分摊（人民币计价）",
        "commission": "平台佣金率：按国内电商后台实际佣金",
        "tax": "销售税率：按国内增值税/平台代扣；没有填 0",
        "last": "尾程配送费（CNY/单，正向）",
        "wh": "仓储/操作费（CNY/单，正向）",
        "cod": "COD 拒收率：货到付款订单被拒收占比；非 COD 填 0",
    }),
    ("马来西亚", "MYR", "RM", 1.70, {
        "head": "中国到马来西亚头程分摊",
        "commission": "平台佣金率：按 TikTok Shop 后台实际佣金；示例 6%",
        "tax": "销售税率：按 SST/GST/平台代扣；没有填 0",
        "last": "尾程配送费（MYR/单，正向）",
        "wh": "仓储/操作费（MYR/单，正向）",
        "cod": "COD 拒收率：COD 订单被拒收占比；非 COD 填 0",
    }),
    ("美国", "USD", "$", 7.10, {
        "head": "中国到美国头程分摊",
        "commission": "平台佣金率：按 TikTok Shop US / Amazon 后台实际佣金",
        "tax": "销售税率：按各州销售税/平台代扣；没有填 0",
        "last": "尾程配送费（USD/单，正向）",
        "wh": "仓储/操作费（USD/单，正向）",
        "cod": "COD 拒收率：美国站基本无 COD，填 0",
    }),
    ("日本", "JPY", "¥", 0.048, {
        "head": "中国到日本头程分摊",
        "commission": "平台佣金率：按 TikTok Shop JP / 乐天后台实际佣金",
        "tax": "销售税率：按日本消费税 JCT；没有填 0",
        "last": "尾程配送费（JPY/单，正向）",
        "wh": "仓储/操作费（JPY/单，正向）",
        "cod": "COD 拒收率：日本站基本无 COD，填 0",
    }),
    ("俄罗斯", "RUB", "₽", 0.078, {
        "head": "中国到俄罗斯头程分摊",
        "commission": "平台佣金率：按 OZON / Wildberries 后台实际佣金",
        "tax": "销售税率：按俄罗斯增值税/平台代扣；没有填 0",
        "last": "尾程配送费（RUB/单，正向）",
        "wh": "仓储/操作费（RUB/单，正向）",
        "cod": "COD 拒收率：货到付款订单被拒收占比；非 COD 填 0",
    }),
]
COUNTRY_NAMES = [c[0] for c in COUNTRIES]

# ---------------------------------------------------------------- 平台口径
# TK = 跨境（外币口径，费率按目标国细算）；抖音 = 国内（人民币口径，抖店费用结构）
PLATFORM_VALUES = ["选择平台", "TK", "抖音"]

# 抖音（国内）口径：字段文案 + 说明整体换成国内费用结构
DOMESTIC_TEXT: Dict[str, Tuple[str, str]] = {
    "price": ("售价（CNY/单，含买家运费）", "按订单实收：商品 + 买家运费 - 卖家补贴/优惠"),
    "commission": ("平台佣金率", "抖店类目技术服务费；示例 5%"),
    "payment": ("支付手续费率", "抖音支付/微信/支付宝收款；示例 0.6%"),
    "withdraw": ("提现/结算费率", "货款提现/结算渠道费率；示例 1%"),
    "creator": ("达人佣金率", "精选联盟达人佣金；没有填 0"),
    "tax": ("销售税率", "增值税/平台代扣；小规模可填 0 或 1%"),
    "ad": ("广告费/单（CNY）", "千川投放花费 ÷ 成交单数"),
    "p": ("商品成本（CNY/件）", "1688/工厂含税采购价"),
    "pack": ("包装成本（CNY/件）", "纸箱、气泡袋、面单"),
    "head": ("国内调拨/入仓分摊（CNY/件）", "工厂到分拨仓/云仓的运费分摊"),
    "duty": ("消费税/附加税率", "国内无进口关税；没有填 0"),
    "last": ("快递配送费（CNY/单，正向）", "三通一达/极兔面单+派送；偏远加价另算"),
    "wh": ("仓储/打包操作费（CNY/单）", "云仓操作、上架、耗材分摊"),
    "cert": ("质检/备案分摊（CNY/件）", "一次性质检/备案费按预计销量分摊"),
    "other": ("其他变动成本（CNY/单）", "赠品、运费险、资金占用等"),
    "ret": ("退货率", "退款/退货订单占比；服饰类偏高"),
    "retfee": ("退货处理费（CNY/次）", "退回运费、质检、重新包装"),
    "cod": ("货到付款占比", "抖音多为在线支付，可填 0"),
    "codfee": ("拒收处理费（CNY/次）", "拒收退回运费 + 操作"),
}


# 各目标国三情景（保守/基准/乐观）默认示例：本地币口径，恢复示例时按当前国家回填。
MARKET_DEFAULTS: Dict[str, Dict[str, Tuple[float, float, float]]] = {
    "中国": {
        "price": (59.90, 65.90, 72.00), "commission": (0.06, 0.06, 0.05),
        "payment": (0.01, 0.01, 0.01), "withdraw": (0.01, 0.01, 0.01),
        "creator": (0.08, 0.10, 0.12),
        "tax": (0.0, 0.0, 0.0), "ad": (5.00, 8.00, 10.00),
        "p": (15.00, 18.00, 22.00), "pack": (1.20, 1.50, 1.80),
        "head": (3.00, 6.00, 8.00), "duty": (0.0, 0.0, 0.0),
        "last": (5.00, 6.50, 7.50), "wh": (1.20, 1.50, 1.80),
        "cert": (0.00, 0.00, 0.00), "other": (0.50, 0.50, 0.80),
        "ret": (0.06, 0.08, 0.10), "retfee": (2.00, 3.00, 3.50),
        "cod": (0.03, 0.05, 0.08), "codfee": (5.00, 6.50, 7.00),
    },
    "马来西亚": {
        "price": (59.90, 65.90, 72.00), "commission": (0.06, 0.06, 0.05),
        "payment": (0.02, 0.02, 0.02), "withdraw": (0.01, 0.01, 0.01),
        "creator": (0.08, 0.10, 0.12),
        "tax": (0.0, 0.0, 0.0), "ad": (6.00, 8.00, 10.00),
        "p": (15.00, 18.00, 22.00), "pack": (1.20, 1.50, 1.80),
        "head": (4.00, 6.00, 8.00), "duty": (0.0, 0.0, 0.0),
        "last": (5.00, 6.50, 7.50), "wh": (1.20, 1.50, 1.80),
        "cert": (0.00, 0.00, 0.00), "other": (0.50, 0.50, 0.80),
        "ret": (0.06, 0.08, 0.10), "retfee": (2.50, 3.00, 3.50),
        "cod": (0.04, 0.05, 0.08), "codfee": (5.00, 6.50, 7.00),
    },
    "美国": {
        "price": (12.99, 15.99, 18.99), "commission": (0.08, 0.08, 0.07),
        "payment": (0.03, 0.03, 0.03), "withdraw": (0.01, 0.01, 0.01),
        "creator": (0.08, 0.10, 0.12),
        "tax": (0.0, 0.0, 0.0), "ad": (1.50, 2.50, 3.50),
        "p": (2.20, 2.80, 3.40), "pack": (0.20, 0.25, 0.30),
        "head": (0.60, 0.90, 1.20), "duty": (0.05, 0.05, 0.08),
        "last": (3.50, 4.50, 5.50), "wh": (0.50, 0.70, 0.90),
        "cert": (0.00, 0.00, 0.00), "other": (0.20, 0.30, 0.40),
        "ret": (0.05, 0.07, 0.09), "retfee": (1.50, 2.00, 2.50),
        "cod": (0.0, 0.0, 0.0), "codfee": (0.00, 0.00, 0.00),
    },
    "日本": {
        "price": (1980.0, 2480.0, 2980.0), "commission": (0.08, 0.08, 0.07),
        "payment": (0.02, 0.02, 0.02), "withdraw": (0.01, 0.01, 0.01),
        "creator": (0.08, 0.10, 0.12),
        "tax": (0.10, 0.10, 0.10), "ad": (300.0, 400.0, 500.0),
        "p": (320.0, 380.0, 460.0), "pack": (25.0, 30.0, 35.0),
        "head": (80.0, 120.0, 160.0), "duty": (0.0, 0.0, 0.0),
        "last": (500.0, 650.0, 750.0), "wh": (120.0, 150.0, 180.0),
        "cert": (0.0, 0.0, 0.0), "other": (50.0, 50.0, 80.0),
        "ret": (0.05, 0.07, 0.09), "retfee": (300.0, 400.0, 450.0),
        "cod": (0.0, 0.0, 0.0), "codfee": (0.0, 0.0, 0.0),
    },
    "俄罗斯": {
        "price": (690.0, 890.0, 1090.0), "commission": (0.12, 0.12, 0.10),
        "payment": (0.03, 0.03, 0.03), "withdraw": (0.01, 0.01, 0.01),
        "creator": (0.08, 0.10, 0.12),
        "tax": (0.0, 0.0, 0.0), "ad": (90.0, 120.0, 150.0),
        "p": (230.0, 280.0, 340.0), "pack": (20.0, 25.0, 30.0),
        "head": (60.0, 90.0, 120.0), "duty": (0.0, 0.0, 0.0),
        "last": (180.0, 240.0, 280.0), "wh": (40.0, 50.0, 60.0),
        "cert": (0.0, 0.0, 0.0), "other": (30.0, 30.0, 50.0),
        "ret": (0.06, 0.08, 0.10), "retfee": (150.0, 200.0, 240.0),
        "cod": (0.05, 0.07, 0.10), "codfee": (250.0, 300.0, 340.0),
    },
}



def _fmt(value: float, kind: str) -> str:
    if kind == "pct":
        return f"{value * 100:.1f}%"
    if kind == "roas":
        return f"{value:.2f} x"
    if kind == "text":
        return str(value)
    return f"{value:,.2f}"


def _parse(raw: str, kind: str) -> float:
    s = str(raw or "").strip().replace(",", "").replace("RM", "").replace("¥", "").replace("×", "").replace("x", "")
    if kind == "pct":
        if "%" in s:
            s = s.replace("%", "").strip()
            try:
                return float(s) / 100.0
            except Exception:
                return 0.0
        try:
            v = float(s)
        except Exception:
            return 0.0
        if v > 1.0 and v <= 100.0:
            v /= 100.0
        return v
    try:
        return float(s)
    except Exception:
        return 0.0


class ProfitPage(tk.Frame):
    """单件利润测算表，深色面板，改蓝色输入自动重算。"""

    def __init__(self, master: tk.Misc, on_back=None) -> None:
        super().__init__(master, bg=C["bg"])
        self.on_back = on_back
        self.vars: Dict[str, tk.StringVar] = {}
        self.out_vars: Dict[str, tk.StringVar] = {}
        self.out_labels: Dict[str, tk.Label] = {}
        self.input_labels: Dict[str, tk.Label] = {}
        self.note_labels: Dict[str, tk.Label] = {}
        self.out_title_labels: Dict[str, tk.Label] = {}
        self._base_input_text: Dict[str, str] = {}
        self._base_out_text: Dict[str, str] = {}
        self.country_var = tk.StringVar(value="马来西亚")
        self.platform_var = tk.StringVar(value="选择平台")
        self._platform = "tk"
        self._cur_code, self._cur_sym = "MYR", "RM"
        self._calc_job = None
        self._build()
        self._schedule_calc()

    # ------------------------------------------------------------ 页面骨架
    def _build(self) -> None:
        head = tk.Frame(self, bg=C["panel"])
        head.pack(fill="x")
        left = tk.Frame(head, bg=C["panel"])
        left.pack(side="left", padx=(28, 10), pady=(16, 12))
        tk.Label(left, text="小莹  /  利润测算", bg=C["panel"], fg=C["sub"],
                 font=_font(9, "bold")).pack(anchor="w")
        tk.Label(left, text="单件利润测算", bg=C["panel"], fg=C["text"],
                 font=_font(20, "bold")).pack(anchor="w", pady=(2, 0))
        tk.Label(left, text="改深色输入自动重算 · 不把 18% 纸面利润当真",
                 bg=C["panel"], fg=C["sub"], font=_font(10)).pack(anchor="w", pady=(4, 0))
        right = tk.Frame(head, bg=C["panel"])
        right.pack(side="right", padx=(10, 22), pady=(18, 12))
        if self.on_back:
            tk.Button(right, text="←  返回选品", command=self.on_back, bd=0,
                      bg=C["panel"], fg=C["accent"], activebackground=C["hover"],
                      font=_font(10), cursor="hand2").pack(side="left", padx=(0, 8))
        tk.Button(right, text="恢复示例", command=self._reset_examples, bd=0,
                  bg=C["panel2"], fg=C["sub"], activebackground=C["hover"],
                  font=_font(10), padx=10, pady=5, cursor="hand2",
                  highlightthickness=1, highlightbackground=C["line"]).pack(side="left")

        # “选择平台”放左边、紧贴标题：右手不用跨半个屏幕去点
        pick = tk.Frame(left, bg=C["panel"])
        pick.pack(anchor="w", pady=(8, 0))
        tk.Label(pick, text="平台", bg=C["panel"], fg=C["sub"],
                 font=_font(10, "bold")).pack(side="left", padx=(0, 6))
        combo = ttk.Combobox(pick, textvariable=self.platform_var,
                             values=PLATFORM_VALUES, state="readonly",
                             width=12, font=_font(11))
        combo.pack(side="left")
        combo.bind("<<ComboboxSelected>>", self._on_platform_pick)
        self.platform_combo = combo
        tk.Label(pick, text="TK＝跨境外币 · 抖音＝国内人民币", bg=C["panel"],
                 fg=C["sub"], font=_font(9)).pack(side="left", padx=(10, 0))

        tk.Frame(self, bg=C["line"], height=1).pack(fill="x")

        # 顶部结论条
        self.summary = tk.Frame(self, bg=C["bg"])
        self.summary.pack(fill="x", padx=18, pady=(12, 4))
        card = tk.Frame(self.summary, bg=C["panel"], highlightthickness=1,
                        highlightbackground=C["line"])
        card.pack(side="left", fill="x", expand=True, padx=(0, 8))
        tk.Label(card, text="净利率", bg=C["panel"], fg=C["sub"],
                 font=_font(9, "bold")).pack(anchor="w", padx=10, pady=(7, 0))
        self.margin_lbl = tk.Label(card, text="—", bg=C["panel"], fg=C["text"],
                                   font=_font(18, "bold"))
        self.margin_lbl.pack(anchor="w", padx=10)
        self.status_lbl = tk.Label(card, text="", bg=C["panel"], fg=C["sub"],
                                   font=_font(9))
        self.status_lbl.pack(anchor="w", padx=10, pady=(0, 7))
        gr = tk.Frame(self.summary, bg=C["panel"], highlightthickness=1,
                      highlightbackground=C["line"])
        gr.pack(side="left", fill="x", expand=True, padx=(0, 8))
        tk.Label(gr, text="粗毛利润", bg=C["panel"], fg=C["sub"],
                 font=_font(9, "bold")).pack(anchor="w", padx=10, pady=(7, 0))
        self.gross_lbl = tk.Label(gr, text="—", bg=C["panel"], fg=C["text"],
                                  font=_font(18, "bold"))
        self.gross_lbl.pack(anchor="w", padx=10)
        self.gross_margin_lbl = tk.Label(gr, text="", bg=C["panel"], fg=C["sub"],
                                         font=_font(9))
        self.gross_margin_lbl.pack(anchor="w", padx=10, pady=(0, 7))
        be = tk.Frame(self.summary, bg=C["panel2"])
        be.pack(side="left", fill="x", expand=True)
        tk.Label(be, text="保本售价", bg=C["panel2"], fg=C["sub"],
                 font=_font(9, "bold")).pack(anchor="w", padx=12, pady=(7, 0))
        self.be_price_lbl = tk.Label(be, text="—", bg=C["panel2"], fg=C["text"],
                                     font=_font(14, "bold"))
        self.be_price_lbl.pack(anchor="w", padx=12)
        self.be_roas_lbl = tk.Label(be, text="", bg=C["panel2"], fg=C["sub"],
                                    font=_font(9))
        self.be_roas_lbl.pack(anchor="w", padx=12, pady=(0, 7))

        # 主体滚动表
        wrap = tk.Frame(self, bg=C["bg"])
        wrap.pack(fill="both", expand=True, padx=18, pady=(4, 14))
        self.canvas = tk.Canvas(wrap, bg=C["panel"], highlightthickness=0, bd=0)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        smooth.bind_scrollbar(self.canvas, sb)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=C["panel"])
        self._win = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._on_body)
        self.canvas.bind("<Configure>", self._on_canvas)
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.canvas.bind("<Button-4>", self._wheel)
        self.canvas.bind("<Button-5>", self._wheel)
        self.body.bind("<MouseWheel>", self._wheel)
        self.body.bind("<Button-4>", self._wheel)
        self.body.bind("<Button-5>", self._wheel)
        self._build_table()
        self._apply_country(self.country_var.get(), set_fx=False)
        self._bind_wheel(self.body)
        self._on_body()

    def _bind_wheel(self, widget) -> None:
        """递归把滚轮绑到 body 内所有子控件，避免悬停在输入框/标签上时滚轮被吃掉。"""
        try:
            widget.bind("<MouseWheel>", self._wheel)
            widget.bind("<Button-4>", self._wheel)
            widget.bind("<Button-5>", self._wheel)
        except Exception:
            pass
        for child in widget.winfo_children():
            self._bind_wheel(child)

    def _wheel(self, event) -> None:
        # 一格滚轮 = 3 行；兼容 Windows MouseWheel 与 Linux Button-4/5
        try:
            if getattr(event, "num", None) == 4:
                steps = -3
            elif getattr(event, "num", None) == 5:
                steps = 3
            else:
                d = getattr(event, "delta", 0) or 0
                if d == 0:
                    return "break"
                steps = -3 if d > 0 else 3
            if smooth.scroll(self.canvas, steps):
                return "break"
            self.canvas.yview_scroll(steps, "units")
            return "break"
        except Exception:
            return "break"

    def _on_body(self, _event=None) -> None:
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        except Exception:
            pass

    def _on_canvas(self, event) -> None:
        try:
            self.canvas.itemconfigure(self._win, width=event.width)
        except Exception:
            pass

    # ------------------------------------------------------------ 表格构建
    def _build_table(self) -> None:
        b = self.body
        b.grid_columnconfigure(0, weight=0, minsize=246)
        # 数值列要同时装下输入框和目标国下拉，别把下拉挤成一条
        b.grid_columnconfigure(1, weight=0, minsize=214)
        b.grid_columnconfigure(2, weight=1, minsize=250)

        r = 0
        for c, text in enumerate(("项目", "数值", "口径 / 说明")):
            lab = tk.Label(b, text=text, bg=C["panel2"], fg=C["text"],
                           font=_font(10, "bold"), anchor="w" if c == 0 else "center")
            lab.grid(row=r, column=c, sticky="nsew", padx=(12 if c == 0 else 4, 4),
                     pady=8)
        r += 1

        for key, label, fmt, default, note in INPUTS:
            if key in SECTIONS:
                r = self._section_row(r, SECTIONS[key])
            var = tk.StringVar(value=_fmt(default, fmt))
            self.vars[key] = var
            var.trace_add("write", lambda *_: self._schedule_calc())
            self._base_input_text[key] = label
            lab = tk.Label(b, text=label, bg=C["panel"], fg=C["text"], font=_font(10),
                           anchor="w", justify="left", wraplength=235)
            lab.grid(row=r, column=0, sticky="w", padx=12, pady=3)
            self.input_labels[key] = lab
            if key == "fx":
                # 汇率右边跟一个目标国下拉：切国家 -> 汇率与全表币种一起切
                cell = tk.Frame(b, bg=C["panel"])
                cell.grid(row=r, column=1, sticky="ew", padx=4, pady=3)
                cell.columnconfigure(0, weight=1)
                tk.Entry(cell, textvariable=var, bg=C["panel2"], fg=C["text"],
                         relief="flat", justify="right", font=_font(10),
                         highlightthickness=1, highlightbackground=C["line"],
                         highlightcolor=C["accent"]).grid(
                    row=0, column=0, sticky="ew", ipady=4)
                combo = ttk.Combobox(cell, textvariable=self.country_var,
                                     values=COUNTRY_NAMES, state="readonly",
                                     width=9, font=_font(10))
                combo.grid(row=0, column=1, padx=(4, 0))
                combo.bind("<<ComboboxSelected>>", self._on_country_pick)
                self.country_combo = combo
            else:
                tk.Entry(b, textvariable=var, bg=C["panel2"], fg=C["text"],
                         relief="flat", justify="right", font=_font(10),
                         highlightthickness=1, highlightbackground=C["line"],
                         highlightcolor=C["accent"]).grid(
                    row=r, column=1, sticky="ew", padx=4, pady=3, ipady=4)
            note_lab = tk.Label(b, text=note, bg=C["panel"], fg=C["sub"], font=_font(9),
                                anchor="w", justify="left", wraplength=250)
            note_lab.grid(row=r, column=2, sticky="w", padx=8, pady=3)
            self.note_labels[key] = note_lab
            r += 1

        for key, label, fmt in OUTPUTS:
            if key in SECTIONS:
                r = self._section_row(r, SECTIONS[key])
            var = tk.StringVar(value="—")
            self.out_vars[key] = var
            self._base_out_text[key] = label
            title = tk.Label(b, text=self._cur_label(label), bg=C["panel"], fg=C["text"],
                             font=_font(10), anchor="w", justify="left", wraplength=235)
            title.grid(row=r, column=0, sticky="w", padx=12, pady=3)
            self.out_title_labels[key] = title
            lab = tk.Label(b, textvariable=var, bg=C["panel2"], fg=C["text"],
                           font=_font(10, "bold" if key in KEY_ROWS else "normal"),
                           anchor="e")
            lab.grid(row=r, column=1, sticky="ew", padx=4, pady=3)
            self.out_labels[key] = lab
            tk.Label(b, text="", bg=C["panel"], font=_font(9)).grid(
                row=r, column=2, sticky="w", padx=8, pady=3)
            r += 1

        tk.Frame(b, bg=C["line"], height=1).grid(row=r, column=0, columnspan=3,
                                                 sticky="ew", padx=12, pady=(10, 6))
        r += 1
        tk.Label(b, text="示例值只用于演示，不是平台真实费率，也不是选品建议。深色框内可以改；结果是自动算的。",
                 bg=C["panel"], fg=C["sub"], font=_font(9), anchor="w", justify="left",
                 wraplength=920).grid(row=r, column=0, columnspan=3, sticky="w",
                                      padx=12, pady=(0, 12))

    def _platform_row(self, r: int) -> int:
        """汇率下面的“选择平台”：默认什么都不选，选 TK 走跨境、选抖音走国内。"""
        b = self.body
        tk.Label(b, text="选择平台", bg=C["panel"], fg=C["text"], font=_font(10),
                 anchor="w").grid(row=r, column=0, sticky="w", padx=12, pady=3)
        cell = tk.Frame(b, bg=C["panel"])
        cell.grid(row=r, column=1, sticky="ew", padx=4, pady=3)
        combo = ttk.Combobox(cell, textvariable=self.platform_var,
                             values=PLATFORM_VALUES, state="readonly",
                             width=12, font=_font(10))
        combo.grid(row=0, column=0, sticky="w")
        combo.bind("<<ComboboxSelected>>", self._on_platform_pick)
        self.platform_combo = combo
        self.platform_note = tk.Label(
            b, text="TK = 跨境（外币口径）；抖音 = 国内（人民币口径）。切换后整页费用一起换",
            bg=C["panel"], fg=C["sub"], font=_font(9), anchor="w", justify="left",
            wraplength=250)
        self.platform_note.grid(row=r, column=2, sticky="w", padx=8, pady=3)
        return r + 1

    def _on_platform_pick(self, _event=None) -> None:
        pick = str(self.platform_var.get() or "")
        if pick == "抖音":
            self._platform = "douyin"
            try:
                self.country_combo.configure(values=["中国"])
            except Exception:
                pass
            self._apply_country("中国")
            if getattr(self, "platform_note", None) is not None:
                self.platform_note.configure(
                    text="国内口径：CNY 结算，佣金/支付/快递/退货按抖店实际填")
        elif pick == "TK":
            self._platform = "tk"
            try:
                self.country_combo.configure(
                    values=[c[0] for c in COUNTRIES if c[0] != "中国"])
            except Exception:
                pass
            cur = str(self.country_var.get() or "")
            if cur in ("", "中国"):
                cur = "马来西亚"
            self._apply_country(cur)
            if getattr(self, "platform_note", None) is not None:
                self.platform_note.configure(
                    text="跨境口径：按目标国币种换算，费率已细化，不需改动")
        else:
            # “选择平台”：回到默认跨境（马来西亚）口径，不强制任何业务参数
            self._platform = "tk"
            try:
                self.country_combo.configure(values=COUNTRY_NAMES)
            except Exception:
                pass
            cur = str(self.country_var.get() or "")
            if cur in ("", "中国"):
                cur = "马来西亚"
            self._apply_country(cur)
            if getattr(self, "platform_note", None) is not None:
                self.platform_note.configure(
                    text="TK = 跨境（外币口径）；抖音 = 国内（人民币口径）。切换后整页费用一起换")

    def _apply_platform_labels(self) -> None:
        """平台=抖音时，把字段名与口径说明整体换成国内费用结构。"""
        if getattr(self, "_platform", "tk") != "douyin":
            return
        for key, (label, note) in DOMESTIC_TEXT.items():
            lab = self.input_labels.get(key)
            if lab is not None:
                try:
                    lab.configure(text=label)
                except Exception:
                    pass
            note_lab = self.note_labels.get(key)
            if note_lab is not None:
                try:
                    note_lab.configure(text=note)
                except Exception:
                    pass

    def _section_row(self, r: int, text: str) -> int:
        b = self.body
        f = tk.Frame(b, bg=C["accent2"])
        f.grid(row=r, column=0, columnspan=3, sticky="ew", pady=(8, 2))
        tk.Label(f, text=text, bg=C["accent2"], fg="#FFFFFF", font=_font(10, "bold"),
                 anchor="w").pack(fill="x", padx=12, pady=5)
        return r + 1

    # ------------------------------------------------------------ 目标国 / 币种联动
    def _cur_label(self, text: str) -> str:
        return str(text).replace("MYR", self._cur_code)

    def _on_country_pick(self, _event=None) -> None:
        self._apply_country(self.country_var.get())

    def _apply_country(self, name: str, set_fx: bool = True) -> None:
        """切目标国：汇率、全表币种标签、各成本项提示词一起切；人民币成本项不动。"""
        info = None
        for c in COUNTRIES:
            if c[0] == name:
                info = c
                break
        if info is None:
            info = COUNTRIES[1]
        name, code, sym, rate, hints = info
        self._cur_code, self._cur_sym = code, sym
        try:
            self.country_var.set(name)
        except Exception:
            pass
        for key, lab in self.input_labels.items():
            base = self._base_input_text.get(key, "")
            if key == "fx":
                lab.configure(text="汇率")
            else:
                lab.configure(text=base.replace("MYR", code))
        # 按目标国回填各成本项的口径提示（头程/佣金/税/尾程/仓储/COD）
        for key, hint in hints.items():
            note_lab = self.note_labels.get(key)
            if note_lab is not None:
                note_lab.configure(text=hint)
        fx_note = self.note_labels.get("fx")
        if fx_note is not None:
            fx_note.configure(
                text=("人民币口径：全表按 CNY 计，不需要折算" if name == "中国"
                      else f"商品、头程、认证从 CNY 折成 {code}"))
        for key, lab in self.out_title_labels.items():
            lab.configure(text=self._cur_label(self._base_out_text.get(key, "")))
        # 国内口径的文案要在换币之后覆盖，否则又被 MYR->CNY 的替换刷回跨境话术
        self._apply_platform_labels()
        if set_fx and "fx" in self.vars:
            self.vars["fx"].set(f"{rate:g}")
        # 切国家后立刻重算，别让数字比标签晚一拍（看起来像没生效）
        if self._calc_job:
            try:
                self.after_cancel(self._calc_job)
            except Exception:
                pass
            self._calc_job = None
        self._recalc()

    # ------------------------------------------------------------ 计算
    def _schedule_calc(self) -> None:
        if self._calc_job:
            try:
                self.after_cancel(self._calc_job)
            except Exception:
                pass
        self._calc_job = self.after(110, self._recalc)

    def _v(self, key: str) -> float:
        return _parse(self.vars[key].get(), self._kind(key))

    @staticmethod
    def _kind(key: str) -> str:
        for k, _l, fmt, _d, _n in INPUTS:
            if k == key:
                return fmt
        return "money"

    def _one(self) -> Dict[str, float]:
        g = self._v
        price, fx = g("price"), g("fx")
        comm_r, pay_r, wd_r, creator_r, tax_r = (g("commission"), g("payment"),
                                                  g("withdraw"), g("creator"), g("tax"))
        ad = g("ad")
        p, pack, head, duty_r = g("p"), g("pack"), g("head"), g("duty")
        last, wh, cert, other = g("last"), g("wh"), g("cert"), g("other")
        ret, resale, retfee = g("ret"), g("resale"), g("retfee")
        cod, codfee, codresale = g("cod"), g("codfee"), g("codresale")
        target = g("target")

        eff = max(0.0, 1.0 - ret - cod)
        rev = price * eff
        goods = (p + pack + head + cert) / fx if fx else 0.0
        duty_cost = (p + head) / fx * duty_r if fx else 0.0
        last_cost = last * (1 + ret + cod)
        wh_cost = wh * (1 + ret + cod)
        ret_cost = ret * retfee
        cod_cost = cod * codfee
        loss = ret * goods * (1 - resale) + cod * goods * (1 - codresale)
        comm_cost = price * comm_r * eff
        pay_cost = price * pay_r * eff
        wd_cost = price * wd_r * eff
        creator_cost = price * creator_r * eff
        tax_cost = price * tax_r * eff
        ad_cost = ad
        other_cost = other
        total = sum([goods, duty_cost, last_cost, wh_cost, ret_cost, cod_cost, loss,
                     comm_cost, pay_cost, wd_cost, creator_cost, tax_cost, ad_cost, other_cost])
        gross = rev - (goods + duty_cost + last_cost + wh_cost + loss)
        gross_margin = gross / price if price else 0.0
        profit = rev - total
        margin = profit / price if price else 0.0
        denom = eff * (1 - comm_r - pay_r - wd_r - creator_r - tax_r)
        be_price = (total - (comm_cost + pay_cost + wd_cost + creator_cost + tax_cost)) / denom if denom else 0.0
        be_ad = max(0.0, rev - (total - ad_cost))
        be_roas = rev / be_ad if be_ad else 0.0
        status = "达标" if margin >= target else "未达标"
        return dict(eff=eff, rev=rev, goods=goods, duty_cost=duty_cost, last_cost=last_cost,
                    wh_cost=wh_cost, ret_cost=ret_cost, cod_cost=cod_cost, loss=loss,
                    comm_cost=comm_cost, pay_cost=pay_cost, wd_cost=wd_cost, creator_cost=creator_cost,
                    tax_cost=tax_cost, ad_cost=ad_cost, other_cost=other_cost, total=total,
                    gross=gross, gross_margin=gross_margin,
                    profit=profit, margin=margin, be_price=be_price, be_ad=be_ad,
                    be_roas=be_roas, status=status)

    def _recalc(self) -> None:
        self._calc_job = None
        try:
            v = self._one()
        except Exception:
            v = {}
        for key, _label, fmt in OUTPUTS:
            val = v.get(key, 0 if fmt != "text" else "—")
            text = _fmt(val, fmt) if fmt != "text" else str(val)
            if fmt == "money":
                text = f"{self._cur_sym}{text}"
            self.out_vars[key].set(text)
        ok = v.get("status") == "达标"
        color = "#168A4A" if ok else "#C23A3A"
        for key in ("profit", "margin", "status"):
            try:
                self.out_labels[key].configure(fg=color)
            except Exception:
                pass
        self.margin_lbl.configure(text=_fmt(v.get("margin", 0.0), "pct"), fg=color)
        gross = v.get("gross", 0.0)
        self.gross_lbl.configure(text=f"{self._cur_sym}{_fmt(gross, 'money')}",
                                 fg=("#168A4A" if gross >= 0 else "#C23A3A"))
        self.gross_margin_lbl.configure(text="粗毛利率  " + _fmt(v.get("gross_margin", 0.0), "pct"))
        self.status_lbl.configure(text=str(v.get("status", "—")), fg=color)
        self.be_price_lbl.configure(text=f"{self._cur_sym}{_fmt(v.get('be_price', 0.0), 'money')}")
        self.be_roas_lbl.configure(text="保本 ROAS  " + _fmt(v.get("be_roas", 0.0), "roas"))

    def _reset_examples(self) -> None:
        # 按当前目标国回填基准情景示例，汇率跟着当前国家走。
        defaults = MARKET_DEFAULTS.get(self.country_var.get(), {})
        for key, _label, fmt, default, _note in INPUTS:
            if key == "fx":
                continue
            if key in self.vars:
                vals = defaults.get(key)
                # 取基准档（中间值）；缺配置时回落字段自带默认值。
                self.vars[key].set(_fmt(vals[1] if vals else default, fmt))
        # 汇率跟着当前目标国走，恢复示例不能把币种拉回马来西亚
        for c in COUNTRIES:
            if c[0] == self.country_var.get():
                self.vars["fx"].set(f"{c[3]:g}")
                break
        self._schedule_calc()

    def on_show(self) -> None:
        self._schedule_calc()
