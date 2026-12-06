# -*- coding: utf-8 -*-
"""电商数据大屏 v2：按参考图 1:1 重排版，静态层烘成一张位图，只有"波形"逐帧动。

为什么这么搭
- 参考图的视觉主体是"深色玻璃卡 + 中央一片流动的青色波面"。
- 大屏最贵的从来不是算数据，是 Tk 每帧重画一屏矢量图元（几十个图元 7ms 起步）。
  所以：卡片/文字/坐标轴全部烘进一张 PIL 位图，屏上只留"一位图 + N 条波形线"。
  波形线只在中央小区域里改坐标，Tk 需要重画的范围就那一块，144 帧也压得住。
- 数据变了才重烘位图，而且放到后台线程烘、烘完再换图，界面一秒都不停。
"""
from __future__ import annotations

import math
import threading
import time

from PIL import Image, ImageDraw, ImageFilter, ImageFont

try:
    from . import activity
except Exception:  # pragma: no cover
    activity = None

# ---------------------------------------------------------------- 配色
BG_TOP = (6, 16, 22)
BG_BOT = (9, 26, 34)
CARD = (15, 34, 44)
CARD2 = (13, 30, 39)
LINE = (30, 62, 76)
TXT = (226, 243, 246)
SUB = (126, 155, 166)
DIM = (88, 114, 126)
CYAN = (53, 224, 208)
CYAN_D = (26, 120, 126)
AMBER = (242, 163, 60)
WHITE = (247, 253, 253)

_FONTS = {}


def _font(size: int, bold: bool = False):
    key = (size, bold)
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


def _num_font(size: int, bold: bool = True):
    key = ("num", size, bold)
    f = _FONTS.get(key)
    if f is not None:
        return f
    f = None
    for n in (("seguisb.ttf", "segoeui.ttf", "msyhbd.ttc") if bold
              else ("segoeui.ttf", "msyh.ttc")):
        try:
            f = ImageFont.truetype("C:/Windows/Fonts/" + n, size)
            break
        except Exception:
            continue
    if f is None:
        f = _font(size, bold)
    _FONTS[key] = f
    return f


def _fmt(v):
    """数字好看一点：过万折成"万"，其余保留一位。"""
    try:
        f = float(v)
    except Exception:
        return str(v)
    if abs(f) >= 100000000:
        return "%.2f亿" % (f / 100000000.0)
    if abs(f) >= 10000:
        return "%.1f万" % (f / 10000.0)
    if abs(f) >= 1000:
        return "%.0f" % f
    if abs(f) >= 10:
        return "%.1f" % f
    return ("%.2f" % f).rstrip("0").rstrip(".")


def _norm(v):
    """整数化，去掉 .0。"""
    try:
        return str(int(float(v)))
    except Exception:
        return str(v)


def _mix(c1, c2, k):
    k = max(0.0, min(1.0, k))
    return tuple(int(c1[i] + (c2[i] - c1[i]) * k) for i in range(3))


# ---------------------------------------------------------------- 静态层

def _bg(w, h):
    """深色底：竖向渐变 + 两团极淡辉光（低频，烘一次就够）。"""
    strip = Image.new("RGB", (1, max(2, h)))
    px = strip.load()
    for y in range(strip.height):
        k = y / max(1, strip.height - 1)
        px[0, y] = _mix(BG_TOP, BG_BOT, k * 0.9 + 0.1)
    bg = strip.resize((w, h), Image.BILINEAR).convert("RGBA")

    def glow(cx, cy, r, color, a):
        s = 64
        g = Image.new("L", (s, s), 0)
        d = ImageDraw.Draw(g)
        d.ellipse((0, 0, s - 1, s - 1), fill=a)
        # 径向柔化
        g = g.resize((2 * r, 2 * r), Image.BILINEAR)
        layer = Image.new("RGBA", (2 * r, 2 * r), color + (0,))
        layer.putalpha(g)
        bg.alpha_composite(layer, (int(cx - r), int(cy - r)))

    glow(w * 0.72, -h * 0.10, int(w * 0.30), (20, 78, 92), 70)
    glow(w * 0.18, h * 1.05, int(w * 0.26), (16, 64, 78), 60)
    return bg


