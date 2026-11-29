# -*- coding: utf-8 -*-
"""真实地球渲染：Blue Marble 日面 + 夜灯 + 晨昏线 + 大气边缘光。

思路
----
Tk 画布没法逐像素着色，所以这里用 numpy 做正交投影：
每个像素固定对应球面上一点（lat/lon 只在自转时整体平移），
所以几何索引只算一次，之后每帧只做「按经度平移贴图 + 光照点乘」。

- 日面：Earth Blue Marble（1024×512 等经纬贴图）
- 夜面：Earth at Night（城市灯光）
- 光照：固定太阳方向做 Lambert 点乘，晨昏线两侧做软过渡
- 边缘：贴近球缘做一层淡蓝大气光

统一入口：
    from .earth_render import renderer
    img = renderer.frame(rot_deg=120.0, size=260)   # 返回 PIL.Image（RGBA）
"""
from __future__ import annotations

import os
import threading
from typing import Optional

import numpy as np

_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "earth_data")
_DAY = os.path.join(_DATA_DIR, "earth_day.jpg")
_NIGHT = os.path.join(_DATA_DIR, "earth_night.jpg")

# 太阳方向（世界坐标，单位向量）：偏右前上，让亚洲一侧多受光
_SUN = np.array([0.62, 0.28, 0.73], dtype=np.float32)
_SUN /= np.linalg.norm(_SUN)


