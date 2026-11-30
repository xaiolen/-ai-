# -*- coding: utf-8 -*-
"""电商实时数据驾驶舱（v3）：5 页 / 双平台 / 玻璃深色大屏。

对应参考规格
- 1920x1080 虚拟画布，等比缩放贴合窗口；12 列栅格，卡片按列区间定位；
- 5 页：总览 / 商品 / 流量 / 转化 / 优化，顶栏胶囊切换；
- 平台：跨境（二级 TK / TEMU / ZONO）+ 国内抖音；
- 所有数字来自 PROFILE + 派生公式，改一处全局自洽；
- 整页烘成一张位图并缓存：切页=换图，144Hz 下不掉帧。
"""
from __future__ import annotations

import math
import threading
import time

from PIL import Image, ImageDraw, ImageFont

try:
    from . import activity
except Exception:  # pragma: no cover
    activity = None

# ---------------------------------------------------------------- 色板
C_BG0 = (13, 23, 32)
C_BG1 = (7, 14, 19)
C_BG2 = (4, 8, 11)
C_TX = (232, 244, 244)
C_TX2 = (226, 242, 242)
C_CY = (47, 230, 212)
C_CY2 = (34, 211, 238)
C_AM = (255, 178, 90)
C_AM2 = (255, 138, 61)
C_RD = (255, 107, 107)
C_GR = (62, 224, 138)
C_BL = (74, 157, 240)

_FONTS = {}


def _font(size, bold=False):
    key = ("cn", size, bold)
    f = _FONTS.get(key)
    if f is not None:
        return f
    names = ("msyhbd.ttc", "msyh.ttc") if bold else ("msyh.ttc", "msyhbd.ttc")
    f = None
    for n in names:
        try:
            f = ImageFont.truetype("C:/Windows/Fonts/" + n, size)
            break
        except Exception:
            continue
    if f is None:
        f = ImageFont.load_default()
    _FONTS[key] = f
    return f


def _numfont(size, bold=True):
    key = ("num", size, bold)
    f = _FONTS.get(key)
    if f is not None:
        return f
    f = None
    for n in (("bahnschrift.ttf", "seguisb.ttf") if bold else ("bahnschrift.ttf", "consola.ttf")):
        try:
            f = ImageFont.truetype("C:/Windows/Fonts/" + n, size)
            break
        except Exception:
            continue
    if f is None:
        f = _font(size, bold)
    _FONTS[key] = f
    return f


# ---------------------------------------------------------------- 数据
# 单位：成交额 buckets 为「万」；运费为单均；费率均为小数。
PROFILES = {
    "TK": {
        "name": "跨境", "sub": "TK", "cur": "$", "cur_cn": "美元",
        "commision": 0.06, "ads": 0.20, "freight": 3.2, "ret": 0.05,
        "cost": 0.55, "ctr": 0.12, "pay": 0.814,
        "orders": 12480, "exposure": 4862300, "units": 15940,
        "buckets": [38.2, 44.6, 32.4, 18.6, 9.8, 6.4, 8.2, 14.6, 22.4, 33.8, 40.2, 17.2],
        "channels": [("站内搜索", 0.33), ("推荐流", 0.295), ("直播间", 0.172),
                     ("短视频", 0.114), ("站内活动", 0.057), ("站外广告", 0.032)],
        "cats": [("美妆个护", 0.34), ("家居日用", 0.21), ("服饰鞋包", 0.18),
                 ("3C 数码", 0.13), ("母婴玩具", 0.09), ("其它", 0.05)],
        "top": [("无线降噪耳机", 82.4, 2.37), ("轻薄羽绒服", 84.7, 2.75),
                ("智能保温杯", 76.3, 5.67), ("空气炸锅", 89.8, 2.87),
                ("迷你破壁机", 61.2, 2.99), ("香薰加湿器", 58.6, 4.12),
                ("家用洗地机", 51.4, 3.58), ("男士运动跑鞋", 47.9, 2.61),
                ("床品四件套", 42.3, 3.12), ("便携咖啡机", 38.5, 2.10)],
        "keywords": [("wireless earbuds", 412000, 0.062), ("air fryer", 386000, 0.058),
                     ("thermal cup", 341000, 0.049), ("skin care set", 298000, 0.071),
                     ("phone case", 276000, 0.044), ("lip gloss", 254000, 0.067),
                     ("yoga mat", 231000, 0.038), ("pet toy", 208000, 0.052),
                     ("led strip", 186000, 0.061), ("hair clip", 164000, 0.073)],
        "refunds": [("尺码不符", 0.34), ("质量问题", 0.26), ("与描述不符", 0.19),
                    ("物流破损", 0.13), ("重复下单", 0.08)],
        "radar": [78, 66, 71, 84, 62],
        "actions": [
            ("P0", "未支付订单催付", "下单未付 812 单，支付率 81.4% 待回补；给 16h 内未付的订单发三步催付。", 1044000, 0.72, "P0"),
            ("P0", "退款补充冲减", "退款集中在尺码/质量两类，换码要卡到 SKU 图，主推高退货品下架。", 560000, 0.46, "P0"),
            ("P1", "低效流量与低毛利", "曝光高但 CTR 仅 6.2%，素材重复同质化；把前三屏主图换场景实拍。", 242000, 0.31, "P1"),
        ],
        "schedule": None,
    },
    "TEMU": {
        "name": "跨境", "sub": "TEMU", "cur": "$", "cur_cn": "美元",
        "commision": 0.08, "ads": 0.15, "freight": 2.6, "ret": 0.07,
        "cost": 0.62, "ctr": 0.09, "pay": 0.781,
        "orders": 21030, "exposure": 5940800, "units": 27420,
        "buckets": [26.4, 31.2, 22.8, 15.4, 8.6, 6.2, 7.4, 12.8, 19.6, 27.4, 33.6, 14.4],
        "channels": [("站内推荐", 0.38), ("搜索", 0.27), ("活动位", 0.16),
                     ("联盟分销", 0.11), ("站外投放", 0.08)],
        "cats": [("家居百货", 0.29), ("服饰配件", 0.24), ("3C 配件", 0.17),
                 ("美妆工具", 0.14), ("户外运动", 0.10), ("其它", 0.06)],
        "top": [("折叠收纳箱", 68.4, 3.01), ("厨房置物架", 61.2, 2.84),
                ("蓝牙耳机壳", 57.8, 4.32), ("硅胶厨具套装", 52.6, 2.66),
                ("宠物梳毛刷", 48.2, 3.47), ("车载手机支架", 44.6, 2.91),
                ("户外折叠椅", 41.3, 2.38), ("收纳挂袋", 37.9, 3.16),
                ("美甲工具包", 34.2, 2.75), ("便携补光灯", 31.6, 2.44)],
        "keywords": [("storage box", 356000, 0.055), ("kitchen rack", 322000, 0.048),
                     ("earbud case", 298000, 0.061), ("silicone utensils", 274000, 0.043),
                     ("pet brush", 246000, 0.052), ("car holder", 228000, 0.039),
                     ("fold chair", 206000, 0.036), ("hanging bag", 188000, 0.047),
                     ("nail kit", 166000, 0.058), ("fill light", 144000, 0.063)],
        "refunds": [("尺寸偏小", 0.31), ("做工瑕疵", 0.28), ("色差", 0.21),
                    ("物流慢", 0.12), ("多拍误拍", 0.08)],
        "radar": [72, 61, 66, 77, 58],
        "actions": [
            ("P0", "低价段毛利被击穿", "9.9 美元以下链接占比 41%，扣项后净利率 6.8%，需抬价或换包装降本。", 880000, 0.64, "P0"),
            ("P0", "退货集中在做工", "做工瑕疵占退款 28%，同一供应商批次要复检并按 SKU 收口。", 470000, 0.42, "P0"),
            ("P1", "活动位曝光空转", "活动位曝光占比 16% 但转化 2.1%，主图与活动主题不匹配。", 196000, 0.28, "P1"),
        ],
    },
    "ZONO": {
        "name": "跨境", "sub": "ZONO", "cur": "$", "cur_cn": "美元",
        "commision": 0.05, "ads": 0.18, "freight": 3.8, "ret": 0.06,
        "cost": 0.57, "ctr": 0.11, "pay": 0.802,
        "orders": 8720, "exposure": 2310400, "units": 11650,
        "buckets": [12.6, 14.8, 11.2, 8.4, 5.2, 4.1, 5.6, 9.4, 14.2, 18.6, 21.4, 9.8],
        "channels": [("站内搜索", 0.31), ("推荐流", 0.28), ("品牌馆", 0.19),
                     ("直播", 0.12), ("站外", 0.10)],
        "cats": [("服饰鞋包", 0.31), ("美妆个护", 0.24), ("家居软装", 0.18),
                 ("母婴", 0.12), ("运动户外", 0.09), ("其它", 0.06)],
        "top": [("轻奢链条包", 46.2, 2.68), ("真丝衬衫", 42.8, 3.02),
                ("香氛礼盒", 39.6, 2.85), ("羊绒围巾", 35.4, 2.44),
                ("乐福鞋", 32.1, 2.71), ("珍珠耳饰", 29.8, 3.28),
                ("真皮腰带", 26.4, 2.36), ("丝绒裙", 23.6, 2.55),
                ("旅行箱", 21.2, 2.19), ("妆前乳", 18.9, 2.92)],
        "keywords": [("chain bag", 286000, 0.058), ("silk shirt", 254000, 0.049),
                     ("perfume gift", 231000, 0.053), ("cashmere scarf", 206000, 0.041),
                     ("loafer", 188000, 0.046), ("pearl earring", 164000, 0.062),
                     ("leather belt", 148000, 0.038), ("velvet dress", 126000, 0.044),
                     ("suitcase", 108000, 0.032), ("primer", 92000, 0.057)],
        "refunds": [("尺码不符", 0.36), ("材质不符", 0.24), ("包装破损", 0.18),
                    ("色差", 0.13), ("拍错款", 0.09)],
        "radar": [64, 58, 61, 70, 55],
        "actions": [
            ("P0", "高客单但转化低", "客单 148 美元、转化 1.9%，详情页缺尺寸与材质说明。", 620000, 0.58, "P0"),
            ("P0", "尺码退货", "尺码不符占退款 36%，补齐尺码表与模特身高体重。", 380000, 0.39, "P0"),
            ("P1", "品牌馆曝光未承接", "品牌馆曝光 19% 转化 1.2%，落地页与主图不一致。", 152000, 0.24, "P1"),
        ],
    },
    "抖音": {
        "name": "国内抖音", "sub": "DY", "cur": "¥", "cur_cn": "人民币",
        "commision": 0.05, "ads": 0.12, "freight": 4.5, "ret": 0.08,
        "cost": 0.58, "ctr": 0.10, "pay": 0.822,
        "orders": 39042, "exposure": 12486300, "units": 51760,
        "buckets": [21.4, 12.8, 9.6, 28.7, 96.4, 168.3, 142.6, 156.2, 184.5, 236.8, 248.9, 52.4],
        "channels": [("站内搜索", 0.33), ("推荐流", 0.295), ("直播间", 0.172),
                     ("短视频", 0.114), ("商城活动", 0.057), ("千川投放", 0.032)],
        "cats": [("服饰内衣", 0.31), ("食品饮料", 0.22), ("美妆个护", 0.18),
                 ("家居日用", 0.13), ("母婴玩具", 0.10), ("其它", 0.06)],
        "top": [("无线降噪耳机", 92.4, 2.37), ("轻薄羽绒服", 84.7, 2.75),
                ("智能保温杯", 76.3, 5.67), ("空气炸锅", 69.8, 2.87),
                ("迷你破壁机", 61.2, 2.99), ("香薰加湿器", 58.6, 4.12),
                ("家用洗地机", 51.4, 3.58), ("男士运动跑鞋", 47.9, 2.61),
                ("床品四件套", 42.3, 3.12), ("便携咖啡机", 38.5, 2.10)],
        "keywords": [("降噪耳机", 512000, 0.062), ("羽绒服", 486000, 0.058),
                     ("保温杯", 441000, 0.049), ("护肤套装", 398000, 0.071),
                     ("手机壳", 376000, 0.044), ("唇釉", 354000, 0.067),
                     ("瑜伽垫", 331000, 0.038), ("宠物玩具", 308000, 0.052),
                     ("氛围灯", 286000, 0.061), ("发夹", 264000, 0.073)],
        "refunds": [("尺码不符", 0.34), ("质量问题", 0.26), ("与描述不符", 0.19),
                    ("物流破损", 0.13), ("重复下单", 0.08)],
        "radar": [82, 74, 78, 88, 71],
        "actions": [
            ("P0", "未支付订单催付", "下单 47,499、支付 39,042，支付率 82.2%；16h 未付发三段催付。", 1564000, 0.75, "P0"),
            ("P0", "退款补充冲减", "8% 退款率，尺码/质量占 60%；换码卡 SKU 图 + 高退货品下架。", 890000, 0.51, "P0"),
            ("P1", "低效流量与低毛利", "曝光 1,248 万但 CTR 10%，素材重复；前三屏主图换场景实拍。", 486000, 0.34, "P1"),
        ],
    },
}

PAGE_KEYS = ("总览", "商品", "流量", "转化", "优化")