def _card(d, box, r=16, fill=CARD, outline=LINE, glow=False):
    x1, y1, x2, y2 = [int(v) for v in box]
    d.rounded_rectangle((x1, y1, x2, y2), radius=r, fill=fill, outline=outline, width=1)


def _txt(d, xy, text, size=9, color=SUB, bold=False, anchor="la"):
    d.text((int(xy[0]), int(xy[1])), str(text), font=_font(size, bold), fill=color, anchor=anchor)


def _num(d, xy, text, size=34, color=TXT, anchor="lm", bold=True):
    """数字走数字字体；带中文单位（万/亿）时换回中文字体，免得出现方块。"""
    txt = str(text)
    f = _font(size, bold) if any(ord(ch) > 0x2E80 for ch in txt) else _num_font(size, bold)
    d.text((int(xy[0]), int(xy[1])), txt, font=f, fill=color, anchor=anchor)


def _spark(d, box, vals, color=CYAN, width=2):
    x1, y1, x2, y2 = box
    vs = list(vals) or [0]
    n = len(vs)
    lo, hi = min(vs), max(vs)
    rng = (hi - lo) or 1
    pts = []
    for i, v in enumerate(vs):
        x = x1 + (x2 - x1) * (i / max(1, n - 1))
        y = y2 - (y2 - y1) * ((v - lo) / rng)
        pts.append((x, y))
    if len(pts) > 1:
        d.line(pts, fill=color, width=width, joint="curve")


def _gauge(d, cx, cy, r, ratio, color=CYAN):
    ratio = max(0.0, min(1.0, float(ratio or 0)))
    ring = tuple(max(0, c - 120) for c in color)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=ring, width=4)
    if ratio > 0.01:
        d.pieslice((cx - r, cy - r, cx + r, cy + r), -90, -90 + 360 * ratio, fill=color)
    o = r - 8
    d.ellipse((cx - o, cy - o, cx + o, cy + o), fill=CARD)


def _fire(img, box, seed=0):
    """参考图右上角那团"火/星云"：几条暖色渐变椭圆叠出来的低频氛围图。"""
    x1, y1, x2, y2 = [int(v) for v in box]
    w, h = max(2, x2 - x1), max(2, y2 - y1)
    s = 128
    layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    dd = ImageDraw.Draw(layer)
    blobs = ((0.70, 0.26, 0.30, (255, 186, 96, 205)),
             (0.58, 0.46, 0.26, (255, 130, 48, 185)),
             (0.84, 0.14, 0.16, (255, 232, 176, 160)),
             (0.46, 0.74, 0.22, (170, 92, 50, 140)),
             (0.26, 0.36, 0.20, (110, 70, 52, 110)))
    for bx, by, br, col in blobs:
        dd.ellipse(((bx - br) * s, (by - br) * s, (bx + br) * s, (by + br) * s), fill=col)
    layer = layer.filter(ImageFilter.GaussianBlur(s * 0.06))
    layer = layer.resize((w, h), Image.BICUBIC)
    img.paste(layer, (x1, y1), layer)


def _icon(d, xy, kind, color):
    """底部导航的极简线图标（不依赖图标字体）。"""
    x, y = xy
    c = color
    if kind == "home":
        d.polygon([(x - 7, y + 1), (x, y - 7), (x + 7, y + 1)], fill=c)
        d.rectangle((x - 5, y + 1, x + 5, y + 7), fill=c)
    elif kind == "grid":
        for i in range(2):
            for j in range(2):
                d.rectangle((x - 7 + i * 8, y - 7 + j * 8, x - 3 + i * 8, y - 3 + j * 8), fill=c)
    elif kind == "path":
        d.line([(x - 8, y + 6), (x - 2, y - 2), (x + 3, y + 3), (x + 8, y - 6)], fill=c, width=2)
        d.ellipse((x - 10, y + 4, x - 6, y + 8), fill=c)
    elif kind == "flow":
        for k in range(3):
            d.line([(x - 8, y - 5 + k * 5), (x + 8, y - 5 + k * 5)], fill=c, width=1 + k % 2)
    elif kind == "chart":
        for k, v in enumerate((4, 9, 6, 12)):
            d.rectangle((x - 8 + k * 5, y + 6 - v, x - 5 + k * 5, y + 6), fill=c)
    elif kind == "gear":
        d.ellipse((x - 7, y - 7, x + 7, y + 7), outline=c, width=1)
        d.ellipse((x - 3, y - 3, x + 3, y + 3), fill=c)


