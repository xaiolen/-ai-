# -*- coding: utf-8 -*-
"""商品流量分析页（骨架）。

后续在浏览器登录 TK 卖家后台后，由内置浏览器读取本店商品数据：
点击率、访客数、销量、GMV、转化率，并结合 TK 运营知识给出优化方向。
本轮先落地页面骨架、指标位与后台入口；数据拉取链路接入后填充真实数值。
"""
from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from typing import Any, Dict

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
                  bg="#245868", fg="#ffffff", activebackground=C["accent2"],
                  font=_font(10, "bold"), padx=16, pady=8, cursor="hand2").pack(side="left")

    def _open_seller_center(self) -> None:
        try:
            from .browser import browser
            browser().open("https://seller.tiktokglobalshop.com/", wait=18)
        except Exception as exc:
            self.advice_lbl.configure(text=f"打开卖家后台失败：{exc}")

    def on_show(self) -> None:
        """切到本页时回调；预留后续自动刷新。"""
        return None

    def refresh_metrics(self, data: Dict[str, Any]) -> None:
        """接入后台数据后调用：填充各指标卡。"""
        for key, lbl in self.metric_lbls.items():
            val = data.get(key)
            lbl.configure(text="—" if val in (None, "") else str(val), fg=C["text"])
        advice = data.get("advice")
        if advice:
            self.advice_lbl.configure(text=str(advice), fg=C["text"])