def stats(p):
    """按参考规格的派生公式，保证全站数字自洽。"""
    gmv = sum(p["buckets"]) * 10000.0
    aov = gmv / max(1.0, p["orders"])
    visitors = p["exposure"] * p["ctr"]
    placed = p["orders"] / p["pay"]
    cvr = p["orders"] / max(1.0, visitors)
    refund = gmv * p["ret"]
    commission = gmv * p["commision"]
    ads = gmv * p["ads"]
    freight = p["freight"] * p["orders"]
    goods = gmv * p["cost"]
    net = gmv - refund - commission - ads - freight - goods
    expo_deal = p["units"] / max(1.0, p["exposure"]) * 1000.0
    unit_price = gmv / max(1.0, p["units"])
    net_rate = net / max(1.0, gmv)
    return {
        "gmv": gmv, "aov": aov, "visitors": visitors, "placed": placed,
        "cvr": cvr, "refund": refund, "commission": commission, "ads": ads,
        "freight": freight, "goods": goods, "net": net, "expo_deal": expo_deal,
        "unit_price": unit_price, "net_rate": net_rate,
        "units": p["units"], "orders": p["orders"], "exposure": p["exposure"],
        "orders_from": p["orders"], "refund_rate": p["ret"],
    }


def money(v, cur, nd=2):
    """千分位 + 币种；大数保留两位。"""
    try:
        f = float(v)
    except Exception:
        return "—"
    if abs(f) >= 1e8:
        return "%s%.2f亿" % (cur, f / 1e8)
    if abs(f) >= 1e4:
        return "%s%s" % (cur, format(round(f), ","))
    return "%s%s" % (cur, ("%.*f" % (nd, f)).rstrip("0").rstrip("."))


def num_cn(v, nd=2):
    """中文大数：万 / 亿。"""
    try:
        f = float(v)
    except Exception:
        return "—"
    if abs(f) >= 1e8:
        return "%.2f亿" % (f / 1e8)
    if abs(f) >= 1e4:
        return "%.2f万" % (f / 1e4)
    if abs(f) >= 1000:
        return format(round(f), ",")
    if abs(f) >= 10:
        return "%.1f" % f if f != int(f) else "%d" % f
    return ("%.2f" % f).rstrip("0").rstrip(".")


# ---------------------------------------------------------------- 画笔
BASE = (10, 18, 24)


def _mixc(c, base=BASE):
    """PIL 在 RGBA 画布上画半透明色是"替换"不是"混合"，所以先把颜色按底色预混成实色。"""
    if not isinstance(c, (tuple, list)):
        return c
    if len(c) == 4 and c[3] < 255:
        a = c[3] / 255.0
        return tuple(int(c[i] * a + base[i] * (1 - a)) for i in range(3)) + (255,)
    if len(c) == 3:
        return c + (255,)
    return c


_BG_CACHE = {}    # (w,h,scale) -> 已烘焙的整屏底色（渐变+光晕+网格）
_TILE_CACHE = {}  # (kind,w,h,...) -> 局部 RGBA 瓦片，供 alpha_composite 复用


def _cache_put(store, key, val, cap=40):
    if len(store) > cap:
        store.clear()
    store[key] = val
    return val


class Pen:
    """把 1920x1080 虚拟坐标映射到画布分辨率。"""

    def __init__(self, img, scale, ox, oy):
        self.img = img
        self.d = ImageDraw.Draw(img)
        self.s = scale
        self.ox = ox
        self.oy = oy
        self._grad_cache = {}

    # ---- 坐标
    def X(self, v):
        return self.ox + v * self.s

    def Y(self, v):
        return self.oy + v * self.s

    def box(self, x1, y1, x2, y2):
        return (self.X(x1), self.Y(y1), self.X(x2), self.Y(y2))

    def px(self, v):
        return max(1, int(round(v * self.s)))

    def fs(self, v):
        return max(7, int(round(v * self.s)))

    # ---- 基础图元
    def rrect(self, b, r, fill, outline=None, width=1):
        x1, y1, x2, y2 = self.box(*b)
        self.d.rounded_rectangle((x1, y1, x2, y2), radius=self.px(r),
                                 fill=_mixc(fill),
                                 outline=_mixc(outline) if outline else None,
                                 width=self.px(width) if outline else 0)

    def rect(self, b, fill, outline=None):
        x1, y1, x2, y2 = self.box(*b)
        self.d.rectangle((x1, y1, x2, y2), fill=_mixc(fill),
                         outline=_mixc(outline) if outline else None)

    def line(self, pts, fill, width=1):
        self.d.line([(self.X(a), self.Y(b)) for a, b in pts],
                    fill=_mixc(fill), width=self.px(width))

    def poly(self, pts, fill, outline=None):
        self.d.polygon([(self.X(a), self.Y(b)) for a, b in pts],
                       fill=_mixc(fill), outline=_mixc(outline) if outline else None)

    def rgba(self, layer):
        """把一张 RGBA 图层按画布坐标贴上去（layer 已在画布分辨率）。"""
        self.img.alpha_composite(layer, (int(self.ox), int(self.oy)))

    def text(self, x, y, txt, size=12, color=C_TX2, bold=False, anchor="la"):
        self.d.text((self.X(x), self.Y(y)), str(txt), font=_font(self.fs(size), bold),
                    fill=_mixc(color), anchor=anchor)

    def num(self, x, y, txt, size=24, color=C_TX, anchor="la", bold=True):
        t = str(txt)
        f = _font(self.fs(size), bold) if any(ord(c) > 0x2E80 for c in t) else _numfont(self.fs(size), bold)
        self.d.text((self.X(x), self.Y(y)), t, font=f, fill=_mixc(color), anchor=anchor)

    def textls(self, x, y, txt, size=10, color=C_TX2, bold=False, ls=1.5, anchor="la"):
        """letter-spacing 版文字（逐字画）。"""
        s = str(txt)
        f = _font(self.fs(size), bold)
        step = (size + ls) * self.s
        total = sum(self.d.textlength(ch, font=f) for ch in s) + step * max(0, len(s) - 1)
        x0 = self.X(x)
        if anchor == "ra":
            x0 -= total
        elif anchor in ("ma", "center"):
            x0 -= total / 2
        for ch in s:
            self.d.text((x0, self.Y(y)), ch, font=f, fill=_mixc(color), anchor="la")
            x0 += self.d.textlength(ch, font=f) + step
        return total

    def tw(self, txt, size=12, bold=False):
        return self.d.textlength(str(txt), font=_font(self.fs(size), bold)) / max(1e-6, self.s)

    # ---- 玻璃卡
    def card(self, b, r=18, top=True, glow=False):
        x1, y1, x2, y2 = b
        w = max(2, int((x2 - x1) * self.s))
        h = max(2, int((y2 - y1) * self.s))
        key = ("card", w, h, r, bool(top))
        tile = _TILE_CACHE.get(key)
        if tile is None:
            # 渐变只按行算一次，再横向拉伸，避免逐像素 Python 循环
            g = Image.new("RGBA", (1, h))
            gp = g.load()
            for yy in range(h):
                k = yy / max(1, h - 1)
                a = (19 - 12 * k) if k < 0.55 else (12 - 4 * (k - 0.55) / 0.45)
                gp[0, yy] = _mixc((255, 255, 255, int(max(6, a))))
            grad = g.resize((w, h), Image.BILINEAR)
            mask = Image.new("L", (w, h), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1),
                                                   radius=self.px(r), fill=255)
            tile = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            tile.paste(grad, (0, 0), mask)
            td = ImageDraw.Draw(tile)
            td.rounded_rectangle((0, 0, w - 1, h - 1), radius=self.px(r),
                                 outline=_mixc((255, 255, 255, 26)), width=1)
            if top:
                td.line((w * 0.12, 1, w * 0.88, 1), fill=_mixc((255, 255, 255, 70)), width=1)
            _cache_put(_TILE_CACHE, key, tile, 48)
        x, y = int(self.X(x1)), int(self.Y(y1))
        self.img.alpha_composite(tile, (x, y))

    def card_hd(self, b, title, en, x1, color=C_CY, tags=()):
        """卡片头：圆点 + 中文标题 + 英文小标 + 右侧胶囊标签。"""
        x1, y1, x2, y2 = b
        cy = y1 + 22
        self.d.ellipse(self.box(x1 + 13, cy - 3, x1 + 19, cy + 3), fill=color)
        self.d.ellipse(self.box(x1 + 14, cy - 2, x1 + 18, cy + 2), fill=(255, 255, 255, 235))
        self.text(x1 + 24, cy - 12, title, 14, C_TX, True)
        self.textls(x1 + 24, cy + 4, en, 9, (226, 242, 242, 150), False, 1.4)
        rx = x2 - 13
        for tag in reversed(tags):
            label, col = tag[0], tag[1]
            w = self.tw(label, 10.5) + 16
            box = (rx - w, y1 + 11, rx, y1 + 30)
            self.chip(box, label, col, 999, 10.5)
            rx -= w + 6

    def chip(self, b, label, col=(226, 242, 242), r=999, size=10.5, fill=None):
        x1, y1, x2, y2 = b
        base = col if len(col) >= 3 else (226, 242, 242)
        bg = fill or (base[0], base[1], base[2], 26)
        self.rrect(b, r, bg, (base[0], base[1], base[2], 92), 1)
        self.text((x1 + x2) / 2.0, (y1 + y2) / 2.0, label, size, col, False, "mm")

    def dot(self, x, y, r, col):
        self.d.ellipse(self.box(x - r - 2, y - r - 2, x + r + 2, y + r + 2),
                       fill=_mixc((col[0], col[1], col[2], 40)))
        self.d.ellipse(self.box(x - r, y - r, x + r, y + r), fill=_mixc(col))


# ---------------------------------------------------------------- 图表
def spark(pen, b, vals, color=C_CY, width=2, area=True):
    x1, y1, x2, y2 = b
    vs = [float(v) for v in (vals or [0])]
    lo, hi = min(vs), max(vs)
    rng = (hi - lo) or 1.0
    n = len(vs)
    pts = [(x1 + (x2 - x1) * (i / max(1, n - 1)), y2 - (y2 - y1) * ((v - lo) / rng))
           for i, v in enumerate(vs)]
    if area:
        poly = [(pen.X(pts[0][0]), pen.Y(y2))] + [(pen.X(a), pen.Y(c)) for a, c in pts] + \
               [(pen.X(pts[-1][0]), pen.Y(y2))]
        pen.d.polygon(poly, fill=_mixc(color + (26,)))
    pen.d.line([(pen.X(a), pen.Y(c)) for a, c in pts], fill=color, width=pen.px(width), joint="curve")


def vbars(pen, b, vals, colors, labels=None, axis=True, label_size=9.5):
    """竖向柱：颜色由调用方给（渐变色对象用 (top, bottom) 二元组）。"""
    x1, y1, x2, y2 = b
    n = len(vals)
    hi = max(vals) or 1
    slot = (x2 - x1) / max(1, n)
    bw = slot * 0.52
    for i, v in enumerate(vals):
        h = (y2 - y1) * (v / hi)
        cx = x1 + slot * (i + 0.5)
        col = colors[i] if isinstance(colors, (list, tuple)) and len(colors) == n else colors
        if isinstance(col, tuple) and len(col) == 2 and isinstance(col[0], tuple):
            grad_bar(pen, (cx - bw / 2, y2 - h, cx + bw / 2, y2), col[0], col[1], 4)
        else:
            pen.rrect((cx - bw / 2, y2 - h, cx + bw / 2, y2), 4, col)
        if labels:
            pen.text(cx, y2 + 6, labels[i], label_size, (226, 242, 242, 110), False, "ma")


def grad_bar(pen, b, top_col, bot_col, r=4):
    x1, y1, x2, y2 = b
    w = max(2, int((x2 - x1) * pen.s))
    h = max(2, int((y2 - y1) * pen.s))
    if h < 3:
        pen.rrect(b, r, bot_col)
        return
    key = ("grad", w, h, tuple(top_col[:3]), tuple(bot_col[:3]), r)
    tile = _TILE_CACHE.get(key)
    if tile is None:
        grad = Image.new("RGB", (1, h))
        px = grad.load()
        for yy in range(h):
            k = yy / max(1, h - 1)
            px[0, yy] = tuple(int(top_col[i] + (bot_col[i] - top_col[i]) * k) for i in range(3))
        grad = grad.resize((w, h), Image.BILINEAR)
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=pen.px(r), fill=255)
        tile = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        tile.paste(grad, (0, 0), mask)
        _cache_put(_TILE_CACHE, key, tile, 64)
    pen.img.alpha_composite(tile, (int(pen.X(x1)), int(pen.Y(y1))))


def ellip(pen, txt, size, maxw, bold=False):
    """按可用宽度截断加省略号，避免名称压到条上。"""
    t = str(txt)
    if pen.tw(t, size, bold) <= maxw:
        return t
    while t and pen.tw(t + "…", size, bold) > maxw:
        t = t[:-1]
    return (t + "…") if t else ""


def hbars(pen, b, rows, max_v, palette, track=(255, 255, 255, 13)):
    """横向条形：rows = [(名称, 值, 右侧富文本)]。

    名称独占左侧一列、条只画在中间段、数值右对齐，三者互不重叠。
    """
    x1, y1, x2, y2 = b
    n = len(rows) or 1
    y2 = y2 - 8                      # 末行条形留出下边距，避免贴卡底被裁
    rh = (y2 - y1) / n
    sparse = rh >= 30
    bh = min(rh * 0.26, 11) if sparse else min(rh * 0.32, 8)
    ny = -9 if sparse else -10
    by = 3
    nsize = 10 if sparse else 9.5
    total = max(1.0, x2 - x1)
    name_w = min(total * 0.34, max([pen.tw(r[0], nsize) for r in rows] + [0]) + 6)
    right_w = min(total * 0.30, max([pen.tw(r[2], 9) for r in rows if r[2]] + [0]) + 6)
    bx1, bx2 = x1 + name_w + 8, x2 - right_w - 8
    if bx2 - bx1 < total * 0.2:          # 空间实在不够就把名称列压回去
        bx1, bx2 = x1 + total * 0.26, x2 - right_w - 6
    span = max(4.0, bx2 - bx1)
    for i, (name, v, right) in enumerate(rows):
        cy = y1 + rh * (i + 0.5)
        pen.rrect((bx1, cy + by, bx2, cy + by + bh), 3, track)
        wpx = span * max(0.02, min(1.0, (v or 0) / max(max_v, 1e-6)))
        c1, c2 = palette[i % len(palette)]
        grad_bar(pen, (bx1, cy + by, bx1 + wpx, cy + by + bh), c1, c2, 3)
    for i, (name, v, right) in enumerate(rows):
        cy = y1 + rh * (i + 0.5)
        pen.text(x1, cy + ny, ellip(pen, name, nsize, name_w - 4), nsize,
                 (226, 242, 242, 195), False, "lm")
        if right:
            pen.text(x2, cy + ny, ellip(pen, right, 9, right_w), 9,
                     (226, 242, 242, 160), False, "rm")


