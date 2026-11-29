# -*- coding: utf-8 -*-
"""小莹桌面小球的美术资源：按参考（Kimi 桌宠蓝色胶体球）1:1 复刻。

造型要点（对着参考视频逐帧量出来的）：
- 一颗接近正圆的蓝色胶体球，顶部偏亮 #5BA5FF，中段 #2E8AF7，底部压深 #1B6ED6；
- 球缘一圈更深的蓝做"厚度"，外面再裹一层很淡的蓝色柔光；
- 脸上两只白色 "＞ ＜" 眼睛（像眯着笑），中间下面一个小嘴；
- 整颗球占满画布，不带任何文字和多余装饰。
"""
from __future__ import annotations

import math

_CACHE = {}


def _hex(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _mix(a, b, t) -> tuple[int, int, int]:
    return (int(a[0] + (b[0] - a[0]) * t),
            int(a[1] + (b[1] - a[1]) * t),
            int(a[2] + (b[2] - a[2]) * t))


TOP = _hex("5BA5FF")
MID = _hex("2E8CF8")
BOT = _hex("1B6ED6")
RIM = _hex("0C55AE")
EYE = _hex("FFFFFF")
MOUTH = _hex("69B4FF")


def render(size: int, hover: bool = False):
    """返回一张 RGBA 图（size×size），带透明背景，可直接塞进 Tk。"""
    key = (size, hover)
    if key in _CACHE:
        return _CACHE[key]
    try:
        import numpy as np
        from PIL import Image, ImageDraw, ImageFilter
    except Exception:
        return None

    ss = 4
    n = size * ss
    cx = cy = n / 2.0
    R = n * 0.5 - n * 0.055           # 球半径，四周留一点柔光位置
    if hover:
        R += n * 0.008

    # 1) 球体：竖直渐变 + 左上柔和高光
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    dx = (xx - cx) / R
    dy = (yy - cy) / R
    dist = np.sqrt(dx * dx + dy * dy)
    inside = dist <= 1.0

    t = (yy / n).astype(np.float32)
    tt = np.clip((t - 0.18) / 0.72, 0.0, 1.0)
    col = np.zeros((n, n, 3), np.float32)
    c_top = np.array(TOP, np.float32)
    c_mid = np.array(MID, np.float32)
    c_bot = np.array(BOT, np.float32)
    f = tt[..., None]
    lower = f <= 0.5
    col[:] = np.where(lower, c_top + (c_mid - c_top) * (f * 2.0),
                      c_mid + (c_bot - c_mid) * ((f - 0.5) * 2.0))

    # 左上方高光：偏白偏亮的一块（参考里球顶有块更浅的亮部）
    hx, hy, hr = -0.34, -0.40, 0.62
    hd = np.sqrt(((dx - hx) ** 2 + (dy - hy) ** 2)) / hr
    glow = np.clip(1.0 - hd, 0.0, 1.0) ** 2.0
    col += (np.array([255, 255, 255], np.float32) - col) * (glow[..., None] * 0.42)

    # 边缘：外圈压深，做出胶体的"厚度"
    edge = np.clip((dist - 0.62) / 0.38, 0.0, 1.0)[..., None]
    col = col * (1 - edge * 0.72) + np.array(RIM, np.float32) * (edge * 0.72)

    # 底部一点点环境反光，别让它看着像死球
    hi = np.clip((dist - 0.86) / 0.14, 0.0, 1.0) * np.clip((dy - 0.15) / 0.85, 0.0, 1.0)
    col += (np.array([150, 200, 255], np.float32) - col) * (hi[..., None] * 0.18)

    alpha = np.where(inside, 255.0, 0.0).astype(np.uint8)
    body = np.dstack([np.clip(col, 0, 255).astype(np.uint8), alpha])
    ball = Image.fromarray(body, "RGBA")

    # 2) 球缘一圈很细的深蓝描边（参考里球是"描了边"的，不然在深色桌面上糊成一团）
    sh = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(sh)
    d.ellipse([cx - R, cy - R, cx + R, cy + R], outline=(9, 46, 104, 210),
              width=max(2, int(n * 0.006)))
    d.ellipse([cx - R * 0.985, cy - R * 0.985, cx + R * 0.985, cy + R * 0.985],
              outline=(120, 185, 255, 60), width=max(1, int(n * 0.004)))
    sh.alpha_composite(ball)
    if hover:
        # 悬停时球外再裹一层很淡的亮蓝，提示"可以点"
        ring = Image.new("RGBA", (n, n), (0, 0, 0, 0))
        ImageDraw.Draw(ring).ellipse(
            [cx - R - n * 0.012, cy - R - n * 0.012, cx + R + n * 0.012, cy + R + n * 0.012],
            outline=(150, 205, 255, 150), width=max(2, int(n * 0.008)))
        ring.alpha_composite(sh)
        sh = ring

    # 3) 表情：两只白色 "＞ ＜" + 小嘴
    d2 = ImageDraw.Draw(sh)
    er = R * 0.150                     # 眼睛半宽
    ey = cy - R * 0.105
    exl = cx - R * 0.255
    exr = cx + R * 0.255
    w = er * 0.86                      # 笔画粗细（参考里是粗体"＞"，不是细箭头）

    def chevron(x, y, flip: bool):
        """把 ">" / "<" 画成两笔粗线，笔画粗细均匀，末端带圆角。"""
        s = -1 if flip else 1
        pts = [(x - er * s, y - er * 0.78), (x + er * s, y), (x - er * s, y + er * 0.78)]
        d2.line(pts, fill=(18, 66, 138, 235), width=int(w * 1.28), joint="curve")
        d2.line(pts, fill=EYE + (255,), width=int(w), joint="curve")

    chevron(exl, ey, flip=False)      # 左眼 "＞"
    chevron(exr, ey, flip=True)       # 右眼 "＜"

    mw, mh = R * 0.062, R * 0.085
    d2.ellipse([cx - mw, cy + R * 0.145 - mh, cx + mw, cy + R * 0.145 + mh],
               fill=MOUTH + (235,))

    out = sh.resize((size, size), Image.LANCZOS)
    # Tk 的 -transparentcolor 只认"某一个颜色"当透明，不认 alpha：
    # 所以把球先高质量合成到抠图色 (#010203) 上，再交出去——
    # 球外全是纯抠图色 → 完全透明；球缘 1~2px 的边缘把抠图色混进来，
    # 正好就是参考里那圈很细的深色描边，不会出现锯齿，也不会糊出一圈脏光。
    bg = Image.new("RGB", (size, size), (1, 2, 3))
    bg.paste(out, (0, 0), out)
    _CACHE[key] = bg
    return bg
