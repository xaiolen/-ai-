# -*- coding: utf-8 -*-
"""银白玻璃主题：浅银底 + 白玻璃面板 + 金属高光 + 柔和阴影。

设计口径（对着参考片里那套极简银白视觉）：
- 页面底是一层很浅的银灰渐变，不是纯白一片；卡片比底色更白，靠"更白 + 更亮的边 + 更深的投影"浮起来；
- 面板不做死白，取带一点冷调的 #F6F7F9，叠上玻璃高光才有质感；
- 文字用近黑灰，副标题用冷灰，强调色用石墨黑（银色系里，深色按钮才显高级，不再用青蓝）；
- 阴影改成偏冷的蓝灰，柔、散、贴边，不要硬黑边。

电商数据大屏（首页）另有深青蓝大屏配色，不走这套；其余页面共用这套 C。
"""
from __future__ import annotations

import tkinter.font as tkfont

C = {
    # 页面底：浅银灰
    "bg": "#E6E9ED",
    # 玻璃面板：带冷调的白，比底色亮一档
    "panel": "#F6F7F9",
    # 输入框 / 内凹块：纯白，靠边框和内阴影区分
    "panel2": "#FFFFFF",
    # 分隔线 / 描边
    "line": "#D5DBE2",
    "text": "#12171C",
    "sub": "#5A6672",
    # 强调色：石墨黑（按钮、链接、选中态）
    "accent": "#2C343C",
    "accent2": "#1A2026",
    "ok": "#1F7A4C",
    "warn": "#9A6414",
    "err": "#B03A3A",
    "ai": "#2C343C",
    "danger_bg": "#FBE7E7",
    "danger_fg": "#B03A3A",
    "log_bg": "#F1F3F6",
    "log_fg": "#3C4854",
    "shadow": "#C2C9D1",
    "border": "#C9D0D8",
    "hover": "#FFFFFF",
    "nav": "#1A2026",
    # 银色系专用：金属灰、亮银、暗银
    "silver": "#CBD3DA",
    "silver_hi": "#FFFFFF",
    "metal": "#98A3AD",
    "metal_dark": "#6E7985",
    # 选中/标签底色（比 panel 略深一格，落在白玻璃上看得见）
    "chip": "#EDF0F4",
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
