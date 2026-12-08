# -*- coding: utf-8 -*-
"""小莹桌面小球：蓝色胶体球 + 银白光晕 + 两种极简表情。

口径（按用户指定的参考）：
- 球身是蓝色胶体，外面裹一圈银白柔光，**不要黑色描边**（旧版那圈黑边最丑）；
- 表情只有两种：``--``（两条横线，安静/犯困）和 ``><``（挤成两条斜线，嬉闹/被戳）；
- 中间**不画小圆嘴**，整张脸只留两只眼；
- 犯困时右上角飘 z，其它时候什么都没有。

性能：球体（渐变 + 银光 + 边光）只渲染一次并缓存；表情层每帧单独画再合成。
"""
from __future__ import annotations

import math

_BODY_CACHE: dict = {}
# 球体按 (size, hover) 缓存；拖拽窗口使尺寸抖动时防止条目无限累积，固定一个小 LRU 上限。
_BODY_CACHE_MAX = 12


def _store_body(key, img) -> None:
    _BODY_CACHE[key] = img
    while len(_BODY_CACHE) > _BODY_CACHE_MAX:
        _BODY_CACHE.pop(next(iter(_BODY_CACHE)), None)


def _hex(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


TOP = _hex("6FB2FF")
MID = _hex("3390F6")
BOT = _hex("1D70D8")
DEEP = _hex("14559F")
EYE = _hex("FFFFFF")
SILVER = (232, 240, 250)


# ---------------------------------------------------------------- 球体（缓存）
def _build_body(size: int, hover: bool):
    """渲染球体 RGBA（含银白光晕，不含表情），同尺寸/同悬停态只算一次。"""
    key = (size, hover)
    if key in _BODY_CACHE:
        cached = _BODY_CACHE.pop(key)
        _BODY_CACHE[key] = cached
        return cached
    try:
        import numpy as np
        from PIL import Image, ImageDraw
    except Exception:
        _store_body(key, None)
        return None

    n = size
    cx = cy = n / 2.0
    # 球体只占窗口 76%，剩下留给银光晕；光晕不会被 Tk 抠图色裁掉
    R = n * 0.345
    if hover:
        R += n * 0.006

    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    dx = (xx - cx) / R
    dy = (yy - cy) / R
    dist = np.sqrt(dx * dx + dy * dy)


    # ---- 球体渐变：上亮下深
    t = (yy / (2 * R) - (cy - R) / (2 * R)).astype(np.float32)
    tt = np.clip(t, 0.0, 1.0)
    c_top = np.array(TOP, np.float32)
    c_mid = np.array(MID, np.float32)
    c_bot = np.array(BOT, np.float32)
    f = tt[..., None]
    lower = f <= 0.55
    col = np.where(lower, c_top + (c_mid - c_top) * (f / 0.55),
                   c_mid + (c_bot - c_mid) * ((f - 0.55) / 0.45))

    # 左上主高光
    hx, hy, hr = -0.36, -0.42, 0.58
    hd = np.sqrt(((dx - hx) ** 2 + (dy - hy) ** 2)) / hr
    glow = np.clip(1.0 - hd, 0.0, 1.0) ** 2.2
    col += (np.array([255, 255, 255], np.float32) - col) * (glow[..., None] * 0.46)

    # 右下环境反光（银光打进球里，蓝色才不死）
    rx0, ry0 = 0.42, 0.46
    rd = np.sqrt(((dx - rx0) ** 2 + (dy - ry0) ** 2)) / 0.52
    rglow = np.clip(1.0 - rd, 0.0, 1.0) ** 2.6
    col += (np.array(SILVER, np.float32) - col) * (rglow[..., None] * 0.26)

    # 球缘内侧一圈白光（把球托起来），球本身不用深色收边——边缘不要任何黑
    rim = np.clip((dist - 0.86) / 0.14, 0.0, 1.0)[..., None]
    col = col + (np.array(SILVER, np.float32) - col) * (rim * 0.42)

    # 球缘最后 3px 往白色收，抗锯齿的半点像素也不会露出深色描边
    edge = np.clip((dist - 0.94) / 0.06, 0.0, 1.0)[..., None]
    col = col + (np.full_like(col, 255.0) - col) * (edge ** 1.5 * 0.92)

    # 白色阴影：球外由白到透明的一圈柔光（真正的半透明，靠分层窗口直出）
    # 起点从球缘内侧 0.97 就开始，盖住抗锯齿那一两像素，否则球缘会漏出一圈深色细线
    halo = np.clip((dist - 0.97) / 0.42, 0.0, 1.0)
    halo_a = np.where(dist > 0.97, (1.0 - halo) ** 2.2, 0.0) * (128.0 if hover else 108.0)

    col = np.clip(col, 0, 255)
    # 球体边缘 2.2px 抗锯齿 + 外侧白柔光
    body_a = np.clip((1.0 - dist) * R / 2.2, 0.0, 1.0) * 255.0
    alpha = np.maximum(body_a, halo_a).astype(np.uint8)
    white = np.full((n, n, 3), 255.0, np.float32)
    rgb = np.where((dist <= 1.0)[..., None], col, white)
    img = Image.fromarray(np.dstack([rgb.astype(np.uint8), alpha]), "RGBA")

    _store_body(key, img)
    return img


# ---------------------------------------------------------------- 表情层
def _face_layer(size: int, gaze, expr: str, blink: float, bounce: float):
    """透明 RGBA 表情层：只有 ``--`` / ``><`` 两种眼，没有嘴。"""
    from PIL import Image, ImageDraw, ImageFont

    n = size
    layer = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx = cy = n / 2.0
    R = n * 0.345

    gx = max(-1.0, min(1.0, float(gaze[0])))
    gy = max(-1.0, min(1.0, float(gaze[1])))
    blink = max(0.0, min(1.0, float(blink)))

    oy = -math.sin(bounce * math.pi) * R * 0.08
    ey = cy - R * 0.06 + oy + gy * R * 0.18
    exl = cx - R * 0.275 + gx * R * 0.22
    exr = cx + R * 0.275 + gx * R * 0.22
    half = R * 0.155
    th = max(2, int(R * 0.075))
    eye = EYE + (238,)

    def _bar(ex, y, squeeze: float = 0.0):
        """一条横线：``--``。blink 让它变细变短，squeeze 让它略微内收。"""
        hh = max(0.10, 0.5 - 0.42 * blink)
        ln = half * (1.0 - 0.28 * blink) * (1.0 - 0.30 * squeeze)
        d.line([ex - ln, y - hh, ex + ln, y + hh], fill=eye,
               width=max(2, int(th * (1.0 - 0.45 * blink))))

    def _chev(ex, y, inward: int):
        """``><`` 的一半：两笔斜线在靠内一侧相交。"""
        ln = half * 0.92
        hh = R * 0.115
        tipx = ex + inward * ln
        d.line([ex - inward * ln, y - hh, tipx, y], fill=eye, width=th)
        d.line([ex - inward * ln, y + hh, tipx, y], fill=eye, width=th)

    if expr == "playful":
        # >< ：左眼尖朝右，右眼尖朝左，挤在一起像在笑
        for ex in (exl, exr):
            _chev(ex, ey, 1 if ex == exl else -1)
    elif expr == "sleepy":
        # 犯困：两条横线整体压低，右上飘两个 z
        sy = ey + R * 0.10
        for ex in (exl, exr):
            _bar(ex, sy, squeeze=0.25)
        try:
            fz = ImageFont.load_default(size=max(9, int(R * 0.28)))
        except Exception:
            fz = ImageFont.load_default()
        d.text((cx + R * 0.30, cy - R * 0.50), "z", font=fz, fill=EYE + (210,))
        d.text((cx + R * 0.46, cy - R * 0.68), "Z", font=fz, fill=EYE + (150,))
    else:
        # 安静：就是两条横线
        for ex in (exl, exr):
            _bar(ex, ey)

    return layer


def render_rgba(size: int, hover: bool = False, gaze=(0.0, 0.0),
                expr: str = "idle", blink: float = 0.0, bounce: float = 0.0):
    """带 alpha 的整帧：只有分层窗口（UpdateLayeredWindow）能吃，白柔光靠它才显示得出来。"""
    body = _build_body(size, hover)
    if body is None:
        return None
    out = body.copy()
    try:
        out.alpha_composite(_face_layer(size, gaze, expr, blink, bounce))
    except Exception:
        pass
    return out


def render_frame(size: int, hover: bool = False, gaze=(0.0, 0.0),
                 expr: str = "idle", blink: float = 0.0, bounce: float = 0.0):
    """给 Tk 画布用的 RGB 帧：把半透明像素硬切成 有/无，避免又出现灰黑边。"""
    out = render_rgba(size, hover=hover, gaze=gaze, expr=expr, blink=blink, bounce=bounce)
    if out is None:
        return None
    try:
        import numpy as np
        from PIL import Image
        a = np.array(out.getchannel("A"))
        mask = Image.fromarray(((a >= 200) * 255).astype("uint8"), "L")
        rgb = out.convert("RGB")
        bg = Image.new("RGB", (size, size), (1, 2, 3))
        bg.paste(rgb, (0, 0), mask)
        return bg
    except Exception:
        from PIL import Image
        bg = Image.new("RGB", (size, size), (1, 2, 3))
        bg.paste(out.convert("RGB"), (0, 0), out.getchannel("A"))
        return bg


def render(size: int, hover: bool = False):
    """静态默认帧（兼容旧调用）。"""
    return render_frame(size, hover=hover)
