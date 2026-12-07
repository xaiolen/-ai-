# -*- coding: utf-8 -*-
"""小莹宇宙皮肤：可复用的流动星云背景。

设计目标：
- 不是一张静态图；星点持续漂移、闪烁，星云团缓慢呼吸、游动。
- Tkinter 里不做全屏逐帧重绘，只移动少量小对象，保证选品/流程页面不卡。
- 没有 Pillow 时自动退回 Canvas 圆点星场，不影响功能。
"""
from __future__ import annotations

import math
import os
import random
import time
import tkinter as tk

try:
    from PIL import Image, ImageTk
except Exception:  # pragma: no cover - 精简运行库兜底
    Image = None
    ImageTk = None


_GLOW_CACHE = {}

# 浅色（纯白底）主题下：不绘制星云/星点/光晕，也不驱动常驻动画循环，
# 背景由画布自身底色承担，既满足纯白又去掉持续 CPU 开销。
LIGHT_THEME = True

STAR_COLORS = ("#FFFFFF", "#C3D0E6", "#8FA6D9", "#7DD3FC", "#93A8D8")
NEBULA_COLORS = ((62, 92, 158), (70, 100, 170), (90, 110, 170), (14, 165, 233))


def _mix(c1: str, c2: str, t: float) -> tuple:
    t = max(0.0, min(1.0, t))
    a = tuple(int(c1[i:i + 2], 16) for i in (1, 3, 5))
    b = tuple(int(c2[i:i + 2], 16) for i in (1, 3, 5))
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def _glow_photo(rgb: tuple, size: int):
    """生成一张柔和的径向光晕，带 alpha，叠在深色背景上就是星云。"""
    if Image is None or ImageTk is None:
        return None
    key = (rgb, int(size))
    cached = _GLOW_CACHE.get(key)
    if cached is not None:
        return cached
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    px = img.load()
    half = size / 2.0
    r2 = half * half
    for y in range(size):
        dy = y - half
        for x in range(size):
            dx = x - half
            d2 = dx * dx + dy * dy
            if d2 >= r2:
                continue
            # 中心亮、边缘透明；平方衰减更像自然星云
            falloff = max(0.0, 1.0 - math.sqrt(d2) / half)
            alpha = int(118 * falloff * falloff)
            if alpha > 0:
                px[x, y] = (rgb[0], rgb[1], rgb[2], alpha)
    photo = ImageTk.PhotoImage(img)
    _GLOW_CACHE[key] = photo
    return photo


