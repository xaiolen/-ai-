# -*- coding: utf-8 -*-
"""屏幕采集：多屏坐标、DPI 适配、截图编码。

- Windows: 先声明 Per-Monitor DPI Aware，避免 125%/150% 缩放下坐标偏移
- 采集: 优先 mss（快），失败回退 PIL ImageGrab
"""
from __future__ import annotations

import base64
import io
import sys
from dataclasses import dataclass
from typing import Optional, Tuple

from PIL import Image

_dpi_ready = False


def ensure_dpi() -> None:
    global _dpi_ready
    if _dpi_ready or sys.platform != "win32":
        return
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
    _dpi_ready = True


@dataclass
class Shot:
    """一张截图 = 图像 + 它在虚拟桌面中的位置与尺寸。"""

    image: Image.Image
    left: int
    top: int
    width: int
    height: int

    def to_abs(self, px: float, py: float) -> Tuple[int, int]:
        """截图内像素坐标 -> 屏幕绝对坐标。"""
        return int(self.left + px), int(self.top + py)

    def norm_to_abs(self, nx: float, ny: float) -> Tuple[int, int]:
        """0-1000 归一化坐标 -> 屏幕绝对坐标。"""
        return self.to_abs(nx / 1000.0 * self.width, ny / 1000.0 * self.height)



def _grab_mss(region: Optional[Tuple[int, int, int, int]] = None) -> Tuple[Image.Image, Tuple[int, int, int, int]]:
    import mss

    with mss.mss() as sct:
        if region:
            l, t, w, h = region
            mon = {"left": int(l), "top": int(t), "width": max(1, int(w)), "height": max(1, int(h))}
        else:
            mon = sct.monitors[0]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.rgb)
        return img, (int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"]))


def _grab_pil(region: Optional[Tuple[int, int, int, int]] = None) -> Tuple[Image.Image, Tuple[int, int, int, int]]:
    from PIL import ImageGrab

    if region:
        bbox = (region[0], region[1], region[0] + region[2], region[1] + region[3])
        img = ImageGrab.grab(bbox=bbox, all_screens=True)
        return img, (int(region[0]), int(region[1]), int(region[2]), int(region[3]))
    img = ImageGrab.grab(all_screens=True)
    return img, (0, 0, img.width, img.height)


def virtual_rect() -> Tuple[int, int, int, int]:
    """整个虚拟桌面 (left, top, width, height)，包含副屏。"""
    try:
        import mss
        with mss.mss() as sct:
            m = sct.monitors[0]
            return int(m["left"]), int(m["top"]), int(m["width"]), int(m["height"])
    except Exception:
        try:
            import pyautogui
            w, h = pyautogui.size()
            return 0, 0, int(w), int(h)
        except Exception:
            return 0, 0, 1920, 1080


def capture(region: Optional[Tuple[int, int, int, int]] = None) -> Shot:
    """region=(left, top, width, height)，None 表示整个虚拟桌面。"""
    ensure_dpi()
    try:
        img, box = _grab_mss(region)
    except Exception:
        img, box = _grab_pil(region)
    if img.mode != "RGB":
        img = img.convert("RGB")
    return Shot(image=img, left=box[0], top=box[1], width=img.width, height=img.height)


def downscale(img: Image.Image, max_width: int = 1280) -> Image.Image:
    if max_width <= 0 or img.width <= max_width:
        return img
    ratio = max_width / float(img.width)
    return img.resize((max_width, max(1, int(img.height * ratio))), Image.LANCZOS)


def to_base64(img: Image.Image, max_width: int = 1280, quality: int = 82) -> str:
    img = downscale(img.convert("RGB"), max_width)
    buf = io.BytesIO()
    try:
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    finally:
        buf.close()


def redact_edges(img: Image.Image, top_ratio: float = 0.08, bottom_ratio: float = 0.06) -> Image.Image:
    """云端视觉用：模糊窗口标题栏/地址栏/任务栏等整屏截图的边缘区域，减少账号与通知泄露。"""
    try:
        from PIL import ImageFilter, ImageDraw
        w, h = img.size
        out = img.copy()
        top = max(1, int(h * top_ratio))
        bottom = max(1, int(h * bottom_ratio))
        for box in ((0, 0, w, top), (0, h - bottom, w, h)):
            region = out.crop(box).filter(ImageFilter.GaussianBlur(16))
            out.paste(region, box)
        # 给模糊区打一层半透明纯色，避免细节仍可辨认
        draw = ImageDraw.Draw(out, "RGBA")
        draw.rectangle((0, 0, w, top), fill=(20, 30, 50, 120))
        draw.rectangle((0, h - bottom, w, h), fill=(20, 30, 50, 120))
        return out
    except Exception:
        return img



def crop(shot: Shot, box: Tuple[int, int, int, int]) -> Image.Image:
    """box 是截图内像素坐标 (x1,y1,x2,y2)。"""
    x1, y1, x2, y2 = box
    x1 = max(0, min(shot.width - 1, int(x1)))
    y1 = max(0, min(shot.height - 1, int(y1)))
    x2 = max(x1 + 1, min(shot.width, int(x2)))
    y2 = max(y1 + 1, min(shot.height, int(y2)))
    return shot.image.crop((x1, y1, x2, y2))