class EarthRenderer:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._day: Optional[np.ndarray] = None
        self._night: Optional[np.ndarray] = None
        self._cache_key = None
        self._cache_img = None
        self._geo_key = None
        self._geo = None
        self._failed = False

    # ---------------------------------------------------------------- 贴图
    def ready(self) -> bool:
        """贴图是否已就位（没有贴图就让大屏退回点阵球）。"""
        try:
            with self._lock:
                if self._day is None:
                    self._load()
                return self._day is not None
        except Exception:
            return False

    def _load(self) -> None:
        if self._failed:
            return
        try:
            from PIL import Image
            if not (os.path.exists(_DAY) and os.path.exists(_NIGHT)):
                self._failed = True
                return
            day = Image.open(_DAY).convert("RGB").resize((1024, 512), Image.LANCZOS)
            night = Image.open(_NIGHT).convert("RGB").resize((1024, 512), Image.LANCZOS)
            self._day = np.asarray(day, dtype=np.float32) / 255.0
            # 夜灯提亮一点，否则缩到 260px 就看不出城市
            self._night = np.clip(np.asarray(night, dtype=np.float32) / 255.0 * 1.9, 0.0, 1.0)
        except Exception:
            self._failed = True
            self._day = None
            self._night = None

    # ---------------------------------------------------------------- 几何
    def _geometry(self, size: int):
        if self._geo_key == size and self._geo is not None:
            return self._geo
        s = int(size)
        yy, xx = np.mgrid[0:s, 0:s].astype(np.float32)
        cx = (s - 1) / 2.0
        nx = (xx - cx) / (s * 0.5 - 1.0) * 1.0     # -1..1
        ny = (cx - yy) / (s * 0.5 - 1.0) * 1.0
        d2 = nx * nx + ny * ny
        inside = d2 <= 1.0
        z = np.sqrt(np.clip(1.0 - d2, 0.0, 1.0))
        lat = np.arcsin(np.clip(ny, -1.0, 1.0))
        lon0 = np.arctan2(nx, z)                    # 屏幕经度，未加自转
        u = np.mod(lon0 / (2.0 * np.pi) + 0.5, 1.0)  # 0..1 横向
        v = np.mod(0.5 - lat / np.pi, 1.0)           # 0..1 纵向
        geo = {
            "size": s, "inside": inside, "nx": nx, "ny": ny, "nz": z,
            "u": u, "v": v, "d2": d2,
            "u_idx": (u * 1023.0).astype(np.int32),
            "v_idx": (v * 511.0).astype(np.int32),
            # 每个像素的世界法向分量（绕 y 轴旋转时用）
            "edge": np.clip((d2 - 0.82) / 0.18, 0.0, 1.0),
        }
        self._geo_key = s
        self._geo = geo
        return geo

    # ---------------------------------------------------------------- 渲染
    def frame(self, rot_deg: float, size: int = 260):
        """按自转角渲染一帧，返回 RGBA 的 PIL.Image；贴图缺失返回 None。"""
        with self._lock:
            if self._day is None:
                self._load()
            if self._day is None or self._night is None:
                return None
            key = (int(size), round(float(rot_deg) / 1.2))
            if key == self._cache_key and self._cache_img is not None:
                return self._cache_img
            try:
                img = self._render(float(rot_deg), int(size))
            except Exception:
                return None
            self._cache_key = key
            self._cache_img = img
            return img

    def _render(self, rot_deg: float, size: int):
        from PIL import Image
        geo = self._geometry(size)
        th = np.deg2rad(rot_deg)
        # 贴图横坐标平移：把 lon 索引搬到自转后的位置
        shift = int(round((th / (2.0 * np.pi)) * 1024.0))
        day = np.roll(self._day, shift, axis=1)
        night = np.roll(self._night, shift, axis=1)
        ui = geo["u_idx"]
        vi = geo["v_idx"]
        day_c = day[vi, ui]           # H×W×3
        night_c = night[vi, ui]

        # 光照：世界坐标法向点乘太阳
        nx, ny, nz = geo["nx"], geo["ny"], geo["nz"]
        xw = nx * np.cos(th) + nz * np.sin(th)
        zw = -nx * np.sin(th) + nz * np.cos(th)
        lam = xw * _SUN[0] + ny * _SUN[1] + zw * _SUN[2]
        shade = np.clip(lam, 0.0, 1.0)
        # 晨昏线软过渡：0.06 宽度内插值
        shade = np.clip((shade - 0.02) / 0.20, 0.0, 1.0)
        shade3 = shade[..., None]
        lit = np.clip(day_c * (0.30 + 0.86 * shade3), 0.0, 1.0)

        # 夜灯只在暗面出现，且随亮度淡出
        night_w = np.clip(1.0 - shade * 1.6, 0.0, 1.0)[..., None]
        night_glow = night_c * night_w
        rgb = np.clip(lit + night_glow * 1.15, 0.0, 1.0)

        # 大气边缘光：贴边一圈偏蓝，模拟大气散射
        edge = geo["edge"][..., None]
        atmo = np.array([0.18, 0.42, 0.85], dtype=np.float32)
        rgb = np.clip(rgb + atmo * (edge ** 2.2) * 0.55, 0.0, 1.0)

        # 外圈暗角，让球更“圆”
        vign = np.clip((geo["d2"] - 0.55) / 0.45, 0.0, 1.0)[..., None]
        rgb = np.clip(rgb * (1.0 - 0.55 * vign ** 2), 0.0, 1.0)

        arr = np.zeros((size, size, 4), dtype=np.uint8)
        arr[..., :3] = (rgb * 255.0).astype(np.uint8)
        alpha = np.where(geo["inside"], 255, 0).astype(np.uint8)
        # 边缘 1.5px 羽化，避免锯齿
        feather = np.clip((1.0 - geo["d2"]) / 0.035, 0.0, 1.0)
        alpha = (alpha * feather).astype(np.uint8)
        arr[..., 3] = alpha

        # 球外那圈大气辉光：贴图外 16% 半径内淡蓝渐隐
        d = np.sqrt(geo["d2"])
        halo = (d > 1.0) & (d <= 1.14)
        if halo.any():
            g = np.clip(1.0 - (d[halo] - 1.0) / 0.14, 0.0, 1.0)
            arr[halo, :3] = (atmo * 255.0 * (0.35 + 0.65 * g[:, None])).astype(np.uint8)
            arr[halo, 3] = (255.0 * (g ** 2.2) * 0.62).astype(np.uint8)
        return Image.fromarray(arr, "RGBA")


renderer = EarthRenderer()