class CosmicFlow:
    """在指定 Canvas 上绘制并驱动一层流动星云/星场。"""

    def __init__(self, canvas: tk.Canvas, *, top: str = "#05020F",
                 bottom: str = "#1A0B35", base: bool = True,
                 stars: int = 54, glows: int = 3, tag: str = "cosmic_flow",
                 fps: int = 90, auto_resize: bool = True,
                 lower: bool = True, seed: int | None = None,
                 defer: bool = True) -> None:
        self.canvas = canvas
        self.top = top
        self.bottom = bottom
        self.base = bool(base)
        self.stars = max(0, int(stars))
        self.glow_count = max(0, int(glows))
        self.tag = tag
        self.fps = max(8, min(90, int(fps)))   # 上限 90 帧，pace 再按人在/人走做降档
        self.auto_resize = bool(auto_resize)
        self.lower = bool(lower)
        self._rng = random.Random(seed if seed is not None else int(time.time() * 1000))
        self._alive = True
        self._paused = False
        self._pause_n = 0
        self._phase = self._rng.random() * math.tau
        self._tick = 0
        self._job = None
        self._resize_job = None
        self._w = 0
        self._h = 0
        self._base_photo = None
        self._glow_photos = []
        self._glows = []
        self._stars = []
        self._last_t = 0.0
        self._last = time.time()

        if LIGHT_THEME:
            # 浅色模式：静态背景，不建星点/光晕、不开动画循环。
            canvas.bind("<Destroy>", self._on_destroy, add="+")
            return

        if self.auto_resize:
            canvas.bind("<Configure>", self._on_resize, add="+")
        canvas.bind("<Destroy>", self._on_destroy, add="+")
        if defer:
            self.canvas.after_idle(self._rebuild)
        else:
            self._rebuild()
        self._schedule()

    def raise_above(self, item) -> None:
        """把流动层抬到某张背景图之上，但仍留在后续 UI 之下。"""
        try:
            self.canvas.tag_raise(self.tag, item)
        except Exception:
            pass

    def pause(self) -> None:
        """暂停重绘但保留调度链：滚动/拖拽这类连续操作期间把主线程让出来。

        用计数而不是布尔：滚动节流会 pause→resume，网页层盖满窗口时也会
        pause，两者嵌套时后发生的那次 resume 不能把前者的暂停解开。
        """
        self._pause_n += 1
        self._paused = True

    def resume(self) -> None:
        """恢复绘制。重置时间基准，避免暂停期间累积的 dt 让星点瞬移。"""
        self._pause_n = max(0, self._pause_n - 1)
        if self._pause_n:
            return
        self._paused = False
        self._last_t = 0.0

    # -------------------------------------------------------------- lifecycle
    def _on_destroy(self, event=None) -> None:
        if event is not None and getattr(event, "widget", None) is not self.canvas:
            return
        self.stop()

    def _on_resize(self, _event=None) -> None:
        if not self._alive:
            return
        if self._resize_job:
            try:
                self.canvas.after_cancel(self._resize_job)
            except Exception:
                pass
        self._resize_job = self.canvas.after(120, self._rebuild)

    def stop(self, clear: bool = False) -> None:
        self._alive = False
        for job in (self._job, self._resize_job):
            if job:
                try:
                    self.canvas.after_cancel(job)
                except Exception:
                    pass
        self._job = None
        self._resize_job = None
        if clear:
            try:
                self.canvas.delete(self.tag)
            except Exception:
                pass

    def _schedule(self) -> None:
        if not self._alive:
            return
        try:
            from . import pace
            gap = pace.interval_ms(1000.0 / self.fps)
        except Exception:
            gap = max(11, int(1000 / self.fps))
        self._job = self.canvas.after(gap, self._animate)

    # -------------------------------------------------------------- paint
    def _rebuild(self) -> None:
        self._resize_job = None
        if not self._alive:
            return
        try:
            if not self.canvas.winfo_exists():
                self.stop()
                return
            w = max(2, self.canvas.winfo_width())
            h = max(2, self.canvas.winfo_height())
        except Exception:
            return
        if w <= 2 or h <= 2:
            self._resize_job = self.canvas.after(80, self._rebuild)
            return
        self._w, self._h = w, h
        try:
            self.canvas.delete(self.tag)
        except Exception:
            return

        self._base_photo = None
        if self.base:
            self._draw_base(w, h)
        self._draw_stars(w, h)
        self._draw_glows(w, h)
        if self.lower:
            try:
                self.canvas.tag_lower(self.tag)
            except Exception:
                pass
        self._schedule()

    def _draw_base(self, w: int, h: int) -> None:
        if Image is None or ImageTk is None:
            # 无 Pillow：用横向色带模拟渐变，仍有星点流动
            bands = 26
            for i in range(bands):
                t = i / max(1, bands - 1)
                rgb = _mix(self.top, self.bottom, t)
                y1 = int(h * i / bands)
                y2 = int(h * (i + 1) / bands) + 1
                self.canvas.create_rectangle(0, y1, w, y2,
                                             fill="#%02x%02x%02x" % rgb,
                                             outline="", tags=self.tag)
            return
        try:
            grad = Image.new("RGB", (1, 256))
            px = grad.load()
            for y in range(256):
                px[0, y] = _mix(self.top, self.bottom, y / 255.0)
            grad = grad.resize((w, h), Image.BILINEAR)
            self._base_photo = ImageTk.PhotoImage(grad)
            self.canvas.create_image(0, 0, anchor="nw", image=self._base_photo,
                                     tags=self.tag)
        except Exception:
            self.canvas.create_rectangle(0, 0, w, h, fill=self.top,
                                         outline="", tags=self.tag)

    def _draw_stars(self, w: int, h: int) -> None:
        for _ in range(self.stars):
            x = self._rng.uniform(0, w)
            y = self._rng.uniform(0, h)
            r = self._rng.choice((0.7, 1.0, 1.2, 1.6, 2.0))
            color = self._rng.choice(STAR_COLORS)
            item = self.canvas.create_oval(x, y, x + r * 2, y + r * 2,
                                           fill=color, outline="", tags=self.tag)
            self._stars.append({
                "id": item,
                "x": x, "y": y,
                "r": r,
                "vy": self._rng.uniform(-0.45, -0.10),
                "vx": self._rng.uniform(-0.18, 0.18),
                "phase": self._rng.random() * math.tau,
                "color": color,
            })

    def _draw_glows(self, w: int, h: int) -> None:
        if self.glow_count <= 0:
            return
        size = int(max(180, min(420, min(w, h) * 0.55)))
        for i in range(self.glow_count):
            rgb = NEBULA_COLORS[i % len(NEBULA_COLORS)]
            photo = _glow_photo(rgb, size)
            if photo is None:
                break
            self._glow_photos.append(photo)
            gx = w * (0.18 + 0.32 * i) + self._rng.uniform(-w * 0.06, w * 0.06)
            gy = h * (0.22 + 0.26 * (i % 3)) + self._rng.uniform(-h * 0.05, h * 0.05)
            item = self.canvas.create_image(gx, gy, anchor="center", image=photo,
                                            tags=self.tag)
            self._glows.append({
                "id": item, "x": gx, "y": gy,
                "ax": self._rng.uniform(10, max(22, w * 0.06)),
                "ay": self._rng.uniform(8, max(18, h * 0.04)),
                "phase": self._rng.random() * math.tau,
                "speed": self._rng.uniform(0.008, 0.020),
            })

    # -------------------------------------------------------------- motion
    def _animate(self) -> None:
        self._job = None
        if not self._alive:
            return
        if self._paused:
            # 滚动时让位：只续调度，不移动任何图元，也不重绘画布
            self._schedule()
            return
        try:
            if not self.canvas.winfo_exists():
                self.stop()
                return
        except Exception:
            self.stop()
            return
        try:
            if not self.canvas.winfo_ismapped():
                self._schedule()
                return
        except Exception:
            pass
        # 最小化/被遮住就别画了：以前这类状态照样每帧移动几十个图元
        try:
            if self.canvas.winfo_toplevel().state() == "iconic":
                self._schedule()
                return
        except Exception:
            pass

        # 帧时间：位移按真实 dt 换算（原来"每帧固定位移"是按 22 帧调的，
        # 直接提到 90 帧会让星星快 4 倍）。_t0 同时用于统计本帧绘制成本。
        _t0 = time.monotonic()
        dt = min(0.06, _t0 - self._last_t) if self._last_t else 0.045
        self._last_t = _t0
        k = dt * 22.0

        self._phase += 0.396 * dt
        self._tick += 1
        w, h = max(2, self._w), max(2, self._h)
        for g in self._glows:
            try:
                x = g["x"] + math.sin(self._phase * 0.9 + g["phase"]) * g["ax"]
                y = g["y"] + math.cos(self._phase * 0.7 + g["phase"]) * g["ay"]
                self.canvas.coords(g["id"], x, y)
            except Exception:
                pass
        for s in self._stars:
            try:
                s["x"] += s["vx"] * k
                s["y"] += s["vy"] * k
                if s["y"] < -3:
                    s["y"] = h + 2
                    s["x"] = self._rng.uniform(0, w)
                if s["x"] < -3:
                    s["x"] = w + 2
                elif s["x"] > w + 3:
                    s["x"] = -2
                self.canvas.coords(s["id"], s["x"], s["y"],
                                   s["x"] + s["r"] * 2, s["y"] + s["r"] * 2)
            except Exception:
                pass
        # 低频闪烁，避免每帧改几十个颜色
        if self._tick % 10 == 0:
            for i in range(0, len(self._stars), 3):
                s = self._stars[i]
                try:
                    a = 0.55 + 0.45 * (0.5 + 0.5 * math.sin(self._phase * 2.2 + s["phase"]))
                    base = s["color"]
                    rgb = tuple(int(base[j:j + 2], 16) for j in (1, 3, 5))
                    mixed = tuple(int(c * a + 22 * (1 - a)) for c in rgb)
                    self.canvas.itemconfigure(s["id"], fill="#%02x%02x%02x" % mixed)
                except Exception:
                    pass
        fp = os.environ.get("XIAOYING_FPS_LOG")
        if fp:
            self._fc = getattr(self, "_fc", 0) + 1
            if not getattr(self, "_fst", 0.0):
                self._fst = _t0
            elif _t0 - self._fst >= 1.0:
                try:
                    with open(fp, "a", encoding="utf-8") as f:
                        f.write("%.1f fps\n" % (self._fc / (_t0 - self._fst)))
                except Exception:
                    pass
                self._fc = 0
                self._fst = _t0

        self._schedule()


