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
    # 页面底：深青墨（和大屏同一套夜色，四页不再各穿一件衣服）
    "bg": "#0B161D",
    # 面板：比底色亮一档的深青
    "panel": "#12242E",
    # 输入框 / 内凹块：比面板再深一档，靠描边区分
    "panel2": "#0E1E27",
    # 分隔线 / 描边
    "line": "#1D3A47",
    "text": "#E6F1F5",
    "sub": "#8AA5B2",
    # 强调色：青绿（和大屏波面、环形表同色系）
    "accent": "#2FD3C0",
    "accent2": "#0FA8A0",
    "ok": "#3DDC97",
    "warn": "#F2B544",
    "err": "#FF7A7A",
    "ai": "#2FD3C0",
    "danger_bg": "#3A1D1F",
    "danger_fg": "#FF9A9A",
    "log_bg": "#0D1B23",
    "log_fg": "#B6CBD6",
    "shadow": "#061017",
    "border": "#24485A",
    "hover": "#18323F",
    "nav": "#081016",
    # 金属灰在暗色里改成“青灰”，用于描边和分隔
    "silver": "#2A4552",
    "silver_hi": "#5C7F8E",
    "metal": "#3A5A69",
    "metal_dark": "#20333D",
    # 选中/标签底色
    "chip": "#16303C",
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