def funnel(pen, b, stages, colors, gutter=42):
    """漏斗：stages = [(名称, 值, 转化率文本)]。

    右侧留 gutter 宽的空档给转化率，漏斗本体不压文字。
    """
    x1, y1, x2, y2 = b
    bx2 = x2 - gutter
    n = len(stages)
    hi = stages[0][1] or 1
    gap = 3
    for i, (name, v, note) in enumerate(stages):
        k = max(0.34, v / hi)
        cy1 = y1 + (y2 - y1) * i / n + gap
        cy2 = y1 + (y2 - y1) * (i + 1) / n - gap
        cx1, cx2 = x1 + (bx2 - x1) * (1 - k) / 2, bx2 - (bx2 - x1) * (1 - k) / 2
        pen.poly([(cx1, cy1), (cx2, cy1), (cx2, cy2), (cx1, cy2)], colors[min(i, len(colors) - 1)])
        mid = (cy1 + cy2) / 2
        # 名称上移、数值下移，中间留足行距；窄带自动缩字号
        hh = cy2 - cy1
        nsize = 8.5 if hh < 48 else 9.5
        vsize = 10.5 if hh < 48 else 12.5
        pen.text((cx1 + cx2) / 2, mid - 9, name, nsize, (255, 255, 255, 225), False, "mm")
        pen.num((cx1 + cx2) / 2, mid + 9, num_cn(v, 1), vsize, (255, 255, 255, 248), "mm")
        pen.text(x2, mid, note or ("100%" if i == 0 else ""), 9,
                 (226, 242, 242, 160), False, "rm")


def waterfall(pen, b, items, start_label, end_label):
    """瀑布：items = [(名称, 值, 是否减)]，首项为基数，末项为结果。"""
    x1, y1, x2, y2 = b
    n = len(items)
    slot = (x2 - x1) / max(1, n)
    bw = slot * 0.56
    total = abs(items[0][1]) or 1
    maxv = total
    run = 0.0
    for i, (name, v, minus) in enumerate(items):
        if i == 0:
            run = v
        elif i == n - 1:
            pass
        else:
            run = run - v if minus else run + v
        maxv = max(maxv, abs(run))
    # 第二遍画
    run = 0.0
    for i, (name, v, minus) in enumerate(items):
        if i == 0:
            run = v
            top, base = v, 0.0
            col = ((95, 240, 226), (34, 150, 238))
        elif i == n - 1:
            top, base = run, 0.0
            col = ((95, 240, 226), (34, 150, 238))
        else:
            base = run
            run = run - v if minus else run + v
            top = max(base, run)
            base = min(base, run)
            col = ((255, 138, 61), (255, 90, 90)) if minus else ((95, 240, 226), (34, 150, 238))
        cx = x1 + slot * (i + 0.5)
        yy1 = y2 - (y2 - y1) * (top / maxv)
        yy2 = y2 - (y2 - y1) * (base / maxv)
        if yy2 - yy1 < 2:
            yy1 = yy2 - 2
        grad_bar(pen, (cx - bw / 2, yy1, cx + bw / 2, yy2), col[0], col[1], 4)
        label = ("%+.1f" % (-v if minus else v)) if 0 < i < n - 1 else ("%.1f" % v)
        pen.text(cx, yy1 - 16, label, 9.5, (200, 250, 240, 210), False, "ma")
        pen.text(cx, y2 + 6, name, 9.5, (226, 242, 242, 110), False, "ma")


def radar(pen, cx, cy, r, series, labels, bounds=None):
    """雷达：series = [(名称, [值...], 颜色)]，labels = 维度名。bounds 用来夹住维度文字不出卡。"""
    n = len(labels)
    for ring in (0.33, 0.66, 1.0):
        pts = []
        for i in range(n):
            ang = -math.pi / 2 + 2 * math.pi * i / n
            pts.append((cx + r * ring * math.cos(ang), cy + r * ring * math.sin(ang)))
        pen.d.line([(pen.X(a), pen.Y(b)) for a, b in pts] + [(pen.X(pts[0][0]), pen.Y(pts[0][1]))],
                   fill=(255, 255, 255, 18), width=1)
    for i in range(n):
        ang = -math.pi / 2 + 2 * math.pi * i / n
        pen.line([(cx, cy), (cx + r * math.cos(ang), cy + r * math.sin(ang)), ], (255, 255, 255, 20), 1)
        cos_a = math.cos(ang)
        lx = cx + (r + 14) * cos_a
        ly = cy + (r + 14) * math.sin(ang)
        anchor = "mm"
        if cos_a > 0.25:
            anchor = "lm"
        elif cos_a < -0.25:
            anchor = "rm"
        if bounds:
            tw = pen.tw(labels[i], 9.5)
            lo, hi_ = bounds[0] + 4, bounds[2] - 4
            if anchor == "lm":
                lx = min(lx, hi_ - tw)
            elif anchor == "rm":
                lx = max(lx, lo + tw)
            else:
                lx = min(max(lx, lo + tw / 2), hi_ - tw / 2)
            ly = min(max(ly, bounds[1] + 10), bounds[3] - 8)
        pen.text(lx, ly, labels[i], 9.5, (226, 242, 242, 140), False, anchor)
    for name, vals, col in reversed(series):
        pts = []
        for i, v in enumerate(vals):
            ang = -math.pi / 2 + 2 * math.pi * i / n
            rr = r * max(0.06, min(1.0, v / 100.0))
            pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
        pen.d.polygon([(pen.X(a), pen.Y(b)) for a, b in pts], fill=_mixc(col + (30,)))
        pen.d.line([(pen.X(a), pen.Y(b)) for a, b in pts] + [(pen.X(pts[0][0]), pen.Y(pts[0][1]))],
                   fill=col, width=pen.px(1.6), joint="curve")


def donut(pen, cx, cy, r_in, r_out, parts, colors, label_center=None, pct=True):
    st = -90
    for i, (_, v) in enumerate(parts):
        ang = 360 * v
        c = colors[i % len(colors)]
        pen.d.pieslice(pen.box(cx - r_out, cy - r_out, cx + r_out, cy + r_out),
                       st, st + ang, fill=c, outline=_mixc((6, 12, 16, 255)), width=pen.px(2))
        if pct and v >= 0.055:
            mid = math.radians(st + ang / 2)
            rr = r_out * 0.76
            pen.text(cx + rr * math.cos(mid), cy + rr * math.sin(mid) - 5,
                     "%.0f%%" % (v * 100), 8.5, (255, 255, 255, 235), True, "ma")
        st += ang
    pen.d.ellipse(pen.box(cx - r_in, cy - r_in, cx + r_in, cy + r_in), fill=_mixc((10, 18, 23, 255)),
                  outline=_mixc((255, 255, 255, 14)), width=1)
    if label_center:
        pen.text(cx, cy - 8, label_center[0], 11, (226, 242, 242, 140), False, "ma")
        pen.num(cx, cy + 3, label_center[1], 15, C_CY, "ma")


def legend_h(pen, cx, y, items, colors, gap=14):
    """底部横向图例，居中排布，自动测宽避免压字。"""
    total = sum(pen.tw(t, 9) + 14 for t in items) + gap * max(0, len(items) - 1)
    x = cx - total / 2
    for i, t in enumerate(items):
        pen.dot(x + 3, y - 4, 3, colors[i % len(colors)])
        pen.text(x + 9, y - 9, t, 9, (226, 242, 242, 150))
        x += pen.tw(t, 9) + 14 + gap


def heatmap(pen, b, rows, cols, cells, cb_lo=(47, 230, 212), cb_hi=(255, 107, 107)):
    x1, y1, x2, y2 = b
    lw = 46
    ch = 20
    plot_x1 = x1 + lw
    cw = (x2 - plot_x1) / max(1, len(cols))
    rh = (y2 - y1 - ch) / max(1, len(rows))
    mx = max([abs(v) for row in cells for v in row] or [1])
    bgc = (14, 24, 30)
    for j, cname in enumerate(cols):
        pen.text(plot_x1 + cw * (j + 0.5), y1 - 16, cname, 9, (226, 242, 242, 120), False, "ma")
    for i, rname in enumerate(rows):
        pen.text(x1, y1 + rh * (i + 0.5) - 6, rname, 9.5, (226, 242, 242, 120), False, "lm")
        for j in range(len(cols)):
            v = cells[i][j] if i < len(cells) and j < len(cells[i]) else 0
            k = min(1.0, abs(v) / mx)
            col = tuple(int(cb_lo[t] + (cb_hi[t] - cb_lo[t]) * k) for t in range(3))
            col = tuple(int(bgc[t] + (col[t] - bgc[t]) * 0.46) for t in range(3))
            pen.rrect((plot_x1 + cw * j + 1, y1 + rh * i + 1,
                       plot_x1 + cw * (j + 1) - 1, y1 + rh * (i + 1) - 1), 3, col)
    # 底部色带
    gy = y2 - 14
    steps = 40
    gw = (x2 - plot_x1) * 0.5
    for s in range(steps):
        k = s / (steps - 1)
        col = tuple(int(cb_lo[t] + (cb_hi[t] - cb_lo[t]) * k) for t in range(3))
        pen.rect((plot_x1 + gw * s / steps, gy, plot_x1 + gw * (s + 1) / steps + 1, gy + 5), col)
    pen.text(plot_x1 - 6, gy - 3, "低", 8.5, (226, 242, 242, 110), False, "ra")
    pen.text(plot_x1 + gw + 6, gy - 3, "高", 8.5, (226, 242, 242, 110))


def scatter(pen, b, pts, colors):
    x1, y1, x2, y2 = b
    placed = []
    for i, (name, x, y, size) in enumerate(pts):
        cx = x1 + (x2 - x1) * max(0, min(1, x))
        cy = y2 - (y2 - y1) * max(0, min(1, y))
        r = max(5, min(24, 5 + math.sqrt(max(0, size)) * 2.6))
        c = colors[i % len(colors)]
        pen.d.ellipse(pen.box(cx - r, cy - r, cx + r, cy + r), fill=_mixc((c[0], c[1], c[2], 140)),
                      outline=_mixc((c[0], c[1], c[2], 235)), width=1)
        tw = pen.tw(name, 8.5)
        # 依次尝试 上 / 下 / 右 / 左；四处都撞就只留气泡，绝不压字
        cand = [(cx - tw / 2, cy - r - 15), (cx - tw / 2, cy + r + 3),
                (cx + r + 4, cy - 5), (cx - r - 4 - tw, cy - 5)]
        box = None
        for bx, by in cand:
            t = (max(x1, bx), by, min(x2, max(x1, bx) + tw), by + 11)
            if t[2] - t[0] < tw * 0.7:
                continue
            if any(not (t[2] + 1 < p[0] or t[0] - 1 > p[2] or t[3] + 1 < p[1] or t[1] - 1 > p[3])
                   for p in placed):
                continue
            box = t
            break
        if not box:
            continue
        placed.append(box)
        pen.text((box[0] + box[2]) / 2, box[1], name, 8.5, (226, 242, 242, 150), False, "ma")


# ---------------------------------------------------------------- 背景
def _background(img, w, h, scale, ox, oy):
    key = (w, h, round(scale, 4), int(ox), int(oy))
    base = _BG_CACHE.get(key)
    if base is None:
        base = Image.new("RGBA", (w, h), (4, 8, 11, 255))
        _paint_background(base, w, h, scale, ox, oy)
        _cache_put(_BG_CACHE, key, base, 6)
    img.paste(base)


def _paint_background(img, w, h, scale, ox, oy):
    d = ImageDraw.Draw(img)
    # 竖向主渐变
    grad = Image.new("RGB", (1, h))
    px = grad.load()
    for y in range(h):
        k = y / max(1, h - 1)
        if k < 0.46:
            t = k / 0.46
            col = tuple(int(C_BG0[i] + (C_BG1[i] - C_BG0[i]) * t) for i in range(3))
        else:
            t = (k - 0.46) / 0.54
            col = tuple(int(C_BG1[i] + (C_BG2[i] - C_BG1[i]) * t) for i in range(3))
        px[0, y] = col
    img.paste(grad.resize((w, h), Image.BILINEAR))

    def glow(cx, cy, rx, ry, col, alpha):
        layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d2 = ImageDraw.Draw(layer)
        d2.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=col + (alpha,))
        layer = layer.filter(ImageFilter.GaussianBlur(max(2, int(min(rx, ry) * 0.35))))
        img.alpha_composite(layer)

    glow(ox + 1920 * 0.78 * scale, oy - 6 * scale, 620 * scale, 380 * scale, (255, 150, 60), 40)
    glow(ox + 1920 * 0.44 * scale, oy + 560 * scale, 470 * scale, 330 * scale, (47, 230, 212), 22)
    glow(ox + 60 * scale, oy + 1040 * scale, 400 * scale, 280 * scale, (34, 211, 238), 18)

    # 网格线
    step = max(12, int(64 * scale))
    grid = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d3 = ImageDraw.Draw(grid)
    for x in range(0, w, step):
        d3.line((x, 0, x, h), fill=(255, 255, 255, 7))
    for y in range(0, h, step):
        d3.line((0, y, w, y), fill=(255, 255, 255, 7))
    img.alpha_composite(grid)


