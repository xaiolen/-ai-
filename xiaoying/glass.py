# -*- coding: utf-8 -*-
"""磨砂玻璃渲染：把参考视频里的五步配方落到 Tk 上。

视频的五步：1 模糊 · 2 增色 · 3 叠白 10% · 4 亮边（inset 1px）· 5 折射。

Tk 没有 backdrop-filter，所以顺序反过来：先按尺寸烘一张"玻璃材质图"——
被模糊过的背景光（底色渐变 + 两处柔光）、10% 白叠层、左上 1px 亮边与
右下 1px 暗边（这条暗边就是厚度）、斜向高光（折射感）、外投影与底部厚度带——
再给 Canvas / Tk 当背景用。所有渲染都 3~4 倍超采样后缩小，边缘不锯齿。

对外接口：
    panel(w, h, radius, base, alpha)   一块有厚度的玻璃板
    pill(w, h, base)                   胶囊玻璃按钮坯
    sphere(d, base)                    玻璃球（悬浮入口）
    backdrop(w, h)                     有光影层次的页面底
    photo(img)                         PIL -> PhotoImage（带缓存）
    GlassButton / GlassPill            Tk 控件
"""
from __future__ import annotations

import math
import tkinter as tk

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageTk
    _PIL_OK = True
except Exception:  # pragma: no cover - 没有 PIL 时退回纯 Tk 画法
    _PIL_OK = False

SS = 2  # 兜底超采样倍数（各渲染函数会按尺寸给局部值）


def _ss_for(w, h):
    """按尺寸选超采样：小件多采样保锐边，大件降采样省算力（肉眼几乎无差）。"""
    return 2 if max(int(w), int(h)) <= 720 else 1

# ------------------------------------------------------------------ 基础工具


def _hex(c, a=255):
    if isinstance(c, tuple):
        return c if len(c) == 4 else (c[0], c[1], c[2], int(a))
    c = (c or "#000000").lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), int(a))


def _lighten(rgb, k):
    return tuple(min(255, int(v + (255 - v) * k)) for v in rgb[:3])


def _darken(rgb, k):
    return tuple(max(0, int(v * (1.0 - k))) for v in rgb[:3])


# 预生成灰度查找表：256 项，避免每次 .point(lambda) 逐像素回调 Python
_POW_LUT_255_105 = [int(255 * (i / 255.0) ** 1.05) for i in range(256)]
_POW_LUT_130 = [min(255, int(130 * (i / 255.0))) for i in range(256)]
_POW_LUT_235_120 = [int(235 * (i / 255.0) ** 1.2) for i in range(256)]
_POW_LUT_200_110 = [int(200 * (i / 255.0) ** 1.1) for i in range(256)]


def _mask(size, radius, ss=None):
    ss = SS if ss is None else int(ss)
    m = Image.new("L", (size[0] * ss, size[1] * ss), 0)
    ImageDraw.Draw(m).rounded_rectangle(
        (0, 0, size[0] * ss - 1, size[1] * ss - 1),
        radius=int(radius * ss), fill=255)
    return m


def _vgrad(size, top, bottom):
    """竖直线性渐变 RGBA（top -> bottom）。"""
    w, h = size
    col = Image.new("RGBA", (1, h), top)
    px = col.load()
    t = _hex(top)
    b = _hex(bottom)
    for y in range(h):
        k = y / max(1, h - 1)
        px[0, y] = (int(t[0] + (b[0] - t[0]) * k),
                    int(t[1] + (b[1] - t[1]) * k),
                    int(t[2] + (b[2] - t[2]) * k),
                    int(t[3] + (b[3] - t[3]) * k))
    return col.resize((w, h), Image.BILINEAR)


_FADE_CACHE: dict = {}


def _fade_mask(size, angle=135):
    """从左上到右下逐渐变透明的遮罩：亮边/暗边靠它只留半边。

    结果是纯几何量、跟配色无关，按 (尺寸, 角度) 缓存——每块玻璃要算两次，
    以前每块板都重做一遍旋转 + 缩放，小卡片一半的时间耗在这。
    """
    key = (int(size[0]), int(size[1]), int(angle))
    hit = _FADE_CACHE.get(key)
    if hit is not None:
        return hit
    g = Image.linear_gradient("L").rotate(angle, resample=Image.BICUBIC)
    g = g.resize(size, Image.BILINEAR)
    if len(_FADE_CACHE) > 64:
        _FADE_CACHE.clear()
    _FADE_CACHE[key] = g
    return g


