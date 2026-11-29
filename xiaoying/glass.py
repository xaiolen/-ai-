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

SS = 3  # 超采样倍数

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


def _mask(size, radius):
    m = Image.new("L", (size[0] * SS, size[1] * SS), 0)
    ImageDraw.Draw(m).rounded_rectangle(
        (0, 0, size[0] * SS - 1, size[1] * SS - 1),
        radius=int(radius * SS), fill=255)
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


def _fade_mask(size, angle=135):
    """从左上到右下逐渐变透明的遮罩：亮边/暗边靠它只留半边。"""
    g = Image.linear_gradient("L").rotate(angle, resample=Image.BICUBIC)
    g = g.resize(size, Image.BILINEAR)
    return g


def _soft(size, box, color, blur):
    """一团柔光。"""
    lay = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(lay).ellipse(box, fill=color)
    return lay.filter(ImageFilter.GaussianBlur(blur))


_CACHE = {}
_TK_CACHE = {}


def photo(img):
    """PIL -> PhotoImage，按对象 id 缓存，避免 Tk 回收。"""
    key = id(img)
    p = _TK_CACHE.get(key)
    if p is None:
        p = ImageTk.PhotoImage(img)
        _TK_CACHE[key] = p
    return p


# ------------------------------------------------------------------ 玻璃板


