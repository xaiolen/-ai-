# -*- coding: utf-8 -*-
"""浅色（纯白底）主题：纯白背景、浅灰面板、深灰文字，品牌靛蓝保留作强调，Windows / macOS / Linux 同一套配色。

工作台、半自动选品、利润测算、流程自动化共用这套 C；
浏览器原生壳和 HTML 首页另有自己的定义，保持同一套冷蓝。
"""
from __future__ import annotations

import tkinter.font as tkfont

C = {
    # 浅色（纯白底）主题：主背景纯白，面板浅灰，文字深灰，品牌蓝保留作强调。
    "bg": "#FFFFFF",
    "panel": "#F5F7FB",
    "panel2": "#EAEFF7",
    "line": "#D6DEEC",
    "text": "#1E2536",
    "sub": "#5C6B86",
    "accent": "#3E5C9E",
    "accent2": "#2E4A82",
    "ok": "#16A34A",
    "warn": "#D97706",
    "err": "#DC2626",
    "ai": "#3E5C9E",
    "danger_bg": "#FDECEC",
    "danger_fg": "#DC2626",
    "log_bg": "#F2F5FA",
    "log_fg": "#3A475E",
    "shadow": "#D9DEE8",
    "border": "#C2CEE0",
    "hover": "#DCE6F5",
    "nav": "#1E2536",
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