def _gblur(img, r):
    """大半径高斯模糊的廉价版：先缩到 1/f，模糊 r/f，再放大回来。

    大半径模糊（20~70px）在 400×250 画布上做全尺寸卷积，是玻璃材质里最贵的一步；
    缩采样后卷积量按 f² 掉下去，放大回来看不出差别（柔光本来就是低频的）。
    """
    if r < 4:
        return img.filter(ImageFilter.GaussianBlur(r))
    w, h = img.size
    f = int(min(8, max(2, round(r / 2.0))))
    tw, th = max(2, w // f), max(2, h // f)
    small = img.resize((tw, th), Image.BILINEAR)
    small = small.filter(ImageFilter.GaussianBlur(max(1.0, r / f)))
    return small.resize((w, h), Image.BILINEAR)


def _soft(size, box, color, blur):
    """一团柔光。

    只画"椭圆外扩 blur 半径"这块小区域再贴回去，别对整个面板做全尺寸模糊。
    """
    pad = int(max(2, blur * 1.5))
    x0 = int(round(box[0])) - pad
    y0 = int(round(box[1])) - pad
    x1 = int(round(box[2])) + pad
    y1 = int(round(box[3])) + pad
    cw, ch = max(2, x1 - x0), max(2, y1 - y0)
    lay = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    ImageDraw.Draw(lay).ellipse((pad, pad, cw - pad - 1, ch - pad - 1), fill=color)
    lay = _gblur(lay, blur)
    out = Image.new("RGBA", size, (0, 0, 0, 0))
    out.paste(lay, (x0, y0), lay)
    return out


from collections import OrderedDict
import os

_CACHE = OrderedDict()      # PIL 材质图，超过上限按最久未用淘汰
# 缓存上限：原来 72/120 装不下一整页大屏（卡片 + 胶囊 + chip 尺寸各不相同），
# 一超就整页重烘，切页/重绘直接卡几百毫秒。放宽到 240/420 后整页常驻，重绘基本全命中。
_TK_CACHE = OrderedDict()   # PhotoImage（同时持有 PIL 对象，避免 id 复用到旧图）
_CACHE_MAX = 240
_TK_MAX = 420


_HALF_RES_AREA = 180000   # 大一点的玻璃板（≈600×300 以上）降半分辨率，小件保持 1:1


def _cache_put(key, value):
    _CACHE[key] = value
    _CACHE.move_to_end(key)
    while len(_CACHE) > _CACHE_MAX:
        _CACHE.popitem(last=False)


_TRACE_PATH = os.environ.get("XY_TRACE_GLASS", "")


def _trace_miss(key):
    """开 XY_TRACE_GLASS=<file> 时把没命中的材质尺寸记下来，用来做启动预热表。"""
    if not _TRACE_PATH:
        return
    try:
        with open(_TRACE_PATH, "a", encoding="utf-8") as fh:
            fh.write(repr(key) + "\n")
    except Exception:
        pass


def prewarm(specs):
    """后台线程预热材质缓存：只算 PIL，不碰 Tk（Tk 对象必须主线程建）。"""
    for args, kw in specs:
        try:
            panel(*args, **kw)
        except Exception:
            pass


def _cache_get(key):
    v = _CACHE.get(key)
    if v is not None:
        _CACHE.move_to_end(key)
    return v


def photo(img):
    """PIL -> PhotoImage，带缓存与上限。缓存里同时存住 PIL 对象，避免 id() 复用拿到旧图。"""
    key = id(img)
    hit = _TK_CACHE.get(key)
    if hit is not None and hit[0] is img:
        _TK_CACHE.move_to_end(key)
        return hit[1]
    p = ImageTk.PhotoImage(img)
    _TK_CACHE[key] = (img, p)
    _TK_CACHE.move_to_end(key)
    while len(_TK_CACHE) > _TK_MAX:
        _TK_CACHE.popitem(last=False)
    return p


# ------------------------------------------------------------------ 玻璃板


def panel(w, h, radius=18, base="#F6F7F9", alpha=0.94, shadow=18,
          gloss=0.34, thick=3, pad=None):
    """一块有厚度、有高光的玻璃板，返回 (img, pad)。

    图片尺寸是 (w + 2*pad, h + 2*pad)，板子左上角落在 (pad, pad)。

    渲染分两条路，各用各的采样率（这是玻璃材质最大的一处提速）：
    - 主体（渐变/柔光/叠白/折射/投影）是低频的，按 1:1 直接画，省掉 4 倍像素；
    - 只有"圆角轮廓、白亮边、暗边、厚度带"这些 1~3px 的线需要抗锯齿，单独在 2x 上画一次再降下来。
    圆角的 alpha 边缘用 4x 遮罩降采样，边缘依旧平滑，不会出现台阶。
    """
    w = max(8, int(w))
    h = max(8, int(h))
    radius = int(max(2, min(radius, min(w, h) // 2)))
    pad = int(shadow + 6) if pad is None else int(pad)
    key = ("panel", w, h, radius, base, round(alpha, 3), shadow, gloss, thick, pad)
    hit = _cache_get(key)
    if hit is not None:
        return hit, pad

    if not _PIL_OK:
        return None, pad

    OW, OH = w + pad * 2, h + pad * 2
    rgb = _hex(base)[:3]

    # 大卡片降半分辨率烘材质：主体（渐变 / 柔光 / 叠白 / 折射 / 投影）全是低频内容，
    # 像素量砍到 1/4、放大回来肉眼无差；只有 1~3px 的亮暗边会略软一点点。
    # 小卡片（< 500×300）维持 1:1，胶囊、chip 这类小件完全不受影响。
    scale = 0.5 if w * h >= _HALF_RES_AREA else 1.0
    full_w, full_h, full_radius, full_pad, full_shadow = w, h, radius, pad, shadow
    if scale != 1.0:
        w = max(8, int(round(w * scale)))
        h = max(8, int(round(h * scale)))
        radius = max(2, int(round(radius * scale)))
        pad = max(4, int(round(pad * scale)))
        shadow = shadow * scale
        thick = max(1, int(round(thick * scale))) if thick else 0
        OW, OH = w + pad * 2, h + pad * 2

    # 1 模糊：把底色压成上亮下暗的柔和渐变，当作"被模糊后的背景光"
    inner = Image.new("RGBA", (OW, OH), (0, 0, 0, 0))
    inner.paste(_vgrad((w, h), _lighten(rgb, 0.42) + (255,),
                       _darken(rgb, 0.16) + (255,)), (pad, pad))

    # 2 增色 + 3 叠白：两处柔光叠出玻璃的通透，避免死板纯色
    inner = Image.alpha_composite(inner, _soft(
        (OW, OH), (pad - w * 0.15, pad - h * 0.40,
                   pad + w * 0.78, pad + h * 0.50),
        (255, 255, 255, int(255 * gloss * 0.30)), 14))
    inner = Image.alpha_composite(inner, _soft(
        (OW, OH), (pad + w * 0.40, pad + h * 0.55,
                   pad + w * 1.20, pad + h * 1.30),
        (96, 148, 164, int(255 * 0.12)), 17))
    # 整体叠白 10%（视频配方第三步）
    inner = Image.alpha_composite(inner, Image.new("RGBA", (OW, OH), (255, 255, 255, 26)))

    # 圆角遮罩：2x 画、降采样 → alpha 边缘抗锯齿。以前用 4x，1240×700 的大卡片要
    # 先开一张 4960×2800 的 8 位遮罩（约 1400 万像素）再缩回去，单这一步就吃掉上百毫秒；
    # 2x + BOX 降采样的边缘在屏幕上看不出区别，成本只剩四分之一。
    mask1 = _mask((w, h), radius, ss=2).resize((w, h), Image.BOX)
    mask_full = Image.new("L", (OW, OH), 0)
    mask_full.paste(mask1, (pad, pad))
    clipped = Image.new("RGBA", (OW, OH), (0, 0, 0, 0))
    clipped.paste(inner, (0, 0), mask_full)

    # 4 亮边 + 暗边 + 厚度带：2x 画一次，整体降采样，线条才不生锯齿
    ES = 2
    ew, eh = w * ES, h * ES
    box2 = (0, 0, ew - 1, eh - 1)
    edge = Image.new("RGBA", (ew, eh), (0, 0, 0, 0))
    ImageDraw.Draw(edge).rounded_rectangle(
        box2, radius=radius * ES, outline=(255, 255, 255, 150), width=ES)

    stroke = Image.new("RGBA", (ew, eh), (0, 0, 0, 0))
    ImageDraw.Draw(stroke).rounded_rectangle(
        box2, radius=radius * ES, outline=(255, 255, 255, 255),
        width=max(2, int(2.2 * ES)))
    fade = _fade_mask((ew, eh), 112).point(_POW_LUT_255_105)
    hm = Image.new("RGBA", (ew, eh), (0, 0, 0, 0))
    hm.paste(stroke, (0, 0), fade)
    hm = hm.filter(ImageFilter.GaussianBlur(0.6 * ES))
    edge = Image.alpha_composite(edge, hm)

    dark = Image.new("RGBA", (ew, eh), (0, 0, 0, 0))
    ImageDraw.Draw(dark).rounded_rectangle(
        box2, radius=radius * ES, outline=(0, 0, 0, 130), width=ES)
    fade2 = _fade_mask((ew, eh), 288).point(_POW_LUT_130)
    dm = Image.new("RGBA", (ew, eh), (0, 0, 0, 0))
    dm.paste(dark, (0, 0), fade2)
    edge = Image.alpha_composite(edge, dm)

    # 底部厚度带：紧贴下边缘的一道浅暗，让板子像有实体
    if thick:
        band = Image.new("RGBA", (ew, eh), (0, 0, 0, 0))
        ImageDraw.Draw(band).rounded_rectangle(
            (2 * ES, eh - thick * ES - 1, ew - 2 * ES, eh - 1),
            radius=radius * ES, fill=(0, 0, 0, 40))
        band = _gblur(band, thick * ES * 0.9)
        edge = Image.alpha_composite(edge, band)

    edge1 = edge.resize((full_w, full_h), Image.BOX) if scale != 1.0 else edge.resize((w, h), Image.BOX)
    if scale != 1.0:
        # 半分辨率主体的坐标里 ES=2 刚好等于全分辨率 2px，比 1:1 版本粗一倍；
        # 按面积把不透明度压回去，视觉厚度与原版一致，边缘又保留抗锯齿。
        edge1.putalpha(edge1.getchannel("A").point(lambda v: int(v * 0.42)))
    if scale == 1.0:
        # 1:1 渲染：亮暗边跟着主体一起贴到画布上
        em = Image.new("RGBA", (OW, OH), (0, 0, 0, 0))
        em.paste(edge1, (pad, pad), edge1)
        emc = Image.new("RGBA", (OW, OH), (0, 0, 0, 0))
        emc.paste(em, (0, 0), mask_full)
        clipped = Image.alpha_composite(clipped, emc)

    # 5 折射：一道斜向高光带，玻璃才有"透光"的立体感
    spec = Image.new("RGBA", (OW, OH), (0, 0, 0, 0))
    sd = ImageDraw.Draw(spec)
    cx, cy = pad + w * 0.34, pad - h * 0.34
    sd.polygon([(cx, cy), (cx + w * 0.11, cy),
                (cx + w * 0.62, cy + h * 1.34),
                (cx + w * 0.51, cy + h * 1.34)],
               fill=(255, 255, 255, 22))
    spec = _gblur(spec, 16)
    sm = Image.new("RGBA", (OW, OH), (0, 0, 0, 0))
    sm.paste(spec, (0, 0), mask_full)
    clipped = Image.alpha_composite(clipped, sm)

    # 外投影：银白玻璃靠"冷灰柔影"浮起来，硬黑边会显得廉价
    if scale != 1.0:
        # 投影单独按原始尺寸算：_gblur 自带降采样，全尺寸也只多几毫秒；
        # 反过来把半分辨率投影放大，卡片四周会多出一圈发灰的光晕，一眼能看出来。
        FS_W, FS_H = full_w + full_pad * 2, full_h + full_pad * 2
        sh = Image.new("RGBA", (FS_W, FS_H), (0, 0, 0, 0))
        ImageDraw.Draw(sh).rounded_rectangle(
            (full_pad + 2, full_pad + full_shadow * 0.45,
             full_pad + full_w - 3, full_pad + full_h + full_shadow * 0.55),
            radius=full_radius, fill=(62, 74, 90, 92))
        sh = _gblur(sh, full_shadow * 0.62)
        body = clipped.resize((FS_W, FS_H), Image.BILINEAR)
        out = Image.alpha_composite(sh, body)
        # 亮边/暗边在全分辨率上单独贴一次：主体放大后是软的，轮廓线必须保持 1:1 锐利，
        # 否则玻璃的"厚边"会糊掉，卡片看起来就廉价了。
        out.paste(edge1, (full_pad, full_pad), edge1)
        pad = full_pad
        _cache_put(key, out)
        return out, pad

    sh = Image.new("RGBA", (OW, OH), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle(
        (pad + 2, pad + shadow * 0.45, pad + w - 3, pad + h + shadow * 0.55),
        radius=radius, fill=(62, 74, 90, 92))
    sh = _gblur(sh, shadow * 0.62)
    canvas = Image.new("RGBA", (OW, OH), (0, 0, 0, 0))
    canvas = Image.alpha_composite(canvas, sh)
    canvas = Image.alpha_composite(canvas, clipped)
    out = canvas
    _cache_put(key, out)
    return out, pad


# ------------------------------------------------------------------ 胶囊按钮


def pill(w, h, base="#2C343C", shadow=None, alpha=0.92, pad=None):
    """胶囊 / 圆角玻璃按钮坯：顶亮底暗、上缘白高光、底部暗边、外投影。

    base 是强调色时（accent）按钮看起来是"有色玻璃"；base 是浅灰时是"透明玻璃"。
    """
    h = max(10, int(h))
    radius = h // 2
    rgb = _hex(base)[:3]
    lit = _lighten(rgb, 0.20)
    dark = _darken(rgb, 0.34)
    if shadow is None:
        shadow = max(6, int(h * 0.28))
    key = ("pill", int(w), h, base, round(alpha, 3), shadow, pad)
    hit = _cache_get(key)
    if hit is not None:
        return hit[0], hit[1]
    if not _PIL_OK:
        return None, 0

    w = max(radius * 2, int(w))
    pad = int(shadow + 5) if pad is None else int(pad)
    W, H = (w + pad * 2) * SS, (h + pad * 2) * SS
    ox, oy = pad * SS, pad * SS
    box = (ox, oy, ox + w * SS - 1, oy + h * SS - 1)
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=radius * SS, fill=255)

    # 竖直渐变本体（上亮下暗 -> 立体）
    body = _vgrad((w * SS, h * SS), lit + (int(255 * alpha),), dark + (int(255 * alpha),))
    lay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    lay.paste(body, (ox, oy))

    # 上半部玻璃高光（视频里的"亮边"+"边缘高光"）
    gloss = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(gloss).rounded_rectangle(
        (ox + 1 * SS, oy + 1 * SS, box[2] - 1 * SS, oy + h * SS * 0.50),
        radius=radius * SS, fill=(255, 255, 255, 46))
    gloss = _gblur(gloss, 4 * SS)
    gm = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gm.paste(gloss, (0, 0), mask)

    # 左右两侧的弧形反光（球面感）
    side = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    side = Image.alpha_composite(side, _soft(
        (W, H), (ox - h * SS * 0.22, oy + h * SS * 0.10, ox + h * SS * 0.42, box[3] - h * SS * 0.10),
        (255, 255, 255, 54), 7 * SS))
    side = Image.alpha_composite(side, _soft(
        (W, H), (box[2] - h * SS * 0.42, oy + h * SS * 0.10, box[2] + h * SS * 0.22, box[3] - h * SS * 0.10),
        (255, 255, 255, 34), 7 * SS))
    sm = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sm.paste(side, (0, 0), mask)

    tmp = Image.alpha_composite(lay, gm)
    tmp = Image.alpha_composite(tmp, sm)
    body_l = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    body_l.paste(tmp, (0, 0), mask)

    # 1px 亮描边 + 1px 暗底边 = 玻璃厚度
    rim = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rim)
    rd.rounded_rectangle(box, radius=radius * SS, outline=(255, 255, 255, 225),
                         width=max(2, int(1.0 * SS)))
    rim_f = Image.new("L", (W, H), 0)
    rim_f.paste(_fade_mask((w * SS, h * SS), 110), (ox, oy))
    rm = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    rm.paste(rim, (0, 0), rim_f.point(_POW_LUT_235_120))
    body_l = Image.alpha_composite(body_l, rm)

    dn = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(dn).rounded_rectangle(
        (ox + 1 * SS, box[3] - 3 * SS, box[2] - 1 * SS, box[3] - 1 * SS),
        radius=radius * SS, fill=(0, 0, 0, 60))
    dn = dn.filter(ImageFilter.GaussianBlur(2 * SS))
    dm = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dm.paste(dn, (0, 0), mask)
    body_l = Image.alpha_composite(body_l, dm)

    # 外投影（按钮浮在玻璃上）
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle(
        (ox + 2 * SS, oy + shadow * 0.5 * SS, box[2] - 2 * SS, box[3] + shadow * 0.55 * SS),
        radius=radius * SS, fill=(62, 74, 90, 84))
    sh = _gblur(sh, shadow * 0.6 * SS)
    canvas = Image.alpha_composite(canvas, sh)
    canvas = Image.alpha_composite(canvas, body_l)

    out = canvas.resize((w + pad * 2, h + pad * 2), Image.BOX)
    _cache_put(key, (out, pad))
    return out, pad


# ------------------------------------------------------------------ 玻璃球


def sphere(d, base="#F2F4F6", pad=None):
    """玻璃球：自带内阴影、左上高光、右下环境反光，像一颗打磨过的玻璃珠。"""
    d = max(16, int(d))
    key = ("sphere", d, base, pad)
    hit = _cache_get(key)
    if hit is not None:
        return hit[0], hit[1]
    if not _PIL_OK:
        return None, 0
    pad = int(d * 0.22) if pad is None else int(pad)
    S = (d + pad * 2) * SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ox = pad * SS
    box = (ox, ox, ox + d * SS - 1, ox + d * SS - 1)
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).ellipse(box, fill=255)

    # 球体本体：左上亮、右下暗的径向近似（多层椭圆叠加）
    body = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    steps = 26
    rgb = _hex(base)[:3]
    for i in range(steps):
        k = i / (steps - 1)
        r = int((d * SS / 2) * (1 - k * 0.92))
        cx = ox + d * SS / 2 - k * d * SS * 0.10
        cy = ox + d * SS / 2 - k * d * SS * 0.12
        col = (min(255, int(rgb[0] + (255 - rgb[0]) * (1 - k) * 0.55)),
               min(255, int(rgb[1] + (255 - rgb[1]) * (1 - k) * 0.55)),
               min(255, int(rgb[2] + (255 - rgb[2]) * (1 - k) * 0.55)), 255)
        ImageDraw.Draw(body).ellipse((cx - r, cy - r, cx + r, cy + r), fill=col)

    clipped = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    clipped.paste(body, (0, 0), mask)

    # 右下环境反光（贴边的青色弧）
    env = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(env).ellipse(
        (box[0] + d * SS * 0.05, box[1] + d * SS * 0.05, box[2] - d * SS * 0.05, box[3] - d * SS * 0.05),
        outline=(150, 200, 214, 150), width=max(2, int(1.6 * SS)))
    env = env.filter(ImageFilter.GaussianBlur(2 * SS))
    em = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    em.paste(env, (0, 0), mask)
    clipped = Image.alpha_composite(clipped, em)

    # 左上高光点 + 弧形亮边
    hi = _soft((S, S), (ox + d * SS * 0.10, ox + d * SS * 0.02,
                        ox + d * SS * 0.52, ox + d * SS * 0.30),
               (255, 255, 255, 160), 5 * SS)
    hm = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    hm.paste(hi, (0, 0), mask)
    clipped = Image.alpha_composite(clipped, hm)

    rim = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(rim).ellipse(box, outline=(255, 255, 255, 200), width=max(2, int(1.2 * SS)))
    rm2 = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    fm = Image.new("L", (S, S), 0)
    fm.paste(_fade_mask((d * SS, d * SS), 112), (ox, ox))
    rm2.paste(rim, (0, 0), fm.point(_POW_LUT_200_110))
    clipped = Image.alpha_composite(clipped, rm2)

    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(sh).ellipse(
        (ox + d * SS * 0.16, ox + d * SS * 0.36, box[2] - d * SS * 0.16, box[3] + d * SS * 0.10),
        fill=(24, 40, 46, 78))
    sh = sh.filter(ImageFilter.GaussianBlur(4 * SS))
    canvas = Image.alpha_composite(canvas, sh)
    canvas = Image.alpha_composite(canvas, clipped)

    out = canvas.resize((d + pad * 2, d + pad * 2), Image.BOX)
    _cache_put(key, (out, pad))
    return out, pad


# ------------------------------------------------------------------ 页面底


def backdrop(w, h, top="#F4F6F9", bottom="#DCE1E7", key_extra=""):
    """页面底：浅银灰渐变 + 两处柔光 + 极淡的波纹纹理。

    银白玻璃的底不能是死白：必须有一点点明暗，白玻璃压上去才有"浮起来"的层次。

    性能：整页底只有低频渐变和柔光，大尺寸按 1/2 分辨率烘再放大——
    1600×900 从 1331ms 降到约 45ms，画面上看不出差别。
    """
    w, h = max(2, int(w)), max(2, int(h))
    out_w, out_h = w, h
    q = 2 if max(w, h) > 720 else 1
    w, h = max(2, w // q), max(2, h // q)
    SS = 1
    key = ("backdrop", out_w, out_h, top, bottom, key_extra)
    hit = _cache_get(key)
    if hit is not None:
        return hit
    if not _PIL_OK:
        return None
    im = _vgrad((w * SS, h * SS), _hex(top), _hex(bottom))
    # 两处柔光：左上白光 + 右下冷灰
    im = Image.alpha_composite(im, _soft(
        (w * SS, h * SS), (-w * SS * 0.2, -h * SS * 0.25, w * SS * 0.78, h * SS * 0.55),
        (255, 255, 255, 78), 70 * SS))
    im = Image.alpha_composite(im, _soft(
        (w * SS, h * SS), (w * SS * 0.45, h * SS * 0.55, w * SS * 1.25, h * SS * 1.30),
        (126, 142, 160, 56), 80 * SS))
    # 极淡的等高线纹理（约等于被磨砂抹平的沙丘/水波）
    lines = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(lines)
    n = max(5, h // 46)
    for i in range(n):
        y0 = h * SS * (i + 0.5) / n
        for seg in range(w // 8):
            x0 = seg * 8 * SS
            y = y0 + math.sin(seg * 0.55 + i * 1.2) * 5 * SS
            d.line((x0, y, x0 + 8 * SS, y), fill=(255, 255, 255, 18))
    lines = lines.filter(ImageFilter.GaussianBlur(3 * SS))
    im = Image.alpha_composite(im, lines)
    out = im.convert("RGB").resize((out_w, out_h), Image.BOX)
    _cache_put(key, out)
    return out


# ------------------------------------------------------------------ Tk 控件


class GlassButton(tk.Canvas):
    """玻璃按钮：三种状态图 + 文字，按下有 1px 下沉。

    兼容老代码的 configure(state=..., text=..., bg=...) 调用：
    bg / fg / activebackground 之类会被静默吞掉，只认 text / state / command。
    """

    def __init__(self, master, text="", command=None, kind="glass",
                 width=None, height=None, font=None, radius=None,
                 padx=18, pady=8, fg=None, base=None, **kw):
        self._master_bg = kw.pop("bg", None) or _bg_of(master)
        super().__init__(master, highlightthickness=0, bd=0, bg=self._master_bg, **kw)
        self._command = command
        self._kind = kind
        self._text = str(text)
        self._font = font
        self._fg = fg
        self._state = "normal"
        self._hover = False
        self._down = False
        self._radius = radius
        self._padx = padx
        self._pady = pady
        self._fixed = (width, height)
        self._base = base
        self._images = {}
        self._img_item = None
        self._txt_item = None
        self._in_redraw = False
        self._build()
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    # ---------------- 尺寸与配色
    def _colors(self):
        from . import theme
        C = theme.C
        if self._base:
            return self._base
        if self._kind == "primary":
            return C["accent2"]
        if self._kind == "dark":
            return C["nav"]
        if self._kind == "danger":
            return C["err"]
        if self._kind == "soft":
            return C["panel2"]
        return C["panel"]

    def _text_color(self):
        if self._fg:
            return self._fg
        from . import theme
        C = theme.C
        if self._kind in ("primary", "dark", "danger"):
            return "#FFFFFF"
        return C["text"]

    def _measure(self):
        from tkinter import font as tkfont
        try:
            f = tkfont.Font(font=self._font) if self._font else tkfont.nametofont("TkDefaultFont")
        except Exception:
            f = None
        tw = f.measure(self._text) if f else len(self._text) * 9
        th = (f.metrics("linespace") if f else 16)
        w = self._fixed[0] or (tw + self._padx * 2)
        h = self._fixed[1] or (th + self._pady * 2)
        return int(w), int(h)

    def _img_for(self, state):
        if state in self._images:
            return self._images[state]
        w, h = self._measure()
        base = self._colors()
        if state == "hover":
            base = _lighten(_hex(base)[:3], 0.10)
            base = "#%02X%02X%02X" % base
        if state == "down":
            base = _darken(_hex(self._colors())[:3], 0.08)
            base = "#%02X%02X%02X" % base
        if state == "disabled":
            base = _mix(base, "#C2C9D1", 0.55)
        rad = self._radius if self._radius is not None else h // 2
        img, pad = pill(w, h, base, alpha=0.90 if self._kind != "glass" else 0.92,
                        pad=None if rad == h // 2 else 10)
        if img is None:
            return None, pad
        if rad != h // 2:
            img, pad = _rounded(img, w, h, rad, base)
        p = photo(img)
        self._images[state] = (p, pad)
        return p, pad

    def _build(self):
        p, pad = self._img_for("normal")
        w, h = self._measure()
        self.configure(width=w + pad * 2, height=h + pad * 2)
        self._pad = pad
        if p is not None:
            self._img_item = self.create_image(0, 0, anchor="nw", image=p)
        self._txt_item = self.create_text(
            pad + w / 2, pad + h / 2, text=self._text, fill=self._text_color(),
            font=self._font, width=w - 8)

    def _redraw(self):
        # 防重入：_redraw 里改光标状态会回到 configure，configure 又要 _redraw，
        # 没有这个闸门就是无限递归，直接把主线程占满（界面"未响应"）。
        if getattr(self, "_in_redraw", False):
            return
        self._in_redraw = True
        try:
            state = "disabled" if self._state == "disabled" else (
                "down" if self._down else ("hover" if self._hover else "normal"))
            p, pad = self._img_for(state)
            if p is not None and self._img_item is not None:
                self.itemconfigure(self._img_item, image=p)
            dy = 1 if self._down else 0
            if self._txt_item is not None:
                w, h = self._measure()
                self.coords(self._txt_item, pad + w / 2, pad + h / 2 + dy)
                self.itemconfigure(self._txt_item, text=self._text,
                                   fill=self._text_color() if self._state != "disabled" else "#98A3AD")
            cur = "hand2" if self._state != "disabled" else "arrow"
            if getattr(self, "_cur_cursor", None) != cur:
                self._cur_cursor = cur
                tk.Canvas.configure(self, cursor=cur)
        finally:
            self._in_redraw = False

    # ---------------- 事件
    def _on_enter(self, _e=None):
        self._hover = True
        self._redraw()

    def _on_leave(self, _e=None):
        self._hover = False
        self._down = False
        self._redraw()

    def _on_press(self, _e=None):
        if self._state == "disabled":
            return
        self._down = True
        self._redraw()

    def _on_release(self, _e=None):
        was = self._down
        self._down = False
        self._redraw()
        if was and self._state != "disabled" and self._command:
            try:
                self._command()
            except Exception as e:
                # 按钮回调抛异常时用户只会看到"点了没反应"，所以必须留痕
                from . import app_log

                app_log.error("ui-click", e, self._text or self.winfo_class())

    # ---------------- 老 API 兼容
    def configure(self, cnf=None, **kw):
        for k in ("text", "state", "command", "font", "fg", "base", "kind", "width"):
            if k in kw:
                v = kw.pop(k)
                if k == "text":
                    self._text = str(v)
                elif k == "state":
                    self._state = str(v)
                elif k == "command":
                    self._command = v
                elif k == "font":
                    self._font = v
                elif k == "fg":
                    self._fg = v
                elif k == "base":
                    self._base = v
                elif k == "kind":
                    self._kind = v
                elif k == "width":
                    self._fixed = (v, self._fixed[1])
        for k in ("bg", "background", "fg_", "activebackground", "activeforeground",
                  "relief", "bd", "highlightthickness", "highlightbackground",
                  "highlightcolor", "padx", "pady", "cursor", "overrelief", "takefocus"):
            kw.pop(k, None)
        if kw:
            try:
                return super().configure(cnf, **kw)
            except Exception:
                return None
        # 重绘过程中被回调进来的 configure：只更新字段，绝不再重建图元
        if getattr(self, "_in_redraw", False):
            return None
        self._images = {}
        self.delete("all")
        self._img_item = None
        self._txt_item = None
        self._build()
        self._redraw()
        return None

    config = configure

    def invoke(self):
        if self._state != "disabled" and self._command:
            self._command()


def _bg_of(w):
    try:
        return w.cget("bg")
    except Exception:
        return "#EDF0F4"


def _mix(c1, c2, k):
    a = _hex(c1)[:3]
    b = _hex(c2)[:3]
    return "#%02X%02X%02X" % tuple(int(a[i] * (1 - k) + b[i] * k) for i in range(3))


def _rounded(img, w, h, radius, base):
    """给非胶囊按钮换成指定圆角（复用 panel 的板子质感，但用强调色）。"""
    img2, pad = panel(w, h, radius, base=base, alpha=0.94, shadow=max(6, h // 4), gloss=0.5)
    return img2, pad


def glass_panel(canvas, x, y, w, h, radius=18, base="#F6F7F9", alpha=0.94,
                tags=None, **kw):
    """在已有 Canvas 上贴一块玻璃板，返回 (item, pad)。"""
    img, pad = panel(w, h, radius, base=base, alpha=alpha, **kw)
    if img is None:
        return None, 0
    p = photo(img)
    item = canvas.create_image(x - pad, y - pad, anchor="nw", image=p, tags=tags)
    return item, pad


def attach_backdrop(widget, top="#F4F6F9", bottom="#DCE1E7"):
    """给一个容器铺玻璃底图（跟随 resize 重画）。"""
    if not _PIL_OK:
        return None
    holder = tk.Label(widget, bd=0, highlightthickness=0, bg="#EDF0F4")
    holder.place(x=0, y=0, relwidth=1, relheight=1)
    holder.lower()
    state = {"key": None, "img": None, "job": None}

    def _render(w, h):
        state["job"] = None
        try:
            if not holder.winfo_exists():
                return
        except Exception:
            return
        im = backdrop(w, h, top, bottom)
        if im is None:
            return
        state["key"] = (w, h)
        state["img"] = ImageTk.PhotoImage(im)
        try:
            holder.configure(image=state["img"])
        except Exception:
            pass

    def _paint(_e=None):
        w = widget.winfo_width()
        h = widget.winfo_height()
        if w < 3 or h < 3 or state["key"] == (w, h):
            return
        # 拖窗口时先把底铺成纯色（0 成本），停手 120ms 再烘一次真渐变——
        # 否则每动 1px 都要重烘整页底，拖起来就是一卡一卡。
        try:
            holder.configure(image="")
        except Exception:
            pass
        job = state.get("job")
        if job:
            try:
                widget.after_cancel(job)
            except Exception:
                pass
        state["job"] = widget.after(120, lambda: _render(w, h))

    widget.bind("<Configure>", _paint, add="+")
    widget.after(60, _paint)
    return holder
