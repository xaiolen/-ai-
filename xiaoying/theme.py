# -*- coding: utf-8 -*-
"""磨砂玻璃主题（冷灰蓝）：slate 底色托浅玻璃面板，细亮边框、深色文字，品牌蓝绿保留作强调。

电商大屏首页（主工作台）另有深青蓝大屏配色，不走这套；
选品、商品库、利润、流量、流程自动化、对话浮窗与浏览器壳共用这套 C。
"""
from __future__ import annotations

import tkinter.font as tkfont

C = {
    # 玻璃风：中冷灰蓝作底，面板是更浅的磨砂玻璃，内凹输入框再深一档，文字保持高对比。
    "bg": "#5E7077",
    "panel": "#D9E4E7",
    "panel2": "#C6D5D9",
    "line": "#AEBFC6",
    "text": "#18262D",
    "sub": "#3E535B",
    "accent": "#2E6E84",
    "accent2": "#245868",
    "ok": "#168A4A",
    "warn": "#B97312",
    "err": "#C23A3A",
    "ai": "#2E6E84",
    "danger_bg": "#F6DADA",
    "danger_fg": "#C23A3A",
    "log_bg": "#D3E0E4",
    "log_fg": "#2E424A",
    "shadow": "#9FB6BD",
    "border": "#9FB6BD",
    "hover": "#CDDDE1",
    "nav": "#18262D",
}


def pick_family() -> str:
    """优先中文黑体，避免方块字。"""
    try:
        fams = set(tkfont.families())
    except Exception:
        fams = set()
    for name in (
        "Microsoft YaHei UI",
        "Microsoft YaHei",
        "PingFang SC",
        "Noto Sans CJK SC",
        "Source Han Sans SC",
        "WenQuanYi Micro Hei",
        "Segoe UI",
        "DejaVu Sans",
    ):
        if name in fams:
            return name
    return "TkDefaultFont"


def apply(root) -> dict:
    fam = pick_family()
    # 统一放大一档：9→10、10→11，配合更大的行距，减少“老旧工具感”
    sizes = {
        "title": 18,
        "h2": 14,
        "body": 12,
        "small": 11,
        "mono": 11,
        "tiny": 10,
    }
    root.configure(bg=C["bg"])
    try:
        # 让 Tk 的点字号跟随系统 DPI，再轻微放大一档，整体文字不那么费眼
        dpi = float(root.winfo_fpixels("1i")) or 96.0
        root.tk.call("tk", "scaling", (dpi / 72.0) * 1.08)
    except Exception:
        pass
    try:
        root.option_add("*Font", (fam, sizes["body"]))
        root.option_add("*Label.Font", (fam, sizes["body"]))
        root.option_add("*Button.Font", (fam, sizes["body"]))
    except Exception:
        pass
    style_cfg = {
        "TFrame": {"background": C["bg"]},
        "Panel.TFrame": {"background": C["panel"]},
        "Panel2.TFrame": {"background": C["panel2"]},
        "TLabel": {"background": C["bg"], "foreground": C["text"]},
        "Panel.TLabel": {"background": C["panel"], "foreground": C["text"]},
        "Sub.TLabel": {"foreground": C["sub"], "background": C["panel"]},
        "Title.TLabel": {"font": (fam, sizes["title"], "bold")},
        "H2.TLabel": {"font": (fam, sizes["h2"], "bold")},
        "Small.TLabel": {"font": (fam, sizes["small"]), "foreground": C["sub"]},
        "TCheckbutton": {"background": C["panel"], "foreground": C["text"]},
        "TButton": {"font": (fam, sizes["body"])},
        "TEntry": {"fieldbackground": C["panel2"], "foreground": C["text"],
                   "insertbackground": C["text"], "borderwidth": 0},
        "TCombobox": {"fieldbackground": C["panel2"], "foreground": C["text"],
                      "background": C["panel2"], "arrowcolor": C["sub"]},
    }
    return {"family": fam, "sizes": sizes, "style_cfg": style_cfg}