class AuroraStrip(tk.Canvas):
    """一条会缓慢起伏的蓝青光带，给流程自动化页做“活着的”分隔线。"""

    def __init__(self, master: tk.Misc, *, height: int = 5,
                 bg: str = "#0A0E1A") -> None:
        super().__init__(master, height=max(3, int(height)), bg=bg,
                         highlightthickness=0, bd=0)
        self._phase = 0.0
        self._job = None
        self._alive = True
        self._paused = False
        self._pause_n = 0
        self.bind("<Destroy>", self._on_destroy, add="+")
        if LIGHT_THEME:
            # 浅色模式：静态浅灰分隔线，不跑 45ms 起伏动画。
            self.bind("<Configure>", lambda _e: self._paint(), add="+")
            self.after_idle(self._paint)
            return
        self.bind("<Configure>", lambda _e: self._paint(), add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.after_idle(self._paint)
        self._schedule()

    def _on_destroy(self, event=None) -> None:
        if event is not None and getattr(event, "widget", None) is not self:
            return
        self._alive = False
        if self._job:
            try:
                self.after_cancel(self._job)
            except Exception:
                pass

    def _schedule(self) -> None:
        if not self._alive:
            return
        self._job = self.after(45, self._tick)

    def _tick(self) -> None:
        self._job = None
        if not self._alive:
            return
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        if self._paused:
            # 滚动期间停笔：不重画极光，只保住调度链
            self._schedule()
            return
        self._phase += 0.055
        self._paint()
        self._schedule()

    def pause(self) -> None:
        self._pause_n += 1
        self._paused = True

    def resume(self) -> None:
        self._pause_n = max(0, self._pause_n - 1)
        self._paused = self._pause_n > 0

    def _paint(self) -> None:
        self.delete("aurora")
        w = max(2, self.winfo_width())
        h = max(3, self.winfo_height())
        if LIGHT_THEME:
            if w > 2:
                self.create_line(0, h // 2, w, h // 2, fill="#D6DEEC", width=1, tags="aurora")
            return
        if w <= 2:
            return
        for layer, (color, _alpha, amp, speed, width) in enumerate((
            ("#3E5C9E", 1.0, h * 0.55, 1.0, 2),
            ("#22D3EE", 0.55, h * 0.35, 1.4, 1),
            ("#8FA6D9", 0.45, h * 0.70, 0.7, 3),
        )):
            pts = []
            step = max(6, w // 90)
            for x in range(0, w + step, step):
                y = h / 2 + math.sin(x / max(22, w / 5) + self._phase * speed + layer) * amp
                pts.extend((x, y))
            try:
                self.create_line(*pts, fill=color, width=width,
                                 stipple="gray50" if width > 1 else "",
                                 tags="aurora")
            except Exception:
                pass