from PIL import ImageFilter  # noqa: E402  (放在这里避免顶部未使用告警)


# ---------------------------------------------------------------- 布局
GAP = 12
PAD = 14
TOP_H = 62


def grid_cols(x0, w, n=12):
    cw = (w - GAP * (n - 1)) / n
    return [(x0 + i * (cw + GAP), x0 + i * (cw + GAP) + cw) for i in range(n)]


def col_span(cols, a, b):
    """列 a..b（1 基，b 为 CSS 的结束线）→ (x1, x2)。"""
    i = max(0, min(len(cols) - 1, a - 1))
    j = max(i, min(len(cols) - 1, b - 2))
    return cols[i][0], cols[j][1]


def row_heights(y0, h, specs):
    """specs: [固定高 or None(1fr)]，返回 [(y1,y2)...]。"""
    fixed = sum(v for v in specs if v)
    frs = len([v for v in specs if v is None])
    gaps = GAP * (len(specs) - 1)
    fr = (h - fixed - gaps) / max(1, frs)
    out = []
    y = y0
    for v in specs:
        hh = fr if v is None else v
        out.append((y, y + hh))
        y += hh + GAP
    return out


# ---------------------------------------------------------------- 卡片构件
def kpi_card(pen, b, label_cn, label_en, value, unit, cur, delta, up, spark_vals, accent=C_CY):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.text(x1 + 13, y1 + 11, label_cn, 12.5, (226, 242, 242, 205))
    pen.textls(x1 + 13, y1 + 30, label_en, 9, (226, 242, 242, 95), False, 1.3, "la")
    vx = x1 + 13
    curw = pen.tw(cur, 18) + 2 if cur else 0
    unitw = (pen.tw(unit, 9.5) + 4) if unit else 0
    avail = (x2 - x1) - 26 - curw - unitw
    size = 27
    while size > 19 and pen.tw(value, size) > avail:
        size -= 2
    if cur:
        pen.num(vx, y1 + 56, cur, 18, (accent[0], accent[1], accent[2], 210), "la")
        vx += curw
    pen.num(vx, y1 + 48, value, size, accent, "la")
    if unit:
        pen.text(vx + pen.tw(value, size) + 3, y1 + 64, unit, 9.5, (226, 242, 242, 125))
    # 底部：环比芯片 + 迷你趋势
    cy = y2 - 18
    chip_col = (124, 243, 200) if up else (255, 157, 157)
    chip_txt = ("▲ %s" % delta) if up else ("▼ %s" % delta)
    cw = pen.tw(chip_txt, 9.5) + 14
    pen.chip((x1 + 13, cy - 9, x1 + 13 + cw, cy + 9), chip_txt, chip_col, 999, 9.5)
    sx1 = x2 - 104
    spark(pen, (sx1, cy - 11, x2 - 13, cy + 9), spark_vals, accent, 1.6)


def tag_chip(pen, x, y, text, col):
    pen.chip((x, y, x + pen.tw(text, 10) + 16, y + pad_h()), text, col, 999, 10)


def pad_h():
    return 20


def table_rows(pen, b, heads, rows, colw, size=10):
    """极简表格：heads 中文列名，rows 字符串列表。"""
    x1, y1, x2, y2 = b
    rh = 22
    for j, hd in enumerate(heads):
        pen.text(x1 + sum(colw[:j]), y1, hd, size, (226, 242, 242, 110))
    for i, row in enumerate(rows):
        yy = y1 + 24 + i * rh
        if yy + rh > y2:
            break
        for j, cell in enumerate(row):
            pen.text(x1 + sum(colw[:j]), yy, cell, size, (226, 242, 242, 175))


# ---------------------------------------------------------------- 顶栏
def draw_topbar(pen, w, state):
    x1, y1, x2, y2 = PAD, PAD, w - PAD, PAD + TOP_H
    # logo
    box = (x1, y1 + 14, x1 + 34, y1 + 48)
    grad_bar(pen, box, (95, 240, 226), (34, 120, 238), 8)
    pen.text(x1 + 17, y1 + 31, "莹", 14, (255, 255, 255), True, "mm")
    pen.text(x1 + 44, y1 + 15, "电商实时数据驾驶舱", 19, C_TX, True)
    pen.textls(x1 + 45, y1 + 39, "E-COMMERCE COCKPIT", 9,
               (226, 242, 242, 105), False, 1.8)

    # 平台组
    px = x1 + 300
    grp_w = 186
    pen.rrect((px, y1 + 14, px + grp_w, y1 + 48), 17, (255, 178, 90, 22), (255, 178, 90, 66), 1)
    pen.text(px + 12, y1 + 31, "平台", 9.5, (255, 210, 165, 170), False, "lm")
    hits = []
    for i, (key, label) in enumerate((("跨境", "跨境"), ("抖音", "国内抖音"))):
        bw = 50 if i == 0 else 64
        bx = px + 44 + (0 if i == 0 else 54)
        on = state.get("plat") == key
        if on:
            grad_bar(pen, (bx, y1 + 19, bx + bw, y1 + 43), (255, 224, 189), (255, 178, 90), 12)
            pen.text(bx + bw / 2, y1 + 31, label, 10, (4, 25, 28), True, "mm")
        else:
            pen.text(bx + bw / 2, y1 + 31, label, 10, (255, 210, 165, 180), False, "mm")
        hits.append((bx, y1 + 19, bx + bw, y1 + 43, ("plat", key)))

    # 跨境二级品牌
    sx = px + grp_w + 10
    if state.get("plat") == "跨境":
        for i, key in enumerate(("TK", "TEMU", "ZONO")):
            bx = sx + i * 54
            on = state.get("sub") == key
            pen.chip((bx, y1 + 20, bx + 48, y1 + 42), key, (255, 210, 165) if on else (226, 242, 242, 150),
                     999, 9.5, fill=(255, 178, 90, 34) if on else None)
            hits.append((bx, y1 + 20, bx + 48, y1 + 42, ("sub", key)))

    # 页面胶囊
    nx = sx + (176 if state.get("plat") == "跨境" else 8)
    for i, key in enumerate(PAGE_KEYS):
        wlabel = 46
        bx = nx + i * (wlabel + 6)
        on = state.get("page") == key
        if on:
            pen.rrect((bx, y1 + 17, bx + wlabel, y1 + 45), 14,
                      (47, 230, 212, 30), (47, 230, 212, 115), 1)
            pen.text(bx + wlabel / 2, y1 + 31, key, 11, (168, 246, 236), True, "mm")
        else:
            pen.text(bx + wlabel / 2, y1 + 31, key, 11, (226, 242, 242, 150), False, "mm")
        hits.append((bx, y1 + 17, bx + wlabel, y1 + 45, ("page", key)))

    # 右侧：设置按钮 + 绿灯 + 时钟
    rx = x2
    clock_w = 118
    rx -= clock_w
    if not state.get("live"):
        pen.num(rx, y1 + 12, state.get("clock", "00:00:00"), 21, C_CY, "la")
        pen.text(rx + 1, y1 + 40, state.get("date", ""), 9.5, (226, 242, 242, 110))
    hits.append((rx, y1 + 12, rx + clock_w, y1 + 52, ("clock", "")))

    rx -= 8
    tag_w = 76
    pen.chip((rx - tag_w, y1 + 22, rx, y1 + 42), "示例数据", (226, 242, 242, 150), 999, 9.5)
    rx -= tag_w + 10

    sync_w = 132
    pen.rrect((rx - sync_w, y1 + 21, rx, y1 + 43), 11, (255, 255, 255, 8))
    dot_ok = state.get("sync_ok", True)
    pen.dot(rx - sync_w + 12, y1 + 32, 3.5, C_GR if dot_ok else C_AM)
    pen.text(rx - sync_w + 22, y1 + 32, "同步正常 · 延迟 1.1s" if dot_ok else "同步中断 · 重试中",
             9.5, (226, 242, 242, 165), False, "lm")
    rx -= sync_w + 8

    # 设置（绿灯左侧）——齿轮用矢量画，避免字体缺字变成方框
    set_w = 58
    pen.rrect((rx - set_w, y1 + 20, rx, y1 + 43), 11, (255, 255, 255, 9), (255, 255, 255, 26), 1)
    gx, gy = rx - set_w + 14, y1 + 31.5
    pen.d.ellipse(pen.box(gx - 4, gy - 4, gx + 4, gy + 4), outline=(226, 242, 242, 175), width=1)
    pen.d.ellipse(pen.box(gx - 1.2, gy - 1.2, gx + 1.2, gy + 1.2), fill=(226, 242, 242, 190))
    for k in range(6):
        ang = math.pi / 6 + k * math.pi / 3
        pen.d.line([(pen.X(gx + 4 * math.cos(ang)), pen.Y(gy + 4 * math.sin(ang))),
                    (pen.X(gx + 6 * math.cos(ang)), pen.Y(gy + 6 * math.sin(ang)))],
                   fill=(226, 242, 242, 175), width=1)
    pen.text(rx - set_w + 26, y1 + 32, "设置", 10, (226, 242, 242, 190), False, "lm")
    hits.append((rx - set_w, y1 + 20, rx, y1 + 43, ("settings", "")))
    return hits


# ---------------------------------------------------------------- 页：总览
def page_overview(pen, x0, y0, w, h, p, st, state):
    cols = grid_cols(x0, w)
    rows = row_heights(y0, h, [112, None, 282, 258])
    hits = []

    # ---- 第 1 行：6 张 KPI
    kpis = (
        ("GMV 成交总额", "TODAY GMV", money(st["gmv"], p["cur"]), "", p["cur"], "19.6%", True, C_CY),
        ("实时订单", "ORDERS RT", "{:,}".format(int(st["orders"])), "单", "", "15.2%", True, C_CY),
        ("商品曝光量", "EXPOSURE", num_cn(st["exposure"], 0), "PV", "", "7.4%", True, C_CY),
        ("商品转化量", "CONVERTED UNITS", "{:,}".format(int(st["units"])), "件", "", "9.6%", True, C_CY),
        ("支付转化率", "CVR 访客口径", "%.2f" % (st["cvr"] * 100), "%", "", "0.42pt", False, C_AM),
        ("客单价", "AOV", "%.2f" % st["aov"], "", p["cur"], "3.1%", True, C_AM),
    )
    spans = (4, 4, 5, 6, 8, 8, 10, 10, 13, 13, 16, 16)
    # 6 张等宽：12 列 → 每张 2 列
    for i in range(6):
        a, b = i * 2 + 1, i * 2 + 3
        cx1, cx2 = col_span(cols, a, b)
        label, en, val, unit, cur, delta, up, acc = kpis[i]
        sv = [0.4, 0.52, 0.46, 0.62, 0.58, 0.74, 0.7, 0.88][:8] if i < 4 else \
            [0.62, 0.58, 0.64, 0.6, 0.68, 0.72, 0.7, 0.76]
        kpi_card(pen, (cx1, rows[0][0], cx2, rows[0][1]), label, en, val, unit, cur, delta, up, sv, acc)

    # ---- 第 2 行：利润速算(1-4) + 成交节奏(4-10) + 漏斗(10-13)
    y1, y2 = rows[1]
    bx1, bx2 = col_span(cols, 1, 5)
    _card_profit(pen, (bx1, y1, bx2, y2), p, st, state, hits)

    cx1, cx2 = col_span(cols, 5, 11)
    _card_rhythm(pen, (cx1, y1, cx2, y2), p, st, state)

    dx1, dx2 = col_span(cols, 11, 13)
    _card_funnel(pen, (dx1, y1, dx2, y2), p, st)

    # ---- 第 3 行：瀑布(1-4) + Top10(4-9) + 渠道(9-13)
    y1, y2 = rows[2]
    ex1, ex2 = col_span(cols, 1, 5)
    _card_waterfall(pen, (ex1, y1, ex2, y2), p, st)

    fx1, fx2 = col_span(cols, 5, 10)
    _card_top10(pen, (fx1, y1, fx2, y2), p, st)

    gx1, gx2 = col_span(cols, 10, 13)
    _card_channels(pen, (gx1, y1, gx2, y2), p, st)

    # ---- 第 4 行：转化量×曝光成交率 + 雷达 + 行动卡
    y1, y2 = rows[3]
    hx1, hx2 = col_span(cols, 1, 6)
    _card_unitbars(pen, (hx1, y1, hx2, y2), p, st)

    ix1, ix2 = col_span(cols, 6, 9)
    _card_radar(pen, (ix1, y1, ix2, y2), p, "经营诊断健康度", "HEALTH RADAR / 100",
                [("本周指数", p["radar"], C_CY), ("目标线", [78, 78, 78, 78, 78], C_AM)])

    jx1, jx2 = col_span(cols, 9, 13)
    _card_actions(pen, (jx1, y1, jx2, y2), p, st)
    return hits


