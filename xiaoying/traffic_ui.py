# -*- coding: utf-8 -*-
"""商品流量分析页（骨架）。

后续在浏览器登录 TK 卖家后台后，由内置浏览器读取本店商品数据：
点击率、访客数、销量、GMV、转化率，并结合 TK 运营知识给出优化方向。
本轮先落地页面骨架、指标位与后台入口；数据拉取链路接入后填充真实数值。
"""
from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from typing import Any, Dict, List

from . import theme

C = theme.C
FAM = theme.pick_family()
_FONTS: Dict[tuple, Any] = {}

# 待接入的核心指标：key -> 展示名 / 口径说明
METRICS = [
    ("ctr", "点击率", "商品曝光 → 点击"),
    ("visitors", "访客数", "进店访客"),
    ("sales", "销量", "成交件数"),
    ("gmv", "GMV", "成交金额"),
    ("cvr", "转化率", "点击 → 成交"),
]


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


class TrafficPage(tk.Frame):
    """商品流量分析：占位指标卡 + TK 后台入口 + 优化方向预留位。"""

    def __init__(self, master: tk.Misc, on_back=None) -> None:
        super().__init__(master, bg=C["bg"])
        self.on_back = on_back
        self.metric_lbls: Dict[str, tk.Label] = {}
        self._build()

    def _build(self) -> None:
        head = tk.Frame(self, bg=C["bg"])
        head.pack(fill="x", padx=18, pady=(16, 6))
        tk.Label(head, text="商品流量分析", bg=C["bg"], fg=C["text"],
                 font=_font(20, "bold")).pack(side="left")
        right = tk.Frame(head, bg=C["bg"])
        right.pack(side="right")
        if self.on_back:
            tk.Button(right, text="←  返回选品", command=self.on_back, bd=0,
                      bg=C["bg"], fg=C["accent"], activebackground=C["hover"],
                      font=_font(10), cursor="hand2").pack(side="right")

        tk.Label(self, text="登录 TK 卖家后台后，自动拉取本店商品的点击率、访客、销量、GMV、转化率，并给出优化方向。",
                 bg=C["bg"], fg=C["sub"], font=_font(10), justify="left",
                 wraplength=760).pack(anchor="w", padx=18, pady=(2, 6))

        # 指标卡网格
        cards = tk.Frame(self, bg=C["bg"])
        cards.pack(fill="x", padx=18, pady=(6, 8))
        for i, (key, title, note) in enumerate(METRICS):
            card = tk.Frame(cards, bg=C["panel"], highlightthickness=1,
                            highlightbackground=C["line"])
            card.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 8, 0))
            cards.columnconfigure(i, weight=1)
            tk.Label(card, text=title, bg=C["panel"], fg=C["sub"],
                     font=_font(9, "bold")).pack(anchor="w", padx=12, pady=(8, 0))
            lbl = tk.Label(card, text="待接入", bg=C["panel"], fg=C["sub"],
                           font=_font(16, "bold"))
            lbl.pack(anchor="w", padx=12)
            tk.Label(card, text=note, bg=C["panel"], fg=C["sub"],
                     font=_font(8)).pack(anchor="w", padx=12, pady=(0, 8))
            self.metric_lbls[key] = lbl

        # 趋势图：按参考大屏那种"发光面积线"画，银白版；没数据就先画空态基线
        trend = tk.Frame(self, bg=C["panel"], highlightthickness=1,
                         highlightbackground=C["line"])
        trend.pack(fill="x", padx=18, pady=(0, 8))
        top = tk.Frame(trend, bg=C["panel"])
        top.pack(fill="x", padx=14, pady=(10, 0))
        tk.Label(top, text="近 7 天流量趋势", bg=C["panel"], fg=C["text"],
                 font=_font(11, "bold")).pack(side="left")
        self.trend_note = tk.Label(top, text="接入后台后自动画", bg=C["panel"],
                                   fg=C["sub"], font=_font(9))
        self.trend_note.pack(side="right")
        self.trend = tk.Canvas(trend, bg=C["panel"], height=150,
                               highlightthickness=0, bd=0)
        self.trend.pack(fill="x", padx=14, pady=(4, 12))
        self.trend.bind("<Configure>", lambda _e: self._draw_trend())
        self._trend_pts: List[float] = []

        # 优化方向预留位
        adv = tk.Frame(self, bg=C["panel"], highlightthickness=1,
                       highlightbackground=C["line"])
        adv.pack(fill="both", expand=True, padx=18, pady=(6, 8))
        tk.Label(adv, text="优化方向", bg=C["panel"], fg=C["sub"],
                 font=_font(10, "bold")).pack(anchor="w", padx=14, pady=(10, 0))
        self.advice_lbl = tk.Label(adv, text="拉取后台数据后，小莹会结合类目与平台规则给出选品与投放优化建议。",
                                    bg=C["panel"], fg=C["sub"], font=_font(9),
                                    justify="left", wraplength=760)
        self.advice_lbl.pack(anchor="w", padx=14, pady=(6, 12))

        bar = tk.Frame(self, bg=C["bg"])
        bar.pack(fill="x", padx=18, pady=(0, 12))
        tk.Button(bar, text="连接 TK 卖家后台", command=self._open_seller_center, bd=0,
                  bg="#1A2026", fg="#ffffff", activebackground=C["accent2"],
                  font=_font(10, "bold"), padx=16, pady=8, cursor="hand2").pack(side="left")

    def _open_seller_center(self) -> None:
        """内置浏览器首启要 2~4 秒，放后台起，页面不冻。"""
        import threading
        self.advice_lbl.configure(text="正在启动内置浏览器…")

        def work():
            ok, msg = False, ""
            try:
                from .browser import browser
                r = browser().open("https://seller.tiktokglobalshop.com/", wait=18)
                ok = bool(r.get("ok"))
                msg = "" if ok else str(r.get("error") or "")
            except Exception as exc:
                msg = str(exc)

            def done():
                self.advice_lbl.configure(
                    text="内置浏览器已打开卖家后台" if ok else f"打开卖家后台失败：{msg}")
            try:
                self.after(0, done)
            except Exception:
                pass

        threading.Thread(target=work, daemon=True, name="open-seller-center").start()

    def _draw_trend(self) -> None:
        """画趋势：有数据画发光面积线（参考图那种），没数据画虚线基线。"""
        cv = getattr(self, "trend", None)
        if cv is None:
            return
        w = max(120, cv.winfo_width())
        h = max(90, cv.winfo_height())
        cv.delete("all")
        pad_l, pad_r, pad_t, pad_b = 34, 12, 10, 20
        x0, y0, x1, y1 = pad_l, pad_t, w - pad_r, h - pad_b
        # 网格
        for i in range(5):
            yy = y0 + (y1 - y0) * i / 4.0
            cv.create_line(x0, yy, x1, yy, fill="#E3E7EC")
        days = ["7天前", "6天前", "5天前", "4天前", "3天前", "前天", "昨天"]
        step = (x1 - x0) / max(1, len(days) - 1)
        for i, d in enumerate(days):
            cv.create_text(x0 + step * i, y1 + 10, text=d, fill=C["sub"],
                           font=_font(8), anchor="center")
        pts = list(getattr(self, "_trend_pts", []) or [])
        if len(pts) < 2:
            # 空态：一条虚的基准线 + 一句说明，不假装有数据
            for xx in range(x0, x1, 8):
                cv.create_line(xx, (y0 + y1) / 2.0, xx + 4, (y0 + y1) / 2.0,
                               fill="#D5DBE2")
            cv.create_text((x0 + x1) / 2.0, (y0 + y1) / 2.0 - 16,
                           text="还没有店铺流量数据 · 绑定店铺后逐日画出来",
                           fill=C["sub"], font=_font(9), anchor="center")
            return
        vmax = max(pts) or 1.0
        vmin = min(pts)
        span = max(1e-6, vmax - vmin)
        coords = []
        for i, v in enumerate(pts[-7:]):
            xx = x0 + (x1 - x0) * i / max(1, len(pts[-7:]) - 1)
            yy = y1 - (y1 - y0) * ((v - vmin) / span * 0.86 + 0.07)
            coords.append((xx, yy))
        # 面积：三层叠画做出发光渐变（Tk 没有渐变填充）
        for k, alpha_col in ((3, "#E7EBF0"), (2, "#EEF1F5"), (1, "#F5F7F9")):
            poly = [coords[0][0], y1]
            for xx, yy in coords:
                poly += [xx, yy]
            poly += [coords[-1][0], y1]
            cv.create_polygon(poly, fill=alpha_col, outline="", smooth=True)
        cv.create_line([c for xy in coords for c in xy], fill="#2C343C",
                       width=2, smooth=True)
        for xx, yy in coords:
            cv.create_oval(xx - 2.5, yy - 2.5, xx + 2.5, yy + 2.5,
                           fill="#FFFFFF", outline="#2C343C", width=1)
        cv.create_text(x0 - 6, coords[-1][1], text=f"{vmax:g}", fill=C["sub"],
                       font=_font(8), anchor="e")

    def on_show(self) -> None:
        """切到本页时回调；预留后续自动刷新。"""
        return None

    def refresh_metrics(self, data: Dict[str, Any]) -> None:
        """接入后台数据后调用：填充各指标卡。"""
        for key, lbl in self.metric_lbls.items():
            val = data.get(key)
            lbl.configure(text="—" if val in (None, "") else str(val), fg=C["text"])
        trend = data.get("trend")
        if isinstance(trend, (list, tuple)) and trend:
            try:
                self._trend_pts = [float(v) for v in trend]
                self._draw_trend()
                self.trend_note.configure(text="近 7 天 · 已接入")
            except Exception:
                pass
        advice = data.get("advice")
        if advice:
            self.advice_lbl.configure(text=str(advice), fg=C["text"])