def build_static(w, h, d, plat, navs, clock_text, date_text):
    """把整屏除波形以外的所有东西烘成一张 RGBA 位图。"""
    img = _bg(w, h)
    dr = ImageDraw.Draw(img)
    dr._image = img

    m = 14
    # ---- 外框：深色玻璃容器
    dr.rounded_rectangle((m, m, w - m, h - m), radius=22,
                         fill=(8, 19, 26, 255), outline=(26, 54, 66, 255), width=1)

    pad = m + 16
    inner_x1, inner_x2 = pad, w - pad
    inner_y1, inner_y2 = m + 46, h - m - 66

    # ---- 顶栏：平台选择 + 标题 + 时钟
    px1, py1, px2, py2 = inner_x1, m + 12, inner_x1 + 118, m + 38
    dr.rounded_rectangle((px1, py1, px2, py2), radius=8, fill=(16, 38, 48), outline=(34, 72, 86))
    _txt(dr, (px1 + 10, py1 + 6), "◧", 10, CYAN)
    _txt(dr, (px1 + 26, py1 + 6), d.get("plat", "选择平台"), 9, TXT)
    _txt(dr, (px2 - 12, py1 + 7), "▾", 9, SUB, anchor="ra")

    _txt(dr, (inner_x1 + 136, py1 - 1), "电商数据大屏", 14, TXT, True)
    _txt(dr, (inner_x1 + 136, py1 + 17), d.get("sub") or "TikTok Shop 跨境 · 当地币口径", 8, SUB)

    cw = _font(9, True).getlength("00:00:00")
    _num(dr, (inner_x2 - 4, py1 + 2), clock_text, 17, CYAN, anchor="ra", bold=True)
    _txt(dr, (inner_x2 - 4, py1 + 20), date_text, 7, SUB, anchor="ra")

    # ---- 栅格
    gap = 10
    usable_w = inner_x2 - inner_x1
    top_h = int((inner_y2 - inner_y1) * 0.235)
    mid_h = int((inner_y2 - inner_y1) * 0.475)
    top_y = inner_y1
    mid_y = top_y + top_h + gap

    w_spark = int(usable_w * 0.155)
    w_fire = int(usable_w * 0.245)
    kpi_w = int((usable_w - w_spark - w_fire - gap * 4) / 3)

    # ---- 顶排 1：近 7 天走势小卡
    _card(dr, (inner_x1, top_y, inner_x1 + w_spark, top_y + top_h), fill=CARD)
    _txt(dr, (inner_x1 + 12, top_y + 10), "在库商品", 8, SUB)
    _num(dr, (inner_x1 + 12, top_y + 30), d.get("total", 0), 20, TXT)
    _txt(dr, (inner_x1 + 12, top_y + 54), "条 · 来源本机商品库", 7, DIM)
    if any(d.get("trend") or []):
        # 全 0 时不下笔：一条 0 直线看着像“真走势”，空库就该空着
        _spark(dr, (inner_x1 + 12, top_y + top_h - 40, inner_x1 + w_spark - 12, top_y + top_h - 12),
               d.get("trend") or [0], CYAN)
    _txt(dr, (inner_x1 + 12, top_y + top_h - 10),
         "来源 · 本机商品库", 7, DIM)

    # ---- 顶排 2~4：三个 KPI
    kx = inner_x1 + w_spark + gap
    kpis = (("近 7 天销量", d.get("sales7", 0), "件", CYAN),
            ("近 7 天销售额", d.get("gmv7", 0), d.get("currency", "RM"), CYAN),
            ("预估佣金", d.get("comm", 0), d.get("currency", "RM"), AMBER))
    for i, (label, val, unit, col) in enumerate(kpis):
        box = (kx, top_y, kx + kpi_w, top_y + top_h)
        _card(dr, box, fill=CARD)
        _txt(dr, (kx + 12, top_y + 8), label, 8, SUB)
        big = _fmt(val) if not isinstance(val, str) else val
        # 数字用 24 号并整体下移到标题之下：26 号 + lm 锚点会把标题顶掉
        _num(dr, (kx + 12, top_y + 40), big, 24, TXT)
        ux = kx + 14 + _num_font(24).getlength(big)
        _txt(dr, (ux, top_y + 44), unit, 8, SUB)
        _txt(dr, (kx + 12, top_y + top_h - 26), "近 7 天 · 按平台口径", 7, DIM)
        _spark(dr, (kx + 12, top_y + top_h - 16, kx + kpi_w - 12, top_y + top_h - 8),
               d.get("trend") or [0], _mix(col, (8, 19, 26), 0.15), width=1)
        kx += kpi_w + gap

    # ---- 顶排 5：右侧氛围卡（火/星云 + 时钟水印）
    fx1 = inner_x2 - w_fire
    _card(dr, (fx1, top_y, inner_x2, top_y + top_h), fill=CARD2)
    _fire(img, (fx1 + 8, top_y + 8, inner_x2 - 8, top_y + top_h - 8))
    _txt(dr, (fx1 + 12, top_y + top_h - 22), "平台动态 · 采集进行中", 8, (255, 226, 195))

    # ---- 中排 1：左侧多行迷你趋势
    lw = int(usable_w * 0.155)
    _card(dr, (inner_x1, mid_y, inner_x1 + lw, mid_y + mid_h), fill=CARD)
    _txt(dr, (inner_x1 + 12, mid_y + 10), "榜单热度", 8, SUB)
    rows_t = d.get("top") or []
    ry = mid_y + 30
    if not rows_t:
        # 空库不摆三行“—”，直接说清楚为什么空
        _txt(dr, (inner_x1 + 12, ry + 8), "暂无榜单", 8, SUB)
        _txt(dr, (inner_x1 + 12, ry + 26), "跑一轮选品", 7, DIM)
        _txt(dr, (inner_x1 + 12, ry + 40), "按销量生成", 7, DIM)
    for i in range(min(3, len(rows_t))):
        col = (CYAN, AMBER, (140, 200, 250))[i % 3]
        if i < len(rows_t):
            nm = str(rows_t[i].get("title") or "—")[:9]
            vl = _fmt(rows_t[i].get("sales"))
        else:
            nm, vl = "—", "—"
        _txt(dr, (inner_x1 + 12, ry), nm, 7, SUB)
        _num(dr, (inner_x1 + lw - 12, ry + 7), vl, 9, TXT, anchor="rm", bold=False)
        _spark(dr, (inner_x1 + 12, ry + 16, inner_x1 + lw - 12, ry + 34),
               (d.get("trend") or [1]) or [1], col, width=1)
        ry += 44

    # ---- 中排 2：中央波面（静态只画坐标轴/图例，波形本体是逐帧动的 Canvas 线）
    wx1 = inner_x1 + lw + gap
    wx2 = inner_x2 - int(usable_w * 0.245) - gap
    _card(dr, (wx1, mid_y, wx2, mid_y + mid_h), fill=(11, 27, 35))
    _txt(dr, (wx1 + 14, mid_y + 10), "区域销量 · 流动分布", 9, TXT, True)
    _txt(dr, (wx2 - 14, mid_y + 11), "实时", 7, SUB, anchor="ra")
    steps = 9
    regs = d.get("regions") or []
    if regs:
        # 刻度按真实最高值取，不再写死 200/150/100/50 这种假量纲
        vmax = max([float(it.get("money") or 0) for it in regs] + [1.0])
        labels = [str((it or {}).get("name") or "—")[:4] for it in regs][:6]
        while len(labels) < steps + 1:
            labels.append("")
        for i in range(steps + 1):
            x = wx1 + 54 + (wx2 - wx1 - 76) * i / steps
            _txt(dr, (x, mid_y + mid_h - 22), labels[i], 6, DIM, anchor="ma")
        for i, frac in enumerate((1.0, 0.75, 0.5, 0.25)):
            y = mid_y + 40 + (mid_h - 80) * i / 3
            _txt(dr, (wx1 + 14, y - 6), _fmt(vmax * frac), 7, DIM)
        _txt(dr, (wx1 + 14, mid_y + 32), d.get("currency", "RM"), 7, DIM)
    else:
        _txt(dr, ((wx1 + wx2) // 2, mid_y + mid_h // 2 - 6), "暂无区域数据", 10, SUB, anchor="ma")
        _txt(dr, ((wx1 + wx2) // 2, mid_y + mid_h // 2 + 12),
             "跑一轮选品后按真实销量填充", 7, DIM, anchor="ma")

    # ---- 中排 3：右侧榜单 + 环形指标
    rx1 = inner_x2 - int(usable_w * 0.245)
    _card(dr, (rx1, mid_y, inner_x2, mid_y + mid_h), fill=CARD)
    _txt(dr, (rx1 + 12, mid_y + 10), "区域 / 类目", 8, SUB)
    items = (d.get("regions") or [])[:4]
    iy = mid_y + 32
    if not items:
        _txt(dr, (rx1 + 12, iy + 6), "暂无类目数据", 8, SUB)
        _txt(dr, (rx1 + 12, iy + 24), "跑一轮选品后自动填充", 7, DIM)
    for i, it in enumerate(items):
        nm = str(it.get("name") or "—")
        vl = _fmt(it.get("money"))
        _txt(dr, (rx1 + 12, iy), "0%d" % (i + 1), 7, DIM)
        _txt(dr, (rx1 + 36, iy), nm[:6], 8, TXT)
        _num(dr, (inner_x2 - 12, iy + 7), vl, 9, CYAN, anchor="rm", bold=False)
        dr.rounded_rectangle((rx1 + 36, iy + 16, inner_x2 - 12, iy + 18),
                             radius=1, fill=(23, 49, 60))
        fill_w = max(4, int((inner_x2 - 12 - (rx1 + 36)) * max(0.06, float(it.get("share") or 0))))
        dr.rounded_rectangle((rx1 + 36, iy + 16, rx1 + 36 + fill_w, iy + 18),
                             radius=1, fill=_mix(CYAN, (23, 49, 60), i * 0.15))
        iy += 32
    gcx, gcy = rx1 + (inner_x2 - rx1) // 2, mid_y + mid_h - 46
    _gauge(dr, gcx, gcy, 20, float(d.get("health") or 0.0))
    _txt(dr, (gcx, gcy - 6), "档案", 7, TXT, anchor="ma")
    _txt(dr, (gcx, gcy + 4), "完整度", 6, DIM, anchor="ma")

    # ---- 底排：5 个统计
    sy = mid_y + mid_h + gap
    stat_h = max(44, inner_y2 - sy - 54)
    sw = (usable_w - gap * 4) / 5
    stats = (("今日新增", _norm(d.get("today", 0)), "条"),
             ("类目数", _norm(len(d.get("cats") or [])), "类"),
             ("采集轮次", _norm(d.get("runs", 0)), "轮"),
             ("在库商品", _norm(d.get("total", 0)), "件"),
             ("档案完整", "%d%%" % int(float(d.get("health") or 0) * 100), ""))
    for i, (label, val, unit) in enumerate(stats):
        x = inner_x1 + i * (sw + gap)
        _card(dr, (x, sy, x + sw, sy + stat_h), fill=CARD)
        _num(dr, (x + 12, sy + stat_h / 2 - 8), val, 18, TXT)
        _txt(dr, (x + 12, sy + stat_h / 2 + 8), label, 7, SUB)
        _txt(dr, (x + sw - 12, sy + 10), unit, 6, DIM, anchor="ra")

    # ---- 底栏：导航 + 迷你走势
    by1 = inner_y2 + 8
    by2 = h - m - 12
    dr.rounded_rectangle((inner_x1, by1, inner_x2, by2), radius=14,
                         fill=(10, 24, 32, 255), outline=(24, 52, 64, 255))
    nav_w = (inner_x2 - inner_x1 - 220) / max(1, len(navs))
    for i, (key, label, icon) in enumerate(navs):
        nx = inner_x1 + nav_w * i + 22
        _icon(dr, (int(nx), int((by1 + by2) / 2)), icon, CYAN)
        _txt(dr, (nx + 16, (by1 + by2) / 2 - 5), label, 8, SUB)

    if d.get("has") is False:
        # 空态：没有走势可画，直接给一句人话，别让字压在波形上
        _txt(dr, (inner_x2 - 16, (by1 + by2) / 2 - 4),
             "本机商品库为空 · 跑一轮选品后这里出真实数据", 7, DIM, anchor="ra")
    else:
        _spark(dr, (inner_x2 - 200, by1 + 10, inner_x2 - 16, by2 - 10),
               d.get("trend") or [0], CYAN)
    return img


# ---------------------------------------------------------------- 组件

def draw(app, w, h):
    """把整屏画到 app.home 画布上；返回 True 表示这套版式接管了首页。"""
    cv = app.home
    plat = getattr(app, "_dash_platform", None) or app._dash_plat_load()
    if plat not in DASH_PLATFORMS_GUARD():
        plat = "选择平台"
    app._dash_platform = plat
    d = app._dash_data(plat)
    # 数据只来自本机商品库：库里没有就显示 0 与空态，不拿样例值撑版面。
    empty = not d.get("has")
    now = time.localtime()
    clock_text = time.strftime("%H:%M:%S", now)
    date_text = time.strftime("%Y-%m-%d", now) + " · 星期" + "一二三四五六日"[now.tm_wday]

    navs = [("sel", "半自动选品", "home"), ("prod", "商品库", "grid"),
            ("profit", "利润测算", "chart"), ("set", "设置", "gear")]

    key = (w, h, plat, d.get("updated"), empty, d.get("total"), d.get("today"),
           round(float(d.get("sales7") or 0), 1), round(float(d.get("gmv7") or 0), 1),
           round(float(d.get("comm") or 0), 2), tuple(x.get("name") for x in (d.get("top") or [])[:3]))

    cache = getattr(app, "_d2_cache", None)
    if cache and cache[0] == key:
        img = cache[1]
    else:
        img = build_static(w, h, d, plat, navs, clock_text, date_text)
        app._d2_cache = (key, img)

    from . import glass
    app._d2_photo = glass.photo(img)
    cv.create_image(0, 0, anchor="nw", image=app._d2_photo, tags="d2bg")

    # ---- 命中区（画布坐标）
    m = 14
    hits = app._home_hits
    inner_x1, inner_x2 = m + 16, w - m - 16
    usable_w = inner_x2 - inner_x1
    px1, py1, px2, py2 = inner_x1, m + 12, inner_x1 + 118, m + 38
    hits.append((px1, py1, px2, py2, app._dash_open_menu))
    inner_y2 = h - m - 66
    by1, by2 = inner_y2 + 8, h - m - 12
    nav_w = (inner_x2 - inner_x1 - 220) / len(navs)
    fns = (app.show_selection, app.show_products, app.show_profit,
           lambda: _open_settings(app))
    for i, fn in enumerate(fns):
        x1 = inner_x1 + nav_w * i
        hits.append((x1, by1, x1 + nav_w, by2, fn))

    # ---- 平台下拉（点开时叠在画布上）
    if getattr(app, "_dash_menu_open", False):
        mx1, my1 = px1, py2 + 4
        for i, name in enumerate(DASH_PLATFORMS_GUARD().keys()):
            y = my1 + i * 30
            cv.create_rectangle(mx1, y, mx1 + 118, y + 28, fill="#0E2029",
                                outline="#22475A", tags="d2menu")
            app._txt(mx1 + 12, y + 8, name, 9, "#CFE6EC", tags="d2menu")
            hits.append((mx1, y, mx1 + 118, y + 28,
                         (lambda p=name: app._dash_set_platform(p))))

    # ---- 中央波面：只有这块逐帧动
    try:
        if getattr(app, "_d2_wave", None) is not None:
            app._d2_wave.stop()
        gap_fn = (lambda: 7 if (activity is None or activity.idle_seconds() < 3.0) else 16)
        app._d2_wave = WaveAnim(app, cv, wave_box(w, h), gap_fn)
        app._d2_wave.start()
    except Exception:
        pass
    app._dash_live = True
    return True


def _open_settings(app):
    try:
        from .settings_ui import open_settings
        open_settings(app)
    except Exception:
        pass


def wave_box(w, h):
    """波形绘制区：跟 build_static 里的中排布局一一对应（改布局要同步改这里）。"""
    m = 14
    inner_x1, inner_x2 = m + 16, w - m - 16
    inner_y1, inner_y2 = m + 46, h - m - 66
    usable_w = inner_x2 - inner_x1
    gap = 10
    top_h = int((inner_y2 - inner_y1) * 0.235)
    mid_h = int((inner_y2 - inner_y1) * 0.475)
    mid_y = inner_y1 + top_h + gap
    lw = int(usable_w * 0.155)
    wx1 = inner_x1 + lw + gap
    wx2 = inner_x2 - int(usable_w * 0.245) - gap
    return (wx1 + 54, mid_y + 42, wx2 - 16, mid_y + mid_h - 30)


def DASH_PLATFORMS_GUARD():
    from .selection_ui import DASH_PLATFORMS
    return DASH_PLATFORMS


# ---------------------------------------------------------------- 波形动画

class WaveAnim:
    """中央波面：N 条等高线按真实时间推相位。

    Tk 侧只改这几十个 line 的 coords，重画范围就在波面框里，144 帧也不贵。
    """

    def __init__(self, app, cv, box, gap_fn):
        self.app = app
        self.cv = cv
        self.box = box
        self.gap_fn = gap_fn
        self.phase = 0.0
        self.last = time.monotonic()
        self.lines = []
        self.job = None
        self._build()

    def _build(self):
        x1, y1, x2, y2 = self.box
        n = 22
        for i in range(n):
            k = i / max(1, n - 1)
            col = _mix((18, 76, 88), (70, 235, 220), k ** 1.6)
            self.lines.append((k, "#%02X%02X%02X" % col,
                               self.cv.create_line(0, 0, 1, 1, fill="#%02X%02X%02X" % col,
                                                   width=(1 if k < 0.5 else 2), smooth=True)))

    def start(self):
        self.last = time.monotonic()
        self._tick()
        self.job = self.app.after(7, self._tick)
        self.app._dash_anim_job = self.job

    def start_on(self, app):
        self.start()

    def stop(self):
        if self.job:
            try:
                self.app.after_cancel(self.job)
            except Exception:
                pass
        self.job = None

    def _tick(self):
        self.job = None
        try:
            now = time.monotonic()
            dt = min(0.1, max(0.0, now - self.last))
            self.last = now
            self.phase += dt * 1.35
            x1, y1, x2, y2 = self.box
            W = x2 - x1
            H = y2 - y1
            steps = 46
            pts_cache = []
            for idx, (k, col, item) in enumerate(self.lines):
                depth = 1.0 - k * 0.92
                amp = H * (0.10 + 0.16 * depth)
                base = y1 + H * (0.70 - 0.30 * k)
                pts = []
                for s in range(steps + 1):
                    u = s / steps
                    x = x1 + W * u
                    env = math.sin(math.pi * min(1.0, u * 1.06)) ** 0.65
                    y = (base
                         - amp * env * (0.55 * math.sin(u * 7.2 + self.phase * (1.0 + k * 0.35) + k * 0.9)
                                        + 0.33 * math.sin(u * 13.7 - self.phase * 1.6 + k * 2.1)
                                        + 0.20 * math.sin(u * 3.1 + self.phase * 0.8)))
                    pts.extend((x, y))
                self.cv.coords(item, *pts)
        except Exception:
            return
        gap = self.gap_fn()
        # 人在看就给满帧（6ms≈144fps），手离开键鼠 2.5 秒后自己退到 60 帧；
        # 再碰一下立刻回满，中间不会出现"动画变慢"的错觉。
        try:
            from .pace import interval_ms
            gap = max(gap, interval_ms(7))
        except Exception:
            pass
        self.job = self.app.after(max(6, int(gap)), self._tick)
        self.app._dash_anim_job = self.job