def panel(w, h, radius=18, base="#D9E4E7", alpha=0.94, shadow=16,
          gloss=0.34, thick=3, pad=None):
    """一块有厚度、有高光的玻璃板，返回 (img, pad)。

    图片尺寸是 (w + 2*pad, h + 2*pad)，板子左上角落在 (pad, pad)。
    """
    w = max(8, int(w))
    h = max(8, int(h))
    radius = int(max(2, min(radius, min(w, h) // 2)))
    pad = int(shadow + 6) if pad is None else int(pad)
    key = ("panel", w, h, radius, base, round(alpha, 3), shadow, gloss, thick, pad)
    if key in _CACHE:
        return _CACHE[key], pad

    if not _PIL_OK:
        return None, pad

    W, H = (w + pad * 2) * SS, (h + pad * 2) * SS
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ox, oy = pad * SS, pad * SS
    box = (ox, oy, ox + w * SS - 1, oy + h * SS - 1)
    mask = _mask((w, h), radius).resize((w * SS, h * SS), Image.BILINEAR)
    mask_full = Image.new("L", (W, H), 0)
    mask_full.paste(mask, (ox, oy))

    rgb = _hex(base)[:3]

    # 1 模糊：把底色压成上亮下暗的柔和渐变，当作"被模糊后的背景光"
    body = _vgrad((w * SS, h * SS), _lighten(rgb, 0.42) + (255,), _darken(rgb, 0.16) + (255,))
    inner = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    inner.paste(body, (ox, oy))

    # 2 增色 + 3 叠白：两处柔光叠出玻璃的通透，避免死板纯色
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    glow = Image.alpha_composite(glow, _soft(
        (W, H), (ox - w * SS * 0.15, oy - h * SS * 0.40,
                 ox + w * SS * 0.78, oy + h * SS * 0.50),
        (255, 255, 255, int(255 * gloss * 0.30)), 28 * SS))
    glow = Image.alpha_composite(glow, _soft(
        (W, H), (ox + w * SS * 0.40, oy + h * SS * 0.55,
                 ox + w * SS * 1.20, oy + h * SS * 1.30),
        (96, 148, 164, int(255 * 0.12)), 34 * SS))
    inner = Image.alpha_composite(inner, glow)

    # 整体叠白 10%（视频配方第三步）
    inner = Image.alpha_composite(inner, Image.new("RGBA", (W, H), (255, 255, 255, 26)))

    clipped = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    clipped.paste(inner, (0, 0), mask_full)

    # 4 亮边：整圈 1px 冷白描边（玻璃的轮廓）+ 左上加粗纯白高光 + 右下暗边（厚度）
    ring = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(ring).rounded_rectangle(
        box, radius=radius * SS, outline=(255, 255, 255, 150), width=max(1, SS))
    clipped = Image.alpha_composite(clipped, ring)

    stroke = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(stroke)
    d.rounded_rectangle(box, radius=radius * SS, outline=(255, 255, 255, 255),
                        width=max(2, int(2.2 * SS)))
    fade = Image.new("L", (W, H), 0)
    fade.paste(_fade_mask((w * SS, h * SS), 112), (ox, oy))
    fade = fade.point(lambda v: int(255 * (v / 255.0) ** 1.05))
    hm = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    hm.paste(stroke, (0, 0), fade)
    hm = hm.filter(ImageFilter.GaussianBlur(0.6 * SS))
    clipped = Image.alpha_composite(clipped, hm)

    dark = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(dark).rounded_rectangle(
        box, radius=radius * SS, outline=(0, 0, 0, 130), width=max(1, SS))
    fade2 = Image.new("L", (W, H), 0)
    fade2.paste(_fade_mask((w * SS, h * SS), 288), (ox, oy))
    fade2 = fade2.point(lambda v: int(130 * (v / 255.0) ** 1.0))
    dm = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dm.paste(dark, (0, 0), fade2)
    clipped = Image.alpha_composite(clipped, dm)

    # 底部厚度带：紧贴下边缘的一道浅暗，让板子像有实体
    if thick:
        band = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(band).rounded_rectangle(
            (ox + 2 * SS, oy + h * SS - thick * SS - 1,
             ox + w * SS - 2 * SS, oy + h * SS - 1),
            radius=radius * SS, fill=(0, 0, 0, 40))
        band = band.filter(ImageFilter.GaussianBlur(thick * SS * 0.9))
        bm = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        bm.paste(band, (0, 0), mask_full)
        clipped = Image.alpha_composite(clipped, bm)

    # 5 折射：一道斜向高光带，玻璃才有"透光"的立体感
    spec = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(spec)
    cx, cy = ox + w * SS * 0.34, oy - h * SS * 0.34
    sd.polygon([(cx, cy), (cx + w * SS * 0.11, cy),
                (cx + w * SS * 0.62, cy + h * SS * 1.34),
                (cx + w * SS * 0.51, cy + h * SS * 1.34)],
               fill=(255, 255, 255, 22))
    spec = spec.filter(ImageFilter.GaussianBlur(16 * SS))
    sm = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sm.paste(spec, (0, 0), mask_full)
    clipped = Image.alpha_composite(clipped, sm)

    # 外投影
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle(
        (ox + 2 * SS, oy + shadow * 0.45 * SS, box[2] - 2 * SS, box[3] + shadow * 0.55 * SS),
        radius=radius * SS, fill=(24, 40, 46, 96))
    sh = sh.filter(ImageFilter.GaussianBlur(shadow * 0.55 * SS))
    canvas = Image.alpha_composite(canvas, sh)
    canvas = Image.alpha_composite(canvas, clipped)

    out = canvas.resize((w + pad * 2, h + pad * 2), Image.LANCZOS)
    _CACHE[key] = out
    return out, pad


# ------------------------------------------------------------------ 胶囊按钮


def pill(w, h, base="#2E6E84", shadow=None, alpha=0.92, pad=None):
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
    if key in _CACHE:
        padx = _CACHE[key][1]
        return _CACHE[key][0], padx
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
    gloss = gloss.filter(ImageFilter.GaussianBlur(4 * SS))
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
    rm.paste(rim, (0, 0), rim_f.point(lambda v: int(235 * (v / 255.0) ** 1.2)))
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
        radius=radius * SS, fill=(24, 40, 46, 84))
    sh = sh.filter(ImageFilter.GaussianBlur(shadow * 0.6 * SS))
    canvas = Image.alpha_composite(canvas, sh)
    canvas = Image.alpha_composite(canvas, body_l)

    out = canvas.resize((w + pad * 2, h + pad * 2), Image.LANCZOS)
    _CACHE[key] = (out, pad)
    return out, pad


# ------------------------------------------------------------------ 玻璃球


def sphere(d, base="#EAF1F4", pad=None):
    """玻璃球：自带内阴影、左上高光、右下环境反光，像一颗打磨过的玻璃珠。"""
    d = max(16, int(d))
    key = ("sphere", d, base, pad)
    if key in _CACHE:
        p = _CACHE[key][1]
        return _CACHE[key][0], p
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
    rm2.paste(rim, (0, 0), fm.point(lambda v: int(200 * (v / 255.0) ** 1.1)))
    clipped = Image.alpha_composite(clipped, rm2)

    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(sh).ellipse(
        (ox + d * SS * 0.16, ox + d * SS * 0.36, box[2] - d * SS * 0.16, box[3] + d * SS * 0.10),
        fill=(24, 40, 46, 78))
    sh = sh.filter(ImageFilter.GaussianBlur(4 * SS))
    canvas = Image.alpha_composite(canvas, sh)
    canvas = Image.alpha_composite(canvas, clipped)

    out = canvas.resize((d + pad * 2, d + pad * 2), Image.LANCZOS)
    _CACHE[key] = (out, pad)
    return out, pad


# ------------------------------------------------------------------ 页面底


def backdrop(w, h, top="#66797F", bottom="#43525A", key_extra=""):
    """页面底：冷灰蓝渐变 + 两处柔光 + 极淡的水波/沙丘条纹。

    视频第二步强调"背景要有光影层次"，纯色玻璃会发灰，所以底图必须有明暗。
    """
    w, h = max(2, int(w)), max(2, int(h))
    key = ("backdrop", w, h, top, bottom, key_extra)
    if key in _CACHE:
        return _CACHE[key]
    if not _PIL_OK:
        return None
    im = _vgrad((w * SS, h * SS), _hex(top), _hex(bottom))
    # 两处柔光
    im = Image.alpha_composite(im, _soft(
        (w * SS, h * SS), (-w * SS * 0.2, -h * SS * 0.25, w * SS * 0.78, h * SS * 0.55),
        (255, 255, 255, 60), 70 * SS))
    im = Image.alpha_composite(im, _soft(
        (w * SS, h * SS), (w * SS * 0.45, h * SS * 0.55, w * SS * 1.25, h * SS * 1.30),
        (46, 110, 132, 60), 80 * SS))
    # 极淡的等高线纹理（约等于被磨砂抹平的沙丘/水波）
    lines = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(lines)
    n = max(5, h // 46)
    for i in range(n):
        y0 = h * SS * (i + 0.5) / n
        for seg in range(w // 8):
            x0 = seg * 8 * SS
            y = y0 + math.sin(seg * 0.55 + i * 1.2) * 5 * SS
            d.line((x0, y, x0 + 8 * SS, y), fill=(255, 255, 255, 10))
    lines = lines.filter(ImageFilter.GaussianBlur(3 * SS))
    im = Image.alpha_composite(im, lines)
    out = im.convert("RGB").resize((w, h), Image.LANCZOS)
    _CACHE[key] = out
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
            base = _mix(base, "#B7C6CB", 0.55)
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
                                   fill=self._text_color() if self._state != "disabled" else "#7C8F96")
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
            except Exception:
                pass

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
        return "#C6D5D9"


def _mix(c1, c2, k):
    a = _hex(c1)[:3]
    b = _hex(c2)[:3]
    return "#%02X%02X%02X" % tuple(int(a[i] * (1 - k) + b[i] * k) for i in range(3))


def _rounded(img, w, h, radius, base):
    """给非胶囊按钮换成指定圆角（复用 panel 的板子质感，但用强调色）。"""
    img2, pad = panel(w, h, radius, base=base, alpha=0.94, shadow=max(6, h // 4), gloss=0.5)
    return img2, pad


def glass_panel(canvas, x, y, w, h, radius=18, base="#D9E4E7", alpha=0.94,
                tags=None, **kw):
    """在已有 Canvas 上贴一块玻璃板，返回 (item, pad)。"""
    img, pad = panel(w, h, radius, base=base, alpha=alpha, **kw)
    if img is None:
        return None, 0
    p = photo(img)
    item = canvas.create_image(x - pad, y - pad, anchor="nw", image=p, tags=tags)
    return item, pad


def attach_backdrop(widget, top="#6C7F86", bottom="#4E6067"):
    """给一个容器铺玻璃底图（跟随 resize 重画）。"""
    if not _PIL_OK:
        return None
    holder = tk.Label(widget, bd=0, highlightthickness=0)
    holder.place(x=0, y=0, relwidth=1, relheight=1)
    holder.lower()
    state = {"key": None, "img": None}

    def _paint(_e=None):
        w = widget.winfo_width()
        h = widget.winfo_height()
        if w < 3 or h < 3 or state["key"] == (w, h):
            return
        im = backdrop(w, h, top, bottom)
        if im is None:
            return
        state["key"] = (w, h)
        state["img"] = ImageTk.PhotoImage(im)
        holder.configure(image=state["img"])

    widget.bind("<Configure>", _paint, add="+")
    widget.after(60, _paint)
    return holder