# ---- 各卡片
def _card_profit(pen, b, p, st, state, hits):
    x1, y1, x2, y2 = b
    pen.card(b)
    det0 = st["calc"]
    rate = det0["net_rate_calc"]
    tagcol = C_GR if rate >= 0.15 else (C_AM if rate >= 0.08 else C_RD)
    pen.card_hd(b, "利润速算表", "PROFIT LAG · COST × PRICE", x1, C_CY,
                [(("净利率 %.1f%%" % (rate * 100)), tagcol)])
    # 两个输入
    cost, price = state["cost"], state["price"]
    for i, (label, en, val) in enumerate((("成本", "COST", cost), ("售价", "PRICE", price))):
        ix1 = x1 + 13 + i * ((x2 - x1 - 26) / 2 + 6)
        ix2 = ix1 + (x2 - x1 - 26) / 2 - 6
        pen.text(ix1, y1 + 44, label, 10, (226, 242, 242, 110))
        pen.textls(ix1 + 26, y1 + 45, en, 9, (226, 242, 242, 80), False, 1.4)
        pen.rrect((ix1, y1 + 58, ix2, y1 + 90), 10, (255, 255, 255, 12), (255, 255, 255, 30), 1)
        pen.num(ix1 + 10, y1 + 62, p["cur"], 20, (C_CY[0], C_CY[1], C_CY[2], 190))
        pen.num(ix1 + 10 + pen.tw(p["cur"], 20) + 2, y1 + 60, "%.0f" % val, 21, C_TX)
        hits.append((ix1, y1 + 58, ix2, y1 + 90, ("edit", "cost" if i == 0 else "price")))

    # 结果区
    res_y = y1 + 100
    pen.rrect((x1 + 13, res_y, x2 - 13, res_y + 44), 12, (255, 255, 255, 8), (255, 255, 255, 20), 1)
    pen.text(x1 + 24, res_y + 8, "单笔预计净利", 10, (226, 242, 242, 120))
    pen.textls(x1 + 24, res_y + 22, "NET PROFIT", 9, (226, 242, 242, 80), False, 1.4)
    net = st["calc"]["net"]
    pen.num(x2 - 24, res_y + 12, money(net, p["cur"]), 23,
            C_CY if net > 0 else C_RD, "ra")

    # 明细两列
    det = st["calc"]
    items = (("毛利额", money(det["gross"], p["cur"], 2)),
             ("毛利率", "%.1f%%" % (det["gross_rate"] * 100)),
             ("扣项合计", money(det["fees"], p["cur"], 2)),
             ("净利率", "%.1f%%" % (det["net_rate_calc"] * 100)),
             ("保本售价", money(det["be"], p["cur"], 2)),
             ("建议售价 15%", money(det["sug"], p["cur"], 2)))
    gy = res_y + 54
    colw = (x2 - x1 - 26) / 2
    for i, (k, v) in enumerate(items):
        col = i % 2
        row = i // 2
        kx = x1 + 13 + col * colw
        ky = gy + row * 22
        pen.text(kx, ky, k, 9.5, (226, 242, 242, 120))
        pen.text(kx + colw * 0.80, ky, v, 10.5,
                 C_TX if row != 1 else C_AM, False, "ra")

    # 目标达成条：把下半张卡填满，也让净利率与目标 15% 一眼可比
    ty = gy + 3 * 22 + 4
    if ty + 24 < y2 - 58:
        pen.text(x1 + 13, ty, "净利率对比目标 15%", 9.5, (226, 242, 242, 120))
        pen.text(x2 - 13, ty, "%.1f%% / 15%%" % (rate * 100), 9.5,
                 C_GR if rate >= 0.15 else C_AM, False, "ra")
        bar = (x1 + 13, ty + 18, x2 - 13, ty + 26)
        pen.rrect(bar, 4, (255, 255, 255, 12))
        kk = max(0.02, min(1.0, rate / 0.30))
        c1, c2 = ((95, 240, 226), (34, 150, 238)) if rate >= 0.15 else ((255, 178, 90), (255, 90, 90))
        grad_bar(pen, (bar[0], bar[1], bar[0] + (bar[2] - bar[0]) * kk, bar[3]), c1, c2, 4)
        tx = bar[0] + (bar[2] - bar[0]) * (0.15 / 0.30)
        pen.line([(tx, bar[1] - 3), (tx, bar[3] + 3)], (255, 255, 255, 110), 1)
        pen.text(tx, bar[3] + 8, "目标", 8.5, (226, 242, 242, 105), False, "ma")

    warn = ""
    if det["net_rate_calc"] < 0.08:
        warn = "净利率 <8% · 红色预警"
    elif det["net_rate_calc"] < 0.15:
        warn = "净利率 <15% · 橙色预警"
    if warn:
        pen.chip((x1 + 13, y2 - 34, x1 + 13 + pen.tw(warn, 9.5) + 14, y2 - 14), warn,
                 C_RD if "红" in warn else C_AM, 999, 9.5)
    pen.text(x1 + 13, y2 - 54, "扣项口径：佣金 %.0f%% · 推广 %.0f%% · 运费 %s%.1f · 退货 %.0f%%"
             % (p["commision"] * 100, p["ads"] * 100, p["cur"], p["freight"], p["ret"] * 100),
             8.5, (226, 242, 242, 85))


def _card_rhythm(pen, b, p, st, state):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "全天成交节奏 · GMV × 订单", "INTRADAY RHYTHM · 12 BUCKETS", x1, C_CY,
                [("峰值 20–22", C_AM)])
    pl = (x1 + 46, y1 + 82, x2 - 46, y2 - 34)
    vals = [float(v) for v in p["buckets"]]
    mx = max(vals) or 1
    n = len(vals)
    peak = vals.index(mx)
    # 坐标轴
    for i in range(4):
        yy = pl[3] - (pl[3] - pl[1]) * i / 3
        pen.line([(pl[0], yy), (pl[2], yy)], (255, 255, 255, 14), 1)
        pen.text(pl[0] - 8, yy, num_cn(mx * i / 3, 0), 9, (226, 242, 242, 95), False, "rm")
    for i in range(4):
        yy = pl[3] - (pl[3] - pl[1]) * i / 3
        pen.text(pl[2] + 8, yy, num_cn(mx * i / 3 * 0.47, 0), 9, (226, 242, 242, 95), False, "lm")
    slot = (pl[2] - pl[0]) / n
    bw = slot * 0.52
    hour = time.localtime().tm_hour
    for i, v in enumerate(vals):
        hgt = (pl[3] - pl[1]) * (v / mx)
        cx = pl[0] + slot * (i + 0.5)
        passed = i * 2 <= hour
        if passed:
            grad_bar(pen, (cx - bw / 2, pl[3] - hgt, cx + bw / 2, pl[3]), (95, 240, 226), (34, 150, 238), 4)
        else:
            pen.rrect((cx - bw / 2, pl[3] - hgt, cx + bw / 2, pl[3]), 4, (255, 255, 255, 26))
        if v >= mx * 0.62:
            pen.text(cx, pl[3] - hgt - 14, num_cn(v, 1), 9.5, (184, 244, 236, 205), False, "ma")
        if i == peak:
            pen.chip((cx - 18, pl[3] - hgt + 24, cx + 18, pl[3] - hgt + 40), "PEAK", C_AM, 999, 8.5)
        pen.text(cx, pl[3] + 7, "%02d–%02d" % (i * 2, i * 2 + 2), 8.5, (226, 242, 242, 100), False, "ma")
    # 订单折线
    ords = [v * 0.47 for v in vals]
    pts = [(pl[0] + slot * (i + 0.5), pl[3] - (pl[3] - pl[1]) * (o / mx)) for i, o in enumerate(ords)]
    pen.d.line([(pen.X(a), pen.Y(c)) for a, c in pts], fill=C_AM, width=pen.px(2), joint="curve")
    for a, c in pts:
        pen.dot(a, c, 1.8, C_AM)
    pen.text(pl[0], y1 + 42, "GMV（万）", 9, (184, 244, 236, 150))
    pen.text(pl[2], y1 + 42, "订单", 9, (255, 178, 90, 180), False, "ra")


def _card_funnel(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "商品转化漏斗", "CONVERSION FUNNEL", x1, C_CY,
                [("曝光→点击 %.1f%%" % (p["ctr"] * 100), C_CY)])
    vis = st["visitors"] / 1000.0
    placed = st["placed"] / 1000.0
    stages = [("访客进入", vis, ""),
              ("收藏加购", vis * 0.208, "21.0%"),
              ("提交订单", placed, "19.1%"),
              ("支付成功", st["orders"] / 1000.0, "%.1f%%" % (p["pay"] * 100))]
    funnel(pen, (x1 + 16, y1 + 62, x2 - 16, y2 - 16), stages,
           [(32, 190, 172), (30, 150, 178), (28, 118, 158), (236, 140, 72)])


def _card_waterfall(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "今日利润结构", "PROFIT WATERFALL", x1, C_AM,
                [("净利率 %.1f%%" % (st["net_rate"] * 100), C_AM)])
    items = [("成交额", st["gmv"] / 10000.0, False),
             ("退货退款", st["refund"] / 10000.0, True),
             ("平台佣金", st["commission"] / 10000.0, True),
             ("推广费", st["ads"] / 10000.0, True),
             ("履约运费", st["freight"] / 10000.0, True),
             ("商品成本", st["goods"] / 10000.0, True),
             ("净利", st["net"] / 10000.0, False)]
    waterfall(pen, (x1 + 30, y1 + 64, x2 - 20, y2 - 44), items, "", "")


def _card_top10(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "前 10 商品 · 成交额排行", "TOP 10 BY GMV", x1, C_CY,
                [("Top10 占大盘 %.1f%%" % (45.5 + (0.6 if p["sub"] == "DY" else 0)), C_CY)])
    rows = []
    pal = [((95, 240, 226), (34, 150, 238)), ((255, 200, 130), (255, 150, 80))]
    for i, (name, gmv, rate) in enumerate(p["top"]):
        rows.append(("%02d. %s" % (i + 1, name), gmv,
                     "%s%.1f万 · %.2f‰" % (p["cur"], gmv, rate)))
    hbars(pen, (x1 + 16, y1 + 56, x2 - 16, y2 - 14), rows, max(r[1] for r in rows) * 1.45, pal)
    # 右侧富文本（横向条形已带 right）


def _card_channels(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "商品曝光量 · 渠道", "EXPOSURE BY CHANNEL", x1, C_AM,
                [(num_cn(p["exposure"], 0) + " PV", C_AM)])
    rows = [("%s" % name, share, "%s · %.0f%%" % (num_cn(p["exposure"] * share, 0), share * 100))
            for name, share in p["channels"]]
    hbars(pen, (x1 + 16, y1 + 58, x2 - 16, y2 - 14), rows, 0.40,
          [((255, 200, 130), (255, 138, 61))])


def _card_unitbars(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "商品转化量 × 曝光成交率", "UNITS × DEAL RATE BY CATEGORY", x1, C_CY,
                [("大盘 %.1f‰" % (4.5 + st["net_rate"]), C_CY)])
    pl = (x1 + 40, y1 + 66, x2 - 40, y2 - 42)
    cats = p["cats"][:5]
    vals = [c[1] * 100 for c in cats]
    colors = [((95, 240, 226), (34, 150, 238)) for _ in cats]
    # 左轴柱
    for i in range(4):
        yy = pl[3] - (pl[3] - pl[1]) * i / 3
        pen.line([(pl[0], yy), (pl[2], yy)], (255, 255, 255, 14), 1)
        pen.text(pl[0] - 8, yy, "%.0f%%" % (max(vals) * i / 3), 9, (226, 242, 242, 90), False, "rm")
    vbars(pen, pl, vals, colors, [c[0][:4] for c in cats], False, 9)
    # 折线（曝光成交率）
    pts = []
    slot = (pl[2] - pl[0]) / len(cats)
    for i, (_, share) in enumerate(cats):
        r = 0.62 + share * 0.5
        pts.append((pl[0] + slot * (i + 0.5), pl[3] - (pl[3] - pl[1]) * min(1, r)))
    pen.d.line([(pen.X(a), pen.Y(c)) for a, c in pts], fill=C_AM, width=pen.px(1.6), joint="curve")
    for i, (a, c) in enumerate(pts):
        pen.dot(a, c, 1.8, C_AM)
        pen.text(a, c - 14, "%.2f‰" % (1.8 + i * 0.4), 8.5, (255, 200, 130, 200), False, "ma")
    pen.text(pl[0] - 34, y1 + 44, "转化量占比", 8.5, (184, 244, 236, 140))
    pen.text(pl[2], y1 + 44, "曝光成交率‰", 8.5, (255, 178, 90, 160), False, "ra")


def _card_radar(pen, b, p, title, en, series):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, title, en, x1, C_CY, [("短板 支付达成", C_AM)])
    cx = (x1 + x2) / 2
    cy = y1 + 62 + (y2 - y1 - 84) * 0.52
    r = min((x2 - x1) * 0.27, (y2 - y1 - 84) * 0.36)
    radar(pen, cx, cy, r, series, ["流量获取", "点击转化", "加购转化", "支付达成", "客单价"],
          bounds=(x1 + 10, y1 + 44, x2 - 10, y2 - 26))
    for i, (name, _, col) in enumerate(series):
        pen.dot(x1 + 18 + i * 74, y2 - 14, 3, col)
        pen.text(x1 + 25 + i * 74, y2 - 21, name, 9, (226, 242, 242, 140))


def _card_actions(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    total = sum(a[3] for a in p["actions"])
    pen.card_hd(b, "优化方向 · 本周行动", "OPTIMIZATION BACKLOG", x1, C_AM,
                [("P0 ×2", C_RD), ("合计收益 " + money(total, p["cur"]), C_GR)])
    n = len(p["actions"])
    cw = (x2 - x1 - 26 - 10 * (n - 1)) / n
    cbt = y2 - 54
    for i, (tag, title, desc, gain, prog, _lvl) in enumerate(p["actions"]):
        bx1 = x1 + 13 + i * (cw + 10)
        bx2 = bx1 + cw
        pen.rrect((bx1, y1 + 46, bx2, cbt), 12, (255, 255, 255, 8), (255, 255, 255, 22), 1)
        col = C_RD if tag == "P0" else C_AM
        pen.chip((bx1 + 10, y1 + 54, bx1 + 34, y1 + 72), tag, col, 6, 9.5)
        pen.text(bx1 + 10, y1 + 80, title, 11, C_TX, True)
        line, yy = "", y1 + 100
        for ch in desc:
            if pen.tw(line + ch, 9) > cw - 22:
                pen.text(bx1 + 10, yy, line, 9, (226, 242, 242, 138))
                yy += 13
                line = ch
            else:
                line += ch
        if line and yy < cbt - 46:
            pen.text(bx1 + 10, yy, line, 9, (226, 242, 242, 138))
        # 进度
        pw = cw - 20
        pen.rrect((bx1 + 10, cbt - 26, bx1 + 10 + pw, cbt - 20), 3, (255, 255, 255, 22))
        grad_bar(pen, (bx1 + 10, cbt - 26, bx1 + 10 + pw * prog, cbt - 20),
                 (95, 240, 226), (34, 150, 238), 3)
        pen.text(bx2 - 10, cbt - 18, "预期 " + money(gain, p["cur"]), 9.5, C_GR, False, "ra")
    pen.rrect((x1 + 13, y2 - 40, x2 - 13, y2 - 12), 10, (255, 255, 255, 8), (255, 255, 255, 18), 1)
    pen.text(x1 + 24, y2 - 26, "合计预期收益", 9.5, (226, 242, 242, 150))
    pen.num(x1 + 92, y2 - 34, "+" + money(total, p["cur"]), 13, C_GR)
    pen.text(x1 + 220, y2 - 26, "≈ 大盘 %.1f%% · 扣项按单件口径反推" % ((total / st["gmv"]) * 100),
             9, (226, 242, 242, 110))


# ---------------------------------------------------------------- 页：商品
def page_goods(pen, x0, y0, w, h, p, st, state):
    cols = grid_cols(x0, w)
    rows = row_heights(y0, h, [112, None, None])
    kpis = (("在架 SKU", "ACTIVE SKU", "%d" % (int(len(p["top"]) * 42)), "个", C_CY, "4.2%"),
            ("动销率", "SELL-THROUGH", "%.1f" % (68.4 + (1.2 if p["sub"] == "DY" else 0)), "%", C_CY, "2.6%"),
            ("爆款数", "HOT ITEMS", "%d" % (12 + (3 if p["sub"] == "DY" else 0)), "款", C_CY, "8.1%"),
            ("Top10 集中度", "TOP10 SHARE", "45.5", "%", C_AM, "1.4%"),
            ("加权平均毛利率", "AVG GROSS", "%.1f" % ((1 - p["cost"]) * 100 - p["commision"] * 100), "%", C_AM, "0.9%"))
    for i in range(5):
        # 12 列分 5 张：2,2,2,3,3
        starts = (1, 3, 5, 7, 10)
        ends = (3, 5, 7, 10, 13)
        cx1, cx2 = col_span(cols, starts[i], ends[i])
        label, en, val, unit, acc, delta = kpis[i]
        kpi_card(pen, (cx1, rows[0][0], cx2, rows[0][1]), label, en, val, unit, "",
                 delta, True, [0.5, 0.55, 0.6, 0.58, 0.66, 0.7, 0.68, 0.75], acc)

    y1, y2 = rows[1]
    a1, a2 = col_span(cols, 1, 5)
    _card_cat_donut(pen, (a1, y1, a2, y2), p, st)
    b1, b2 = col_span(cols, 5, 11)
    _card_sku_matrix(pen, (b1, y1, b2, y2), p, st)
    c1, c2 = col_span(cols, 11, 13)
    _card_cat_margin(pen, (c1, y1, c2, y2), p, st)

    y1, y2 = rows[2]
    d1, d2 = col_span(cols, 1, 8)
    _card_newitems(pen, (d1, y1, d2, y2), p, st)
    e1, e2 = col_span(cols, 8, 13)
    _card_stock(pen, (e1, y1, e2, y2), p, st)
    return []


def _card_cat_donut(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "类目 GMV 环饼", "CATEGORY GMV MIX", x1, C_CY)
    cx = x1 + (x2 - x1) * 0.36
    cy = y1 + (y2 - y1) * 0.52
    r = min((x2 - x1) * 0.30, (y2 - y1) * 0.34)
    pal = [C_CY, (58, 196, 232), C_AM, C_RD, C_GR, C_BL]
    donut(pen, cx, cy, r * 0.42, r, p["cats"], pal, ("GMV", num_cn(st["gmv"], 0)))
    legend_h(pen, cx, y2 - 24, [c[0] for c in p["cats"][:4]], pal)


def _card_sku_matrix(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "SKU 效能矩阵", "SKU EFFICIENCY MATRIX", x1, C_CY,
                [("气泡=GMV", C_CY)])
    pl = (x1 + 46, y1 + 60, x2 - 30, y2 - 44)
    for i in range(4):
        xx = pl[0] + (pl[2] - pl[0]) * i / 3
        pen.line([(xx, pl[1]), (xx, pl[3])], (255, 255, 255, 12), 1)
        pen.line([(pl[0], pl[3] - (pl[3] - pl[1]) * i / 3), (pl[2], pl[3] - (pl[3] - pl[1]) * i / 3)],
                 (255, 255, 255, 12), 1)
    pen.text(pl[0] + 6, pl[3] + 4, "曝光量 →", 9.5, (226, 242, 242, 95))
    pen.text(pl[0] - 10, pl[1], "转化率 ↑", 9.5, (226, 242, 242, 95), False, "rm")
    pts = []
    for i, (name, gmv, rate) in enumerate(p["top"]):
        pts.append((name, 0.18 + (i / 10.0) * 0.7, min(0.95, 0.30 + rate * 0.15), gmv))
    scatter(pen, pl, pts, [C_CY, C_AM, C_BL])
    pen.line([(pl[0], pl[3] - (pl[3] - pl[1]) * 0.55), (pl[2], pl[3] - (pl[3] - pl[1]) * 0.55)],
             (255, 107, 107, 120), 1)


def _card_cat_margin(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "类目毛利 / 净利", "GROSS × NET", x1, C_AM)
    rows = []
    for i, (name, share) in enumerate(p["cats"][:5]):
        gross = 100 - p["cost"] * 100 - share * 20
        netr = gross - p["ads"] * 100 - 6
        rows.append((name, gross, netr))
    yy = y1 + 64
    rh = (y2 - y1 - 84) / max(1, len(rows))
    pen.text(x2 - 74, y1 + 48, "毛利", 8.5, (226, 242, 242, 100))
    pen.text(x2 - 13, y1 + 48, "净利", 8.5, (226, 242, 242, 100), False, "ra")
    for name, gross, netr in rows:
        pen.text(x1 + 13, yy + 4, name, 9.5, (226, 242, 242, 155))
        pen.num(x2 - 62, yy, "%.1f%%" % gross, 12, C_CY, "ra")
        pen.num(x2 - 13, yy, "%.1f%%" % netr, 12, C_AM, "ra")
        yy += rh
        pen.line([(x1 + 13, yy - 6), (x2 - 13, yy - 6)], (255, 255, 255, 10), 1)


def _card_newitems(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "上新节奏与新品 GMV 占比", "NEW LISTING RHYTHM", x1, C_CY,
                [("新品占比 18.4%", C_AM)])
    pl = (x1 + 44, y1 + 60, x2 - 44, y2 - 40)
    vals = [3, 5, 4, 7, 6, 9, 8, 11, 10, 13, 12, 15]
    mx = max(vals)
    n = len(vals)
    slot = (pl[2] - pl[0]) / n
    for i in range(4):
        yy = pl[3] - (pl[3] - pl[1]) * i / 3
        pen.line([(pl[0], yy), (pl[2], yy)], (255, 255, 255, 12), 1)
        pen.text(pl[0] - 8, yy, "%d" % (mx * i / 3), 9, (226, 242, 242, 90), False, "rm")
    for i, v in enumerate(vals):
        hgt = (pl[3] - pl[1]) * v / mx
        cx = pl[0] + slot * (i + 0.5)
        grad_bar(pen, (cx - slot * 0.3, pl[3] - hgt, cx + slot * 0.3, pl[3]),
                 (95, 240, 226), (34, 150, 238), 3)
        pen.text(cx, pl[3] + 6, "%d月" % (i % 12 + 1), 8.5, (226, 242, 242, 100), False, "ma")


def _card_stock(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "滞销库存预警", "SLOW-MOVING STOCK", x1, C_RD, [("18 SKU 超 45 天", C_RD)])
    rows = []
    for i, (name, gmv, rate) in enumerate(p["top"][-5:]):
        rows.append(("%s" % name, 1.0 - i * 0.12,
                     "库存 %d · %d 天未动" % (60 + i * 12, 46 + i * 9)))
    hbars(pen, (x1 + 16, y1 + 56, x2 - 16, y2 - 14), rows, 1.0,
          [((255, 160, 160), (255, 107, 107))])


# ---------------------------------------------------------------- 页：流量
def page_traffic(pen, x0, y0, w, h, p, st, state):
    cols = grid_cols(x0, w)
    rows = row_heights(y0, h, [112, None, None])
    kpis = (("曝光量", "EXPOSURE", num_cn(p["exposure"], 0), "PV", C_CY, "7.4%"),
            ("访客数", "VISITORS", num_cn(st["visitors"], 0), "UV", C_CY, "5.8%"),
            ("点击率", "CTR", "%.1f" % (p["ctr"] * 100), "%", C_CY, "0.6pt"),
            ("人均停留", "AVG DWELL", "%.1f" % (48 + p["ctr"] * 100), "秒", C_AM, "3.2%"),
            ("新增粉丝", "NEW FOLLOWERS", num_cn(st["orders"] * 0.34, 0), "人", C_AM, "12.1%"))
    for i in range(5):
        starts = (1, 3, 5, 7, 10)
        ends = (3, 5, 7, 10, 13)
        cx1, cx2 = col_span(cols, starts[i], ends[i])
        label, en, val, unit, acc, delta = kpis[i]
        kpi_card(pen, (cx1, rows[0][0], cx2, rows[0][1]), label, en, val, unit, "",
                 delta, True, [0.45, 0.5, 0.55, 0.52, 0.6, 0.66, 0.64, 0.72], acc)

    y1, y2 = rows[1]
    a1, a2 = col_span(cols, 1, 7)
    _card_ch_ctr(pen, (a1, y1, a2, y2), p, st)
    b1, b2 = col_span(cols, 7, 11)
    _card_hour_traffic(pen, (b1, y1, b2, y2), p, st)
    c1, c2 = col_span(cols, 11, 13)
    _card_donut_src(pen, (c1, y1, c2, y2), p, st)

    y1, y2 = rows[2]
    d1, d2 = col_span(cols, 1, 7)
    _card_keywords(pen, (d1, y1, d2, y2), p, st)
    e1, e2 = col_span(cols, 7, 13)
    _card_scene(pen, (e1, y1, e2, y2), p, st)
    return []


def _card_ch_ctr(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "渠道曝光 × 点击率", "CHANNEL EXPOSURE × CTR", x1, C_CY)
    rows = []
    for i, (name, share) in enumerate(p["channels"]):
        ctr = p["ctr"] * (1.4 - i * 0.13)
        rows.append((name, share, "%s · CTR %.1f%%" % (num_cn(p["exposure"] * share, 0), ctr * 100)))
    hbars(pen, (x1 + 16, y1 + 58, x2 - 16, y2 - 14), rows, 0.42,
          [((95, 240, 226), (34, 150, 238))])


def _card_hour_traffic(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "分时流量与转化率", "HOURLY TRAFFIC × CVR", x1, C_AM)
    pl = (x1 + 40, y1 + 62, x2 - 40, y2 - 40)
    vals = [v / max(p["buckets"]) for v in p["buckets"]]
    n = len(vals)
    slot = (pl[2] - pl[0]) / n
    bw = slot * 0.44
    for i, v in enumerate(vals):
        hgt = (pl[3] - pl[1]) * v
        cx = pl[0] + slot * (i + 0.5)
        grad_bar(pen, (cx - bw / 2, pl[3] - hgt, cx + bw / 2, pl[3]),
                 (95, 240, 226), (34, 150, 238), 3)
        if i % 2 == 0:
            pen.text(cx, pl[3] + 6, "%02d" % (i * 2), 8.5, (226, 242, 242, 100), False, "ma")
    pts = [(pl[0] + slot * (i + 0.5), pl[3] - (pl[3] - pl[1]) * (0.30 + 0.45 * v))
           for i, v in enumerate(vals)]
    pen.d.line([(pen.X(a), pen.Y(c)) for a, c in pts], fill=C_AM, width=pen.px(1.8), joint="curve")


def _card_donut_src(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "流量来源结构", "TRAFFIC SOURCE", x1, C_CY)
    cx = (x1 + x2) / 2
    cy = y1 + (y2 - y1) * 0.40
    r = min((x2 - x1) * 0.26, (y2 - y1) * 0.24)
    donut(pen, cx, cy, r * 0.40, r, p["channels"][:5], [C_CY, C_AM, C_BL, C_GR, C_RD])
    legend_h(pen, cx, y2 - 20, [c[0] for c in p["channels"][:3]], [C_CY, C_AM, C_BL], 10)


def _card_keywords(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "搜索关键词 Top10", "SEARCH KEYWORDS", x1, C_CY,
                [("自然搜索占比 33%", C_CY)])
    rows = []
    for i, (kw, vol, ctr) in enumerate(p["keywords"]):
        rows.append(("%02d. %s" % (i + 1, kw), vol / 512000.0,
                     "%s · CTR %.1f%%" % (num_cn(vol, 0), ctr * 100)))
    hbars(pen, (x1 + 16, y1 + 56, x2 - 16, y2 - 12), rows, 1.05,
          [((95, 240, 226), (34, 150, 238))])


def _card_scene(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "三大场景流量质量对比", "SCENE QUALITY", x1, C_AM)
    scenes = (("推荐流", 0.72, 0.44, 0.31), ("搜索", 0.58, 0.62, 0.48), ("直播间", 0.41, 0.78, 0.52))
    labels = ("曝光占比", "点击率", "转化率")
    pl = (x1 + 46, y1 + 58, x2 - 24, y2 - 54)
    group = (pl[2] - pl[0]) / 3
    for i, (name, a, b2, c) in enumerate(scenes):
        gx = pl[0] + group * i
        for j, v in enumerate((a, b2, c)):
            bw = group * 0.19
            hgt = (pl[3] - pl[1]) * v
            cx = gx + group * (0.14 + j * 0.26)
            grad_bar(pen, (cx, pl[3] - hgt, cx + bw, pl[3]),
                     [(95, 240, 226), (58, 196, 232), (255, 200, 130)][j],
                     (34, 150, 238), 3)
            pen.text(cx + bw / 2, pl[3] - hgt - 13, "%.0f%%" % (v * 100), 8.5,
                     (226, 242, 242, 150), False, "ma")
        pen.text(gx + group / 2, pl[3] + 6, name, 9.5, (226, 242, 242, 140), False, "ma")
    for j, lb in enumerate(labels):
        pen.dot(x1 + 18 + j * 62, y2 - 14, 3,
                [(95, 240, 226), (58, 196, 232), (255, 200, 130)][j])
        pen.text(x1 + 24 + j * 62, y2 - 22, lb, 9, (226, 242, 242, 130))


# ---------------------------------------------------------------- 页：转化
def page_conv(pen, x0, y0, w, h, p, st, state):
    cols = grid_cols(x0, w)
    rows = row_heights(y0, h, [112, None, None])
    kpis = (("支付转化率", "PAY CVR", "%.2f" % (st["cvr"] * 100), "%", C_CY, "0.32pt"),
            ("下单→支付达成率", "PAID / PLACED", "%.1f" % (p["pay"] * 100), "%", C_AM, "1.8%"),
            ("客单价", "AOV", "%.2f" % st["aov"], "", C_AM, "3.1%"),
            ("件单比", "UNITS / ORDER", "%.2f" % (p["units"] / p["orders"]), "", C_CY, "0.4%"),
            ("退货退款率", "REFUND RATE", "%.1f" % (p["ret"] * 100), "%", C_RD, "1.2pt"))
    for i in range(5):
        starts = (1, 3, 5, 7, 10)
        ends = (3, 5, 7, 10, 13)
        cx1, cx2 = col_span(cols, starts[i], ends[i])
        label, en, val, unit, acc, delta = kpis[i]
        up = i not in (4,)
        kpi_card(pen, (cx1, rows[0][0], cx2, rows[0][1]), label, en, val, unit, "",
                 delta, up, [0.5, 0.54, 0.58, 0.62, 0.6, 0.66, 0.7, 0.74], acc)

    y1, y2 = rows[1]
    a1, a2 = col_span(cols, 1, 5)
    _card_5funnel(pen, (a1, y1, a2, y2), p, st)
    b1, b2 = col_span(cols, 5, 10)
    _card_pay_by_ch(pen, (b1, y1, b2, y2), p, st)
    c1, c2 = col_span(cols, 10, 13)
    _card_cvr14(pen, (c1, y1, c2, y2), p, st)

    y1, y2 = rows[2]
    d1, d2 = col_span(cols, 1, 6)
    _card_refund(pen, (d1, y1, d2, y2), p, st)
    e1, e2 = col_span(cols, 6, 13)
    _card_heat(pen, (e1, y1, e2, y2), p, st)
    return []


def _card_5funnel(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "五级漏斗", "5-STAGE FUNNEL", x1, C_CY)
    vis = p["exposure"] / 1000.0
    stages = [("曝光", vis, ""), ("点击", vis * p["ctr"], "%.1f%%" % (p["ctr"] * 100)),
              ("加购", vis * p["ctr"] * 0.42, "42.0%"),
              ("下单", p["orders"] / p["pay"] / 1000.0, "18.1%"),
              ("支付", p["orders"] / 1000.0, "%.1f%%" % (p["pay"] * 100))]
    funnel(pen, (x1 + 12, y1 + 54, x2 - 34, y2 - 14), stages,
           [(32, 190, 172), (30, 150, 178), (28, 118, 158), (240, 150, 62), (236, 104, 84)])


def _card_pay_by_ch(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "分渠道支付转化率", "PAY CVR BY CHANNEL", x1, C_CY)
    rows = []
    for i, (name, share) in enumerate(p["channels"]):
        rows.append((name, 0.86 - i * 0.09,
                     "%.1f%% · 单量 %s" % ((p["pay"] * 100) - i * 3.4, num_cn(p["orders"] * share, 0))))
    hbars(pen, (x1 + 16, y1 + 58, x2 - 16, y2 - 14), rows, 0.9,
          [((95, 240, 226), (34, 150, 238))])


def _card_cvr14(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "近 14 日转化率", "14D CVR TREND", x1, C_AM)
    pl = (x1 + 30, y1 + 66, x2 - 20, y2 - 34)
    vals = [3.0, 3.4, 3.1, 3.6, 3.2, 3.8, 3.5, 4.0, 3.7, 3.9, 3.6, 4.2, 3.8, 3.13]
    mx, mn = max(vals), min(vals)
    pts = [(pl[0] + (pl[2] - pl[0]) * i / (len(vals) - 1),
            pl[3] - (pl[3] - pl[1]) * ((v - mn) / max(1e-6, mx - mn))) for i, v in enumerate(vals)]
    pen.d.line([(pen.X(a), pen.Y(c)) for a, c in pts], fill=C_AM, width=pen.px(2), joint="curve")
    for a, c in pts:
        pen.dot(a, c, 1.5, C_AM)
    pen.text(pl[0], pl[1] - 12, "%.2f%%" % mx, 9, (255, 200, 130, 180))
    pen.text(pl[2], pl[3] + 4, "14 天前 → 昨天", 8.5, (226, 242, 242, 100), False, "ra")


def _card_refund(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "退款原因分布", "REFUND REASONS", x1, C_RD,
                [("退款额 " + money(st["refund"], p["cur"]), C_RD)])
    cx = x1 + (x2 - x1) * 0.34
    cy = y1 + (y2 - y1) * 0.46
    r = min((x2 - x1) * 0.18, (y2 - y1) * 0.26)
    donut(pen, cx, cy, r * 0.42, r, p["refunds"], [C_RD, C_AM, C_CY, C_BL, C_GR],
          ("退款率", "%.1f%%" % (p["ret"] * 100)))
    ly = cy - r + 6
    for i, (name, share) in enumerate(p["refunds"]):
        pen.dot(x1 + (x2 - x1) * 0.62, ly + i * 20, 3,
                [C_RD, C_AM, C_CY, C_BL, C_GR][i])
        pen.text(x1 + (x2 - x1) * 0.62 + 9, ly + i * 20 - 6, name, 9.5, (226, 242, 242, 150))
        pen.text(x2 - 16, ly + i * 20 - 6, "%.0f%%" % (share * 100), 9.5,
                 (226, 242, 242, 120), False, "ra")


def _card_heat(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "时段 × 渠道 曝光热力", "HOUR × CHANNEL HEATMAP", x1, C_AM)
    hours = ["00", "04", "08", "12", "16", "20"]
    cells = []
    for i, (name, share) in enumerate(p["channels"][:5]):
        row = []
        for j, hr in enumerate(hours):
            k = math.sin((j + 1) / 6 * math.pi) * (1 - i * 0.12)
            row.append(max(0.02, k * share * 3))
        cells.append(row)
    heatmap(pen, (x1 + 16, y1 + 74, x2 - 20, y2 - 22),
            [c[0] for c in p["channels"][:5]], hours, cells)
    pen.text(x1 + 16, y2 - 14, "低", 8.5, (226, 242, 242, 100))
    pen.text(x2 - 20, y2 - 14, "高", 8.5, (255, 178, 90, 160), False, "ra")


# ---------------------------------------------------------------- 页：优化
def page_opt(pen, x0, y0, w, h, p, st, state):
    cols = grid_cols(x0, w)
    rows = row_heights(y0, h, [112, None, None])
    total_gain = sum(a[3] for a in p["actions"])
    kpis = (("待办项", "OPEN ITEMS", "%d" % (11 + len(p["actions"])), "项", C_CY, "3 项"),
            ("P0 项", "P0 ITEMS", "2", "项", C_RD, "0 项"),
            ("预期收益合计", "EXPECTED GAIN", money(total_gain, p["cur"], 1), "", C_GR, "12.4%"),
            ("已闭环", "CLOSED", "8", "项", C_CY, "2 项"),
            ("健康分", "HEALTH SCORE", "%.0f" % (68 + p["ctr"] * 100), "分", C_AM, "4 分"))
    for i in range(5):
        starts = (1, 3, 5, 7, 10)
        ends = (3, 5, 7, 10, 13)
        cx1, cx2 = col_span(cols, starts[i], ends[i])
        label, en, val, unit, acc, delta = kpis[i]
        kpi_card(pen, (cx1, rows[0][0], cx2, rows[0][1]), label, en, val, unit, "",
                 delta, i != 1, [0.5, 0.56, 0.6, 0.58, 0.64, 0.7, 0.68, 0.76], acc)

    y1, y2 = rows[1]
    a1, a2 = col_span(cols, 1, 5)
    _card_radar(pen, (a1, y1, a2, y2), p, "三周对比雷达", "3-WEEK RADAR",
                [("本周", p["radar"], C_CY),
                 ("目标", [86, 80, 84, 92, 78], C_AM),
                 ("上周", [max(0, v - 6) for v in p["radar"]], C_BL)])

    b1, b2 = col_span(cols, 5, 9)
    _card_matrix(pen, (b1, y1, b2, y2), p, st)

    c1, c2 = col_span(cols, 9, 13)
    _card_gmv_bridge(pen, (c1, y1, c2, y2), p, st)

    y1, y2 = rows[2]
    d1, d2 = col_span(cols, 1, 8)
    _card_schedule(pen, (d1, y1, d2, y2), p, st)
    e1, e2 = col_span(cols, 8, 13)
    _card_action_list(pen, (e1, y1, e2, y2), p, st)
    return []


def _card_matrix(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "投入 × 收益 优先级矩阵", "IMPACT × EFFORT", x1, C_AM)
    pl = (x1 + 46, y1 + 62, x2 - 26, y2 - 40)
    pen.text(pl[0] + 4, pl[3] + 6, "投入 →", 9, (226, 242, 242, 95))
    pen.text(pl[0], pl[1], "↑ 收益", 9, (226, 242, 242, 95))
    for i in range(3):
        xx = pl[0] + (pl[2] - pl[0]) * (i + 0.5) / 3
        pen.line([(xx, pl[1]), (xx, pl[3])], (255, 255, 255, 12), 1)
        yy = pl[1] + (pl[3] - pl[1]) * (i + 0.5) / 3
        pen.line([(pl[0], yy), (pl[2], yy)], (255, 255, 255, 12), 1)
    pts = [("催付", 0.28, 0.86, 46), ("退款冲减", 0.44, 0.66, 34),
           ("主图重拍", 0.62, 0.74, 28), ("抬价", 0.78, 0.40, 20),
           ("达人分销", 0.52, 0.52, 24), ("活动报名", 0.34, 0.44, 18)]
    scatter(pen, pl, pts, [C_CY, C_AM, C_BL, C_RD, C_GR])


def _card_gmv_bridge(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "GMV 环比归因瀑布", "GMV ATTRIBUTION", x1, C_CY)
    base = st["gmv"] / 10000.0
    items = [("上周", base * 0.86, False), ("素材", base * 0.09, False),
             ("活动", base * 0.07, False), ("断货", base * 0.04, True),
             ("退款", base * 0.03, True), ("本周", base, False)]
    waterfall(pen, (x1 + 26, y1 + 62, x2 - 16, y2 - 40), items, "", "")


def _card_schedule(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "14 天行动排期", "14-DAY SCHEDULE", x1, C_CY, [("本周 6 项", C_AM)])
    cols_ = 7
    gapx = 5
    gapy = 8
    cellw = (x2 - x1 - 26 - gapx * (cols_ - 1)) / cols_
    cellh = (y2 - y1 - 62 - gapy * 2) / 2
    labels = ("催付", "主图", "退款", "抬价", "达人", "活动", "复盘")
    titles = ("未支付订单催付", "主图重拍", "退款冲减", "抬价测试", "达人分销", "活动报名", "周复盘")
    colors = (C_RD, C_AM, C_RD, C_AM, C_GR, C_CY, C_BL)
    for r in range(2):
        for c in range(cols_):
            i = r * cols_ + c
            bx1 = x1 + 13 + c * (cellw + gapx)
            bx2 = bx1 + cellw
            by1 = y1 + 50 + r * (cellh + gapy)
            by2 = min(by1 + cellh, y2 - 8)
            active = (i % 3 != 1)
            pen.rrect((bx1, by1, bx2, by2), 10,
                      (255, 255, 255, 12) if active else (255, 255, 255, 5),
                      (255, 255, 255, 22), 1)
            pen.text(bx1 + 8, by1 + 7, "D%d" % (i + 1), 8.5, (226, 242, 242, 100))
            pen.text(bx2 - 8, by1 + 7, "10.%02d" % (i + 1), 8, (226, 242, 242, 80), False, "ra")
            if active:
                lab = labels[i % len(labels)]
                pen.chip((bx1 + 7, by1 + 22, bx1 + 7 + pen.tw(lab, 9) + 12, by1 + 37),
                         lab, colors[i % len(colors)], 5, 9)
                pen.text(bx1 + 7, by1 + 44, titles[i % len(titles)], 9, (226, 242, 242, 175))
                pen.rrect((bx1 + 7, by2 - 20, bx2 - 7, by2 - 15), 3, (255, 255, 255, 20))
                grad_bar(pen, (bx1 + 7, by2 - 20, bx1 + 7 + (bx2 - bx1 - 14) * (0.3 + 0.1 * (i % 5)),
                               by2 - 15), (95, 240, 226), (34, 150, 238), 2)
                pen.text(bx1 + 7, by2 - 12, "进行中 · %d%%" % int((0.3 + 0.1 * (i % 5)) * 100), 8,
                         (226, 242, 242, 120))
            else:
                pen.text(bx1 + 7, by1 + 26, "空档 · 留作补位", 8.5, (226, 242, 242, 80))


def _card_action_list(pen, b, p, st):
    x1, y1, x2, y2 = b
    pen.card(b)
    pen.card_hd(b, "优化依据与动作明细", "EVIDENCE × ACTION", x1, C_AM)
    yy = y1 + 46
    for tag, title, desc, gain, prog, _ in p["actions"]:
        col = C_RD if tag == "P0" else C_AM
        pen.chip((x1 + 14, yy, x1 + 40, yy + 18), tag, col, 5, 9)
        pen.text(x1 + 46, yy + 3, title, 10.5, C_TX, True)
        pen.text(x2 - 16, yy + 3, money(gain, p["cur"]), 10, C_GR, False, "ra")
        line = ""
        for ch in desc:
            if pen.tw(line + ch, 9) > (x2 - x1 - 76):
                break
            line += ch
        pen.text(x1 + 14, yy + 23, line, 9, (226, 242, 242, 135))
        yy += 46
    # 依据：本周关键指标（补齐下半区，不做成空白）
    ey = min(yy + 10, y2 - 118)
    pen.text(x1 + 14, ey, "本周关键指标（示例口径）", 9.5, (226, 242, 242, 120))
    pen.line([(x1 + 14, ey + 16), (x2 - 14, ey + 16)], (255, 255, 255, 14), 1)
    rows_k = (("曝光成交率", "%.2f‰" % st["expo_deal"], C_CY),
              ("访客支付转化率", "%.2f%%" % (st["cvr"] * 100), C_AM),
              ("退货退款率", "%.1f%%" % (p["ret"] * 100), C_RD),
              ("单品净利率", "%.1f%%" % (st["net_rate"] * 100), C_GR))
    for i, (k, v, col) in enumerate(rows_k):
        ky = ey + 22 + i * 18
        pen.text(x1 + 14, ky, k, 9, (226, 242, 242, 140), False, "lm")
        pen.num(x2 - 14, ky, v, 11, col, "rm")
    pen.text(x1 + 14, y2 - 20, "口径：示例数据 · 每项收益按单件扣项反推，真实数据接入后按店铺口径替换",
             8.5, (226, 242, 242, 85))


# ---------------------------------------------------------------- 入口
def _profile(state):
    if state.get("plat") == "抖音":
        return "抖音"
    sub = state.get("sub") or "TK"
    return sub if sub in PROFILES else "TK"


def _calc(p, cost, price):
    """利润速算：口径与参考 HTML 一致。"""
    c_comm = p["commision"]
    c_ads = p["ads"]
    freight = p["freight"]
    ret = p["ret"]
    gross = price - cost
    fees = price * c_comm + price * c_ads + freight + ret * (cost + freight)
    net = gross - fees
    net_rate = net / max(1e-6, price)
    be = (cost + freight + ret * (cost + freight)) / max(1e-6, 1 - c_comm - c_ads)
    sug = (cost + freight + ret * (cost + freight)) / max(1e-6, 1 - c_comm - c_ads - 0.15)
    return {"gross": gross, "gross_rate": gross / max(1e-6, price), "fees": fees,
            "net": net, "net_rate_calc": net_rate, "be": be, "sug": sug}


def render(w, h, state):
    """生成整页位图（RGBA，尺寸=窗口画布）。"""
    scale = min(w / 1920.0, h / 1080.0)
    stage_w, stage_h = 1920 * scale, 1080 * scale
    ox, oy = (w - stage_w) / 2.0, (h - stage_h) / 2.0
    img = Image.new("RGBA", (w, h), (4, 8, 11, 255))
    _background(img, w, h, scale, ox, oy)
    pen = Pen(img, scale, ox, oy)

    prof = _profile(state)
    p = PROFILES[prof]
    st = stats(p)
    if state.get("cost") is None:
        state["cost"] = DEFAULT_COST.get(prof, 6.5)
    if state.get("price") is None:
        state["price"] = DEFAULT_PRICE.get(prof, 12.9)
    st["calc"] = _calc(p, state["cost"], state["price"])

    hits = []
    hits += draw_topbar(pen, 1920, state)

    page_y = PAD + TOP_H + GAP
    page_h = 1080 - page_y - PAD
    fn = {"总览": page_overview, "商品": page_goods, "流量": page_traffic,
          "转化": page_conv, "优化": page_opt}.get(state.get("page"), page_overview)
    extra = fn(pen, PAD, page_y, 1920 - PAD * 2, page_h, p, st, state) or []
    for hb in extra:
        hits.append(hb)

    # 视口留白处补底色
    if oy > 0:
        pen.rect((-20, -20, 1940, 0), (4, 8, 11, 255))
        pen.rect((-20, 1080, 1940, 1100), (4, 8, 11, 255))
    if ox > 0:
        pen.rect((-20, -20, 0, 1100), (4, 8, 11, 255))
        pen.rect((1920, -20, 1940, 1100), (4, 8, 11, 255))

    # 命中区 → 画布坐标
    out = []
    for (a, b_, c, d_, act) in hits:
        out.append((pen.X(a), pen.Y(b_), pen.X(c), pen.Y(d_), act))
    return img, out, scale, (ox, oy)


# ---------------------------------------------------------------- 接入
DEFAULT_COST = {"TK": 6.5, "TEMU": 5.2, "ZONO": 12.0, "抖音": 72.0}
DEFAULT_PRICE = {"TK": 18.9, "TEMU": 14.9, "ZONO": 28.9, "抖音": 129.0}


def state_of(app):
    """读取/初始化驾驶舱状态（存在 app 上，跨页与切页都保留）。"""
    st = getattr(app, "_cp_state", None)
    if not isinstance(st, dict):
        st = {"plat": "跨境", "sub": "TK", "page": "总览",
              "cost": None, "price": None, "sync_ok": True}
        app._cp_state = st
    if st.get("plat") not in ("跨境", "抖音"):
        st["plat"] = "跨境"
    if st.get("sub") not in ("TK", "TEMU", "ZONO"):
        st["sub"] = "TK"
    if st.get("page") not in PAGE_KEYS:
        st["page"] = "总览"
    prof = _profile(st)
    if st.get("cost") is None:
        st["cost"] = DEFAULT_COST.get(prof, 6.5)
    if st.get("price") is None:
        st["price"] = DEFAULT_PRICE.get(prof, 12.9)
    return st


def premap(app, w, h, key):
    """切页零等待：把当前平台另外 4 页在空闲时段逐个预烘进缓存。"""
    try:
        token = getattr(app, "_cp_pf_token", 0) + 1
        app._cp_pf_token = token
        todo = [p for p in PAGE_KEYS if (w, h, key[2], key[3], p, key[5], key[6]) not in
                (getattr(app, "_cp_map", {}) or {})]
        if not todo:
            return

        def step():
            if getattr(app, "_cp_pf_token", 0) != token:
                return
            if not todo:
                return
            page = todo.pop(0)
            st = dict(state_of(app))
            st["page"] = page
            k = (w, h, st["plat"], st["sub"], page,
                 round(float(st["cost"]), 2), round(float(st["price"]), 2))
            try:
                if k not in (app._cp_map or {}):
                    if app._cp_map is None:
                        app._cp_map = {}
                    app._cp_map[k] = render(w, h, st)
                    while len(app._cp_map) > 6:
                        app._cp_map.pop(next(iter(app._cp_map)))
            except Exception:
                pass
            if todo:
                app.after(90, step)

        app.after(90, step)
    except Exception:
        pass


def draw(app, w, h):
    """把驾驶舱画到 app.home 画布；返回 True 表示接管了首页。"""
    cv = app.home
    st = state_of(app)
    now = time.localtime()
    st["clock"] = time.strftime("%H:%M:%S", now)
    st["date"] = time.strftime("%Y.%m.%d", now) + " · 星期" + "一二三四五六日"[now.tm_wday]
    st["live"] = True

    key = (w, h, st["plat"], st["sub"], st["page"],
           round(float(st["cost"]), 2), round(float(st["price"]), 2))
    cache = getattr(app, "_cp_cache", None)
    if cache and cache[0] == key:
        img, hits, scale, org = cache[1], cache[2], cache[3], cache[4]
    else:
        store = getattr(app, "_cp_map", None)
        if store is None:
            store = {}
            app._cp_map = store
        got = store.pop(key, None)
        if got is None:
            img, hits, scale, org = render(w, h, st)
        else:
            img, hits, scale, org = got
        app._cp_cache = (key, img, hits, scale, org)
        store[key] = (img, hits, scale, org)
        while len(store) > 6:                  # 只留最近 6 张，控内存（约 90MB 上限）
            store.pop(next(iter(store)))
    premap(app, w, h, key)

    from . import glass
    app._cp_photo = glass.photo(img)
    cv.delete("cp")
    cv.create_image(0, 0, anchor="nw", image=app._cp_photo, tags="cp")

    # 命中区；时钟用画布文字叠层，每秒只改字
    app._home_hits = []
    app._cp_edit_boxes = {}
    clock_box = None
    for (a, b_, c, d, act) in hits:
        if act[0] == "clock":
            clock_box = (a, b_, c, d)
            continue
        app._home_hits.append((a, b_, c, d, (lambda ac=act: _act(app, ac))))
        if act[0] == "edit":
            app._cp_edit_boxes[act[1]] = (a, b_, c, d)

    cv.delete("cpclock")
    if clock_box:
        a, b_, c, d = clock_box
        cv.create_text(a, b_, anchor="nw", text=st["clock"], tags=("cpclock",),
                       font=("Bahnschrift", max(9, int(21 * scale) - 2), "bold"), fill="#2FE6D4")
        cv.create_text(a + 1, b_ + int(30 * scale), anchor="nw", text=st["date"],
                       tags=("cpdate",), font=("Microsoft YaHei", max(6, int(9 * scale)),
                                               "normal"), fill="#7E9096")

    _tick_clock(app, cv)
    app._dash_live = True
    return True


def _tick_clock(app, cv):
    job = getattr(app, "_cp_clock_job", None)
    if job:
        try:
            app.after_cancel(job)
        except Exception:
            pass

    def tick():
        app._cp_clock_job = None
        try:
            if getattr(app, "home", None) is None or not app.home.winfo_exists():
                return
            t = time.localtime()
            cv.itemconfigure("cpclock", text=time.strftime("%H:%M:%S", t))
            cv.itemconfigure("cpdate", text=time.strftime("%Y.%m.%d", t) +
                                                " · 星期" + "一二三四五六日"[t.tm_wday])
        except Exception:
            pass
        try:
            app._cp_clock_job = app.after(1000, tick)
        except Exception:
            app._cp_clock_job = None

    app._cp_clock_job = app.after(1000, tick)


def _act(app, act):
    kind, key = act

    if kind == "page":
        app._cp_state["page"] = key
        app._home_dirty = True
        app._cp_cache = None
        app._draw_home_now()
    elif kind == "plat":
        app._cp_state["plat"] = key
        app._cp_state["sub"] = "TK"
        app._cp_state["cost"] = None
        app._cp_state["price"] = None
        state_of(app)
        app._cp_cache = None
        app._home_dirty = True
        app._draw_home_now()
    elif kind == "sub":
        app._cp_state["sub"] = key
        app._cp_state["cost"] = None
        app._cp_state["price"] = None
        state_of(app)
        app._cp_cache = None
        app._home_dirty = True
        app._draw_home_now()
    elif kind == "settings":
        try:
            app._open_settings()
        except Exception:
            pass
    elif kind == "edit":
        _edit_number(app, key)


def _edit_number(app, key):
    """利润速算的输入：在卡片上叠一个 Entry，回车/失焦写回并重算。"""
    import tkinter as tk
    old = getattr(app, "_cp_entry", None)
    if old is not None:
        try:
            old.destroy()
        except Exception:
            pass
        app._cp_entry = None
    box = (getattr(app, "_cp_edit_boxes", {}) or {}).get(key)
    if not box:
        return
    st = state_of(app)
    var = tk.StringVar(value="%.0f" % float(st.get(key) or 0))

    def commit(_e=None):
        try:
            v = float(str(var.get()).replace(",", "").strip() or 0)
        except Exception:
            v = float(st.get(key) or 0)
        st[key] = max(0.01, v)
        try:
            ent.destroy()
        except Exception:
            pass
        app._cp_entry = None
        app._cp_cache = None
        app._home_dirty = True
        app._draw_home_now()

    ent = tk.Entry(app.home, textvariable=var, bd=0, relief="flat",
                   bg="#10222B", fg="#E8F4F4", insertbackground="#2FE6D4",
                   justify="right", font=("Bahnschrift", 14))
    x1, y1, x2, y2 = box
    ent.place(x=int(x1) + 4, y=int(y1) + 3, width=max(40, int(x2 - x1) - 40),
              height=max(20, int(y2 - y1) - 6))
    ent.focus_set()
    ent.selection_range(0, "end")
    ent.bind("<Return>", commit)
    ent.bind("<KP_Enter>", commit)
    ent.bind("<FocusOut>", commit)
    ent.bind("<Escape>", lambda _e: ent.destroy())
    app._cp_entry = ent

