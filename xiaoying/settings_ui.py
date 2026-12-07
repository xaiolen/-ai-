# -*- coding: utf-8 -*-
"""设置 · 银白玻璃弹窗（对齐豆包那套操作习惯）。

布局：左边一列「图标 + 名称」导航，右边是行式设置项（图标 + 标题/说明 + 右侧控件）。
点右侧带 ▾ 的行就地下拉，选完即时反映；最后点「保存并应用」才落盘。

配置字段沿用原来的，不新增、不改名。
"""
from __future__ import annotations

import tkinter as tk

from . import endpoints, theme
from . import smooth_scroll as smooth

C = theme.C


def F(size, weight="normal"):
    return (theme.pick_family(), int(size), str(weight))


# ---------------------------------------------------------------- 小组件
class Switch(tk.Canvas):
    """胶囊开关：开=石墨色滑块在右，关=灰滑块在左。"""

    W, H = 52, 28

    def __init__(self, parent, var: tk.BooleanVar, on_change=None):
        super().__init__(parent, width=self.W, height=self.H, bd=0,
                         highlightthickness=0, bg=C["panel"], cursor="hand2")
        self._var = var
        self._on = bool(var.get())
        self._cb = on_change
        self._draw()
        self.bind("<Button-1>", self._click)

    def _draw(self):
        self.delete("all")
        track = C["accent"] if self._on else "#C9D0D8"
        self.create_oval(2, 6, 24, 24, fill=track, outline="")
        self.create_oval(self.W - 24, 6, self.W - 2, 24, fill=track, outline="")
        self.create_rectangle(13, 6, self.W - 13, 24, fill=track, outline="")
        x = self.W - 15 if self._on else 15
        self.create_oval(x - 10, 4, x + 10, 24, fill="#FFFFFF", outline="#E2E6EA")

    def _click(self, _e=None):
        self._on = not self._on
        self._var.set(self._on)
        self._draw()
        if self._cb:
            self._cb()


def pill(parent, text, command=None, accent=False):
    """行右侧的可点胶囊：白底细边，鼠标悬停变浅灰。"""
    bg = C["accent"] if accent else C["panel2"]
    fg = "#FFFFFF" if accent else C["text"]
    w = tk.Label(parent, text=text, bg=bg, fg=fg, font=F(10),
                 padx=12, pady=6, cursor="hand2", anchor="w",
                 highlightthickness=1,
                 highlightbackground=C["accent"] if accent else C["line"])
    if command:
        w.bind("<Button-1>", lambda _e: command())
        w.bind("<Enter>", lambda _e: w.configure(bg=C["accent2"] if accent else C["chip"]))
        w.bind("<Leave>", lambda _e: w.configure(bg=bg))
    return w


button = pill


class Menu:
    """就地小下拉：原生菜单，点行右侧控件在它下面弹出，选完就收。"""

    @staticmethod
    def open(anchor: tk.Misc, items, on_pick, current=None):
        m = tk.Menu(anchor, tearoff=0, bg=C["panel2"], fg=C["text"],
                    activebackground=C["chip"], activeforeground=C["text"],
                    bd=1, relief="solid")
        for label, val in items:
            mark = "✓ " if current is not None and val == current else "   "
            m.add_command(label=mark + label,
                          command=(lambda l=label, v=val: on_pick(l, v)))
        x = anchor.winfo_rootx()
        y = anchor.winfo_rooty() + anchor.winfo_height() + 2
        try:
            m.tk_popup(x, y)
        finally:
            try:
                m.grab_release()
            except Exception:
                pass
        return m


class IconBox(tk.Canvas):
    """28px 圆角图标块：底色浅灰，里面一个字形，尺寸固定不被裁。"""

    def __init__(self, parent, glyph, size=28, tint=None):
        super().__init__(parent, width=size, height=size, bd=0,
                         highlightthickness=0, bg=C["panel"])
        self._g = glyph
        self._n = size
        self._tint = tint or C["chip"]
        self._draw()
        self.bind("<Configure>", lambda _e: self._draw())

    def _draw(self):
        self.delete("all")
        n = self._n
        r = max(6, n // 4)
        self._round(1, 1, n - 1, n - 1, r, fill=self._tint, outline="")
        if self._g:
            self.create_text(n // 2, n // 2 + 1, text=self._g, fill=C["text"],
                             font=(theme.pick_family(), max(9, int(n * 0.42)), "bold"))

    def _round(self, x1, y1, x2, y2, r, **kw):
        self.create_rectangle(x1 + r, y1, x2 - r, y2, **kw)
        self.create_rectangle(x1, y1 + r, x2, y2 - r, **kw)
        for cx, cy in ((x1, y1), (x2 - 2 * r, y1), (x1, y2 - 2 * r), (x2 - 2 * r, y2 - 2 * r)):
            self.create_oval(cx, cy, cx + 2 * r, cy + 2 * r, **kw)


class ScrollBox(tk.Frame):
    """只在不装不下的时候才显示细滚动条；滚轮绑到所有子控件上。"""

    def __init__(self, parent):
        super().__init__(parent, bg=C["panel"])
        self._bar_on = None
        self.canvas = tk.Canvas(self, bg=C["panel"], highlightthickness=0)
        self.vs = tk.Scrollbar(self, orient="vertical", width=8,
                               command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._on_set)
        smooth.bind_scrollbar(self.canvas, self.vs)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=C["panel"])
        self._win = self.canvas.create_window(0, 0, anchor="nw", window=self.body)
        self.body.bind("<Configure>", self._inner_cfg)
        self.canvas.bind("<Configure>", self._outer_cfg)
        self._wheel_on(self.canvas)

    def _on_set(self, lo, hi):
        # 这个回调每滚一帧都跑一次。以前在里面无脑 pack/pack_forget 滚动条，
        # 等于每帧让 Tk 重新排一次版（实测单步 4ms 起步、尖峰 26ms）。
        # 现在只在"该不该显示"真的变化时才动几何。
        at_edge = float(lo) <= 0.001 and float(hi) >= 0.999
        want = not at_edge
        if want != self._bar_on:
            self._bar_on = want
            if want:
                self.vs.pack(side="right", fill="y", pady=6)
            else:
                self.vs.pack_forget()
        self.vs.set(lo, hi)

    def _inner_cfg(self, _e=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _outer_cfg(self, e):
        self.canvas.itemconfigure(self._win, width=e.width)
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _wheel(self, e):
        # 同一个事件会从控件一路冒泡到窗口，两级都绑着这只处理一次，否则一格滚动跑两次
        if getattr(self, "_last_evt", None) is e:
            return
        self._last_evt = e
        first, last = self.canvas.yview()
        if first <= 0.001 and last >= 0.999:
            return
        delta = getattr(e, "delta", 0) or 0
        if not delta:                       # X11 / 部分触控板发 Button-4、Button-5
            delta = 120 if int(getattr(e, "num", 0) or 0) == 4 else -120
        steps = int(-1 * (delta / 120)) * 2
        if steps == 0:
            return
        if smooth.scroll(self.canvas, steps):
            return
        self.canvas.yview_scroll(steps, "units")

    def _wheel_on(self, w):
        try:
            w.bind("<MouseWheel>", self._wheel, add="+")
        except Exception:
            pass

    def bind_wheel_all(self):
        if not self.body.winfo_exists():
            return
        stack = [self.body]
        while stack:
            w = stack.pop()
            self._wheel_on(w)
            stack.extend(w.winfo_children())


class Row(tk.Frame):
    """一行设置：图标 + 标题/说明 + 右侧控件。

    control 传「工厂函数」而不是控件本身，这样控件的父级才是这一行，
    pack 才会贴在行内右侧（之前传控件会出现控件飞到页面底部的问题）。
    """

    def __init__(self, parent, icon, title, sub="", control=None, height=60):
        super().__init__(parent, bg=C["panel"], height=height)
        self.pack(fill="x")
        self.pack_propagate(False)
        chip = IconBox(self, icon)
        chip.pack(side="left", padx=(16, 12))
        mid = tk.Frame(self, bg=C["panel"])
        mid.pack(side="left", fill="both", expand=True, pady=10)
        tk.Label(mid, text=title, bg=C["panel"], fg=C["text"], font=F(10, "bold"),
                 anchor="w").pack(fill="x")
        if sub:
            tk.Label(mid, text=sub, bg=C["panel"], fg=C["sub"], font=F(9),
                     anchor="w", justify="left", wraplength=330).pack(fill="x")
        if callable(control):
            ctl = control(self)
            if ctl is not None:
                ctl.pack(side="right", padx=(8, 16))


def sep(parent):
    tk.Frame(parent, bg=C["line"], height=1).pack(fill="x", padx=16, pady=2)


def group(parent, text):
    tk.Label(parent, text=text, bg=C["panel"], fg=C["sub"], font=F(9, "bold"),
             anchor="w").pack(fill="x", padx=22, pady=(14, 4))


# ---------------------------------------------------------------- 主弹窗
class SettingsWindow(tk.Toplevel):
    NAV = (
        ("model", "◈", "模型与端点", "AI 走哪台机器、用哪个模型"),
        ("ui", "◐", "界面与体验", "外观、鼠标、启动方式"),
        ("keys", "⌘", "快捷键", "常用动作一键到手，都能改"),
        ("data", "▦", "数据与采集", "什么时候才真的去抓数据"),
        ("profit", "％", "利润口径", "成本假设、净利率下限"),
        ("tool", "⚒", "连接与工具", "浏览器、Excel、缓存"),
        ("about", "ⓘ", "关于与维护", "版本、自检、模型库"),
    )

    def __init__(self, app):
        parent = getattr(app, "_workbench", None)
        if not (parent is not None and getattr(parent, "winfo_exists", lambda: False)()):
            parent = app
        super().__init__(parent)
        self.app = app
        self.cfg = app.cfg
        self.title("设置 · 小莹")
        self.configure(bg=C["panel"])
        self.resizable(False, False)
        W, H = 1040, 700
        try:
            parent.update_idletasks()
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            pw, ph = parent.winfo_width(), parent.winfo_height()
            self.geometry(f"{W}x{H}+{px + max(0, (pw - W) // 2)}"
                          f"+{py + max(0, (ph - H) // 3)}")
        except Exception:
            self.geometry(f"{W}x{H}")
        self.transient(parent)
        try:
            self.grab_set()
            self.lift()
            self.focus_force()
        except Exception:
            pass

        from . import model_profiles
        self._mp = model_profiles
        self._names = model_profiles.names(self.cfg)
        try:
            from .app import PROFILE_TITLES as _TITLES
        except Exception:
            _TITLES = {}
        self._labels = {n: _TITLES.get(n, n) for n in self._names}
        self.active = str(self.cfg.get("active_profile") or "A")
        self._read_profile_into_vars()

        ui = self.cfg.get("ui") or {}
        self.hide_cursor = tk.BooleanVar(value=bool(ui.get("hide_system_cursor", False)))
        self.start_mode = tk.StringVar(value=str(ui.get("start_mode") or "ball"))
        self.quiet = tk.BooleanVar(value=bool(ui.get("no_idle_work", True)))
        sel = self.cfg.get("model_selection") or {}
        self.auto_pick = tk.BooleanVar(value=bool(sel.get("auto", True))
                                       and not sel.get("locked", False))
        self.portable = tk.BooleanVar(value=bool((self.cfg.get("llm") or {})
                                                 .get("secret_portable", False)))
        # 快捷键：改完先在内存里，点保存才落盘并重绑。
        from . import hotkeys
        self._keys = hotkeys.keys_of(self.cfg)
        try:
            self.report_days = int((self.cfg.get("reports") or {}).get("days") or 7)
        except Exception:
            self.report_days = 7
        try:
            from .data_source import strict_gate
            self.strict = tk.BooleanVar(value=bool(strict_gate()))
        except Exception:
            self.strict = tk.BooleanVar(value=False)

        self._build(W, H)
        self._show("model")
        self.bind("<Escape>", lambda _e: self.destroy())
        # 兜底：滚轮落在任何子控件上都能滚当前页。
        # 只靠给每个行控件绑 <MouseWheel> 靠不住——行是动态重建的，漏绑一个就"滚不动"，
        # 而且用户根本不知道该把指针放到哪。绑在窗口上，靠 Tk 的 bindtags 传播接住。
        self.bind("<MouseWheel>", self._wheel_anywhere, add="+")
        self.bind("<Button-4>", self._wheel_anywhere, add="+")
        self.bind("<Button-5>", self._wheel_anywhere, add="+")

    def _read_profile_into_vars(self):
        prof = self._mp.get(self.cfg, self.active)
        ep = prof.get("endpoints") or {}
        self.ep = {}
        for task in ("ground", "vision", "chat"):
            e = ep.get(task) or {}
            self.ep[task] = {"url": str(e.get("base_url") or prof.get("base_url") or ""),
                             "model": str(e.get("model") or "")}
        self.api_key = str(prof.get("api_key") or "")
        self.timeout = str(prof.get("timeout") or 120)

    # -------------------------------------------------- 结构
    def _build(self, W, H):
        head = tk.Frame(self, bg=C["panel"], height=62)
        head.pack(fill="x")
        head.pack_propagate(False)
        tk.Label(head, text="设置", bg=C["panel"], fg=C["text"], font=F(16, "bold"),
                 anchor="w").pack(side="left", padx=(22, 10))
        tk.Label(head, text="改完点右下「保存并应用」，只影响本机", bg=C["panel"],
                 fg=C["sub"], font=F(9)).pack(side="left")
        tk.Frame(self, bg=C["line"], height=1).pack(fill="x")

        body = tk.Frame(self, bg=C["panel"])
        body.pack(fill="both", expand=True)

        nav = tk.Frame(body, bg=C["panel"], width=232)
        nav.pack(side="left", fill="y")
        nav.pack_propagate(False)
        self._nav_items = {}
        for key, icon, title, sub in self.NAV:
            item = tk.Frame(nav, bg=C["panel"], height=62, cursor="hand2")
            item.pack(fill="x", pady=1, padx=6)
            item.pack_propagate(False)
            ic = IconBox(item, icon, size=28)
            ic.pack(side="left", padx=(10, 10))
            box = tk.Frame(item, bg=C["panel"])
            box.pack(side="left", fill="both", expand=True, pady=10)
            t = tk.Label(box, text=title, bg=C["panel"], fg=C["text"], font=F(10, "bold"),
                         anchor="w")
            t.pack(fill="x")
            d = tk.Label(box, text=sub, bg=C["panel"], fg=C["sub"], font=F(8), anchor="w")
            d.pack(fill="x")
            for w in (item, ic, box, t, d):
                w.bind("<Button-1>", lambda _e, k=key: self._show(k))
                w.bind("<Enter>", lambda _e, k=key: self._hover(k, True))
                w.bind("<Leave>", lambda _e, k=key: self._hover(k, False))
            self._nav_items[key] = (item, ic, box, t, d)
        tk.Frame(body, bg=C["line"], width=1).pack(side="left", fill="y")

        right = tk.Frame(body, bg=C["panel"])
        right.pack(side="left", fill="both", expand=True)
        self.right = right

        tk.Frame(self, bg=C["line"], height=1).pack(fill="x")
        foot = tk.Frame(self, bg=C["panel"], height=64)
        foot.pack(fill="x")
        foot.pack_propagate(False)
        button(foot, "保存并应用", self._save, accent=True).pack(side="right",
                                                                padx=(8, 22), pady=14)
        button(foot, "取消", self.destroy).pack(side="right", padx=4, pady=14)
        self.hint = tk.Label(foot, text="", bg=C["panel"], fg=C["sub"], font=F(9))
        self.hint.pack(side="left", padx=22)

    def _paint_nav(self, key, bg):
        for w in self._nav_items[key]:
            w.configure(bg=bg)

    def _hover(self, key, on):
        if key == getattr(self, "_cur", None):
            return
        self._paint_nav(key, C["chip"] if on else C["panel"])

    def _show(self, key):
        self._cur = key
        for k in self._nav_items:
            self._paint_nav(k, C["chip"] if k == key else C["panel"])
        for w in self.right.winfo_children():
            w.destroy()
        box = ScrollBox(self.right)
        box.pack(fill="both", expand=True)
        self._box = box          # 窗口级滚轮兜底用：滚哪都滚当前这页
        page = tk.Frame(box.body, bg=C["panel"])
        page.pack(fill="both", expand=True, pady=(0, 12))
        meta = dict((n[0], n) for n in self.NAV)[key]
        tk.Label(page, text=meta[2], bg=C["panel"], fg=C["text"], font=F(14, "bold"),
                 anchor="w").pack(fill="x", padx=24, pady=(18, 2))
        tk.Label(page, text=meta[3], bg=C["panel"], fg=C["sub"], font=F(9),
                 anchor="w").pack(fill="x", padx=24, pady=(0, 6))
        getattr(self, f"_page_{key}")(page)
        self.after(60, box.bind_wheel_all)

    def _wheel_anywhere(self, e):
        """窗口级兜底：指针落在行标题、开关、胶囊上都照样滚当前页。"""
        box = getattr(self, "_box", None)
        if box is None:
            return
        try:
            box._wheel(e)
        except Exception as exc:
            from . import swallow
            swallow.note("settings.wheel", exc)

    # -------------------------------------------------- 各页
    def _page_model(self, page):
        group(page, "当前档位")
        Row(page, "◇", "模型档位", "按机器性能选；换档会换整组端点",
            control=lambda r: pill(
                r, self._labels.get(self.active, self.active) + "  ▾",
                lambda: self._pick_profile(r)))
        sep(page)

        group(page, "端点")
        for task, label, sub in (
            ("ground", "定位端点", "点屏幕元素用的视觉模型"),
            ("vision", "读屏端点", "截图理解 / OCR 兜底的模型"),
            ("chat", "对话端点", "聊天与工具编排用的主模型"),
        ):
            cur = self.ep[task]["url"] or "未设置"
            Row(page, "⇢", label, sub + " · 点这里改地址或模型",
                control=lambda r, t=task, c=cur: pill(
                    r, ("…" if len(c) > 26 else c) + "  ▾",
                    lambda: self._edit_endpoint(t)))
        sep(page)

        group(page, "连接凭证")
        Row(page, "⚿", "API Key", "本地端点可留空；云端或带鉴权的端点必填",
            control=lambda r: pill(r, ("已填写  ▾" if self.api_key else "未填写  ▾"),
                                   lambda: self._edit_key()))
        Row(page, "⏱", "请求超时", "单次调用最多等多久",
            control=lambda r: pill(r, f"{self.timeout} 秒  ▾",
                                   lambda: self._edit_timeout()))
        sep(page)

        Row(page, "↻", "启动时自动选档", "扫描 CPU / 显卡 / 显存后自动挑一档",
            control=lambda r: Switch(r, self.auto_pick))
        Row(page, "⌂", "便携密钥模式", "云端 Key 明文保存，拷到别的电脑能直接用",
            control=lambda r: Switch(r, self.portable))
        sep(page)

        wrap = tk.Frame(page, bg=C["panel"])
        wrap.pack(fill="x", pady=10)
        button(wrap, "端点自检", self._test).pack(side="left", padx=(24, 10))
        button(wrap, "打开模型文件夹", self.app._open_model_library).pack(side="left")
        self.test_lbl = tk.Label(page, text="自检只访问 /models，不发送业务数据",
                                 bg=C["panel"], fg=C["sub"], font=F(9), anchor="w",
                                 justify="left", wraplength=620)
        self.test_lbl.pack(fill="x", padx=24, pady=(2, 10))

    def _page_ui(self, page):
        group(page, "外观")
        Row(page, "✳", "隐藏系统鼠标指针",
            "小莹窗口内不显示系统箭头，只留叠加的动效光标",
            control=lambda r: Switch(r, self.hide_cursor))
        sep(page)

        group(page, "启动")
        Row(page, "▷", "启动方式", "开软件后先出球，还是直接进工作台",
            control=lambda r: pill(
                r, ("悬浮球  ▾" if self.start_mode.get() == "ball" else "直接开窗口  ▾"),
                lambda: self._pick_mode(r)))
        sep(page)

        group(page, "操作")
        tk.Label(page, text="右键悬浮球：打开 / 关闭对话框、打开工作台。\n"
                            "左键按住可拖到任意位置，点一下只会挤个眼。",
                 bg=C["panel"], fg=C["sub"], font=F(9), justify="left",
                 anchor="w").pack(fill="x", padx=24, pady=(2, 12))

    def _page_data(self, page):
        group(page, "工作边界")
        Row(page, "☾", "不点「开始选品」就什么都不做",
            "关掉预登录、预热、自动采集，按下才开始抓",
            control=lambda r: Switch(r, self.quiet))
        sep(page)
        group(page, "数据来源")
        tk.Label(page, text="· 榜单与商品：按你点的平台拉取\n"
                            "· 店铺成交（销售额、实时订单）：未接入，大屏对应位置留空",
                 bg=C["panel"], fg=C["sub"], font=F(9), justify="left",
                 anchor="w").pack(fill="x", padx=26)
        sep(page)
        group(page, "存储")
        wrap = tk.Frame(page, bg=C["panel"])
        wrap.pack(fill="x", pady=8)
        button(wrap, "清理缓存",
               lambda: self.app._open_cache_cleaner(self)).pack(side="left", padx=24)

        sep(page)
        group(page, "数据出处")
        Row(page, "⚖", "严格出处模式",
            "缺出处的照进只标注；连 ID 和标题都没有才拦",
            control=lambda r: Switch(r, self.strict))

        sep(page)
        group(page, "报告")
        Row(page, "✓", "一键体检",
            "库 / 日志 / 数据源 / 版本 / 配置 / 磁盘",
            control=lambda r: button(r, "运行", self._run_doctor))
        Row(page, "▤", "选品周报",
            "跑了什么、进了多少、跟了多少",
            control=lambda r: button(r, "生成", self._run_weekly))
        Row(page, "⏱", "报告天数",
            "体检扫日志、周报统计都按它",
            control=lambda r: pill(r, f"{self.report_days} 天  ▾",
                                   lambda: self._edit_report_days()))

        sep(page)
        group(page, "采购价")
        Row(page, "¥", "回填 1688 采购价",
            "商品ID + 单价（元），填完当场重算利润",
            control=lambda r: button(r, "回填", self._backfill_cost))

    def _page_keys(self, page):
        from . import hotkeys
        group(page, "全局快捷键")
        tk.Label(page, text="点右侧键位即可重录；Backspace 清空＝关掉。",
                 bg=C["panel"], fg=C["sub"], font=F(9), justify="left", anchor="w",
                 wraplength=640).pack(fill="x", padx=24, pady=(2, 6))
        for aid, name, sub, _dft in hotkeys.ACTIONS:
            cur = self._keys.get(aid) or ""
            Row(page, "⌘", name, sub,
                control=lambda r, a=aid, c=cur: pill(
                    r, (c or "未绑定") + "  ▾", lambda: self._record_key(a)))
            sep(page)
        wrap = tk.Frame(page, bg=C["panel"])
        wrap.pack(fill="x", pady=10)
        button(wrap, "恢复默认键位", self._reset_keys).pack(side="left", padx=(24, 10))
        dup = [k for k in hotkeys.conflicts_of({"hotkeys": self._keys})]
        if dup:
            tk.Label(page, text="有重复键位：" + "、".join(sorted(set(dup))) +
                                "（同一键只会触发排在前面的那个动作）",
                     bg=C["panel"], fg=C["warn"], font=F(9), anchor="w",
                     justify="left", wraplength=640).pack(fill="x", padx=24)

    def _page_profit(self, page):
        group(page, "成本假设")
        tk.Label(page, text="批量选品的估算净利率用这组参数：商品成本、平台佣金、"
                            "支付手续费、达人佣金、退货率、尾程与仓储。",
                 bg=C["panel"], fg=C["sub"], font=F(9), justify="left", anchor="w",
                 wraplength=640).pack(fill="x", padx=26, pady=(2, 8))
        wrap = tk.Frame(page, bg=C["panel"])
        wrap.pack(fill="x", pady=6)
        button(wrap, "打开利润成本假设",
               lambda: self.app._open_profit_settings(self), accent=True).pack(
            side="left", padx=24)
        sep(page)
        group(page, "利润测算页")
        tk.Label(page, text="平台选择已经挪到左侧，和标题同一行，顺手就能点。",
                 bg=C["panel"], fg=C["sub"], font=F(9), justify="left",
                 anchor="w").pack(fill="x", padx=26)

    def _page_tool(self, page):
        group(page, "连接")
        Row(page, "◉", "浏览器连接", "代理、User-Agent、登录态目录",
            control=lambda r: button(r, "打开",
                                     lambda: self.app._open_browser_settings(self)))
        Row(page, "▦", "Excel / WPS 连接器", "导出与回写表格的口径",
            control=lambda r: button(r, "打开",
                                     lambda: self.app._open_excel_connector(self)))
        sep(page)
        group(page, "维护")
        Row(page, "⌫", "清理缓存", "网页缓存、缩略图；不动登录态和数据库",
            control=lambda r: button(r, "清理",
                                     lambda: self.app._open_cache_cleaner(self)))


    # -------------------------------------------------- 小工具
    def _export_diag(self):
        """点「导出」：后台生成诊断包，完成后自动用记事本打开。"""
        try:
            fn = getattr(self.app, "act_diag_pack", None)
            if callable(fn):
                fn()
                self.hint.configure(text="诊断包生成中，好了会自动打开（runtime\\diag）",
                                    fg=C["ok"])
                return
            from . import diag_pack
            out = diag_pack.build(open_after=True)
            self.hint.configure(text="已导出：" + (str(out) if out else "失败"),
                                fg=C["ok"] if out else C["warn"])
        except Exception as e:
            self.hint.configure(text="导出失败：" + str(e)[:60], fg=C["warn"])

    def _open_logs(self):
        try:
            import os
            from .config import ROOT
            p = ROOT / "runtime" / "logs"
            p.mkdir(parents=True, exist_ok=True)
            os.startfile(str(p))
        except Exception as e:
            try:
                self.hint.configure(text=f"打不开日志目录：{e}", fg=C["warn"])
            except Exception:
                pass

    def _self_repair(self):
        try:
            import subprocess
            import sys
            from .config import ROOT
            bat = ROOT / "自检修复.bat"
            if bat.exists():
                subprocess.Popen(["cmd", "/c", str(bat)], cwd=str(ROOT),
                                 creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
                self.hint.configure(text="已在另一个窗口打开自检修复", fg=C["ok"])
            else:
                self.hint.configure(text="没找到 自检修复.bat", fg=C["warn"])
        except Exception as e:
            try:
                self.hint.configure(text=f"启动失败：{e}", fg=C["warn"])
            except Exception:
                pass

    def _record_key(self, aid):
        """录一次组合键：在框里直接按，比让人手打「Ctrl+Alt+D」可靠。"""
        from . import hotkeys
        name = dict((a[0], a[1]) for a in hotkeys.ACTIONS).get(aid, aid)
        win = _Dialog(self, f"快捷键 · {name}")
        tk.Label(win.body, text="在下面框里按一次组合键，会自动记下（要带 Ctrl / Alt）。"
                                "按 Backspace 清空 = 不绑。",
                 bg=C["panel"], fg=C["sub"], font=F(9), anchor="w",
                 justify="left", wraplength=470).pack(fill="x", padx=20, pady=(10, 6))
        v = tk.StringVar(value=self._keys.get(aid) or "")
        ent = tk.Entry(win.body, textvariable=v, bg=C["panel2"], fg=C["text"],
                       relief="flat", insertbackground=C["text"], font=F(12),
                       highlightthickness=1, highlightbackground=C["line"],
                       justify="center")
        ent.pack(fill="x", padx=20, ipady=9)

        def on_key(e):
            if str(e.keysym) in ("BackSpace", "Delete"):
                v.set("")
                return "break"
            spec = hotkeys.event_to_spec(e)
            if spec:
                v.set(spec)
            return "break"

        ent.bind("<KeyPress>", on_key)
        try:
            ent.focus_force()
        except Exception as e:
            from . import swallow
            swallow.note("settings.focus_key_entry", e)

        def ok():
            raw = v.get().strip()
            spec = hotkeys.parse(raw)
            if spec is None:
                self.hint.configure(text=f"「{raw}」认不出来，要像 Ctrl+Alt+K 这样",
                                    fg=C["warn"])
                return
            if spec:
                for a, n, _s, _d in hotkeys.ACTIONS:
                    if a != aid and (self._keys.get(a) or "") == spec:
                        self.hint.configure(text=f"这个键已经被「{n}」占了", fg=C["warn"])
                        return
            self._keys[aid] = spec
            win.destroy()
            self._show("keys")

        win.actions(ok)

    def _reset_keys(self):
        from . import hotkeys
        self._keys = hotkeys.defaults()
        self.hint.configure(text="已恢复默认键位，点保存并应用才生效", fg=C["ok"])
        self._show("keys")

    def _run_doctor(self):
        fn = getattr(self.app, "act_doctor_report", None)
        if not callable(fn):
            self.hint.configure(text="体检入口没接上", fg=C["warn"])
            return
        try:
            fn(self.report_days)
            self.hint.configure(text="体检在后台跑，日志里会写报告路径", fg=C["ok"])
        except Exception as e:
            self.hint.configure(text=f"体检没跑起来：{e}", fg=C["warn"])

    def _run_weekly(self):
        fn = getattr(self.app, "act_weekly_report", None)
        if not callable(fn):
            self.hint.configure(text="周报入口没接上", fg=C["warn"])
            return
        try:
            fn(self.report_days)
            self.hint.configure(text="周报在后台生成，完成后落 runtime\\reports", fg=C["ok"])
        except Exception as e:
            self.hint.configure(text=f"周报没跑起来：{e}", fg=C["warn"])

    def _edit_report_days(self):
        win = _Dialog(self, "报告天数")
        tk.Label(win.body, text="体检扫日志、周报统计都用这个天数，1~90。",
                 bg=C["panel"], fg=C["sub"], font=F(9)).pack(anchor="w",
                                                            padx=20, pady=(12, 4))
        v = tk.StringVar(value=str(self.report_days))
        tk.Entry(win.body, textvariable=v, bg=C["panel2"], fg=C["text"], relief="flat",
                 insertbackground=C["text"], font=F(10), highlightthickness=1,
                 highlightbackground=C["line"]).pack(fill="x", padx=20, ipady=7)

        def ok():
            t = v.get().strip()
            if t.isdigit() and 1 <= int(t) <= 90:
                self.report_days = int(t)
            win.destroy()
            self._show("data")
        win.actions(ok)

    def _backfill_cost(self):
        """把 1688 手工核到的价填进库：只有这一个入口能产生真成本。"""
        win = _Dialog(self, "回填 1688 采购价")
        rows = tk.Frame(win.body, bg=C["panel"])
        rows.pack(fill="x", padx=20, pady=(6, 0))
        plat_names = {"fastmoss": "FastMoss", "feigua": "飞瓜", "zhenghe": "郑和"}
        v_plat = tk.StringVar(value="fastmoss")
        v_key = tk.StringVar(value="")
        v_price = tk.StringVar(value="")

        tk.Label(rows, text="平台", bg=C["panel"], fg=C["text"], font=F(10),
                 anchor="w").pack(fill="x", pady=(4, 2))
        pk = pill(rows, plat_names[v_plat.get()] + "  ▾")
        pk.pack(anchor="w")

        def pick(label, val):
            v_plat.set(val)
            pk.configure(text=label + "  ▾")

        pk.bind("<Button-1>", lambda _e: Menu.open(
            pk, [(n, k) for k, n in plat_names.items()], pick, current=v_plat.get()))

        for label, var, tip in (
            ("商品ID", v_key, "榜单里的商品ID，或库里的商品键"),
            ("1688 采购价（元 · CNY）", v_price, "填你实际下单的价，含运费更准"),
        ):
            tk.Label(rows, text=label, bg=C["panel"], fg=C["text"], font=F(10),
                     anchor="w").pack(fill="x", pady=(8, 2))
            tk.Entry(rows, textvariable=var, bg=C["panel2"], fg=C["text"], relief="flat",
                     insertbackground=C["text"], font=F(10), highlightthickness=1,
                     highlightbackground=C["line"]).pack(fill="x", ipady=6)
            tk.Label(rows, text=tip, bg=C["panel"], fg=C["sub"], font=F(8),
                     anchor="w").pack(fill="x")

        def ok():
            key = v_key.get().strip()
            try:
                price = float(v_price.get().strip())
            except ValueError:
                self.hint.configure(text="价格要填数字", fg=C["warn"])
                return
            try:
                from .selection_store import set_purchase_price
                res = set_purchase_price(v_plat.get(), key, price)
            except Exception as e:
                self.hint.configure(text=f"写库失败：{e}", fg=C["warn"])
                return
            if res.get("ok"):
                self.hint.configure(
                    text=f"已回填：{str(res.get('标题') or key)[:18]} · "
                         f"¥{res.get('1688采购价')}", fg=C["ok"])
                win.destroy()
            else:
                self.hint.configure(text="没写进去：" + str(res.get("reason") or ""),
                                    fg=C["warn"])

        win.actions(ok)

    def _page_about(self, page):
        try:
            from . import __version__ as ver
        except Exception:
            ver = "?"
        group(page, "版本")
        Row(page, "ⓘ", "小莹智能工作台", f"当前版本 v{ver}")
        sep(page)
        group(page, "维护")
        Row(page, "✓", "运行自检", "模型 / OCR / 网关 / 磁盘 / WebView2 一次体检",
            control=lambda r: button(r, "运行自检", self.app.act_diagnostics))
        Row(page, "☰", "打开日志目录", "出问题先看这里：runtime\\logs",
            control=lambda r: button(r, "打开", self._open_logs))
        Row(page, "⛭", "一键导出诊断包", "版本/体检/日志/显卡状态汇成一个文件，可直接转发",
            control=lambda r: button(r, "导出", self._export_diag))

        Row(page, "✎", "一键自检修复", "缺东西时自动补齐（不会动你的数据）",
            control=lambda r: button(r, "修复", self._self_repair))
        sep(page)
        tk.Label(page, text="银白玻璃主题 · 数据大屏为深色玻璃 · 悬浮球只有右键菜单",
                 bg=C["panel"], fg=C["sub"], font=F(9)).pack(anchor="w", padx=26, pady=14)

    # -------------------------------------------------- 交互
    def _pick_profile(self, anchor):
        items = [(self._labels.get(n, n), n) for n in self._names]

        def pick(_label, val):
            self.active = val
            self._read_profile_into_vars()
            self._show("model")

        Menu.open(anchor, items, pick, current=self.active)

    def _pick_mode(self, anchor):
        def pick(_label, val):
            self.start_mode.set(val)
            self._show("ui")

        Menu.open(anchor, [("悬浮球（推荐）", "ball"), ("直接开窗口", "window")],
                  pick, current=self.start_mode.get())

    def _edit_endpoint(self, task):
        win = _Dialog(self, f"编辑 · {task} 端点")
        rows = tk.Frame(win.body, bg=C["panel"])
        rows.pack(fill="x", padx=20, pady=12)
        v_url = tk.StringVar(value=self.ep[task]["url"])
        v_md = tk.StringVar(value=self.ep[task]["model"])
        for label, var, hint in (("Base URL", v_url, f"例如 {endpoints.ollama_v1()}"),
                                 ("模型名", v_md, "例如 qwen2.5vl:3b")):
            tk.Label(rows, text=label, bg=C["panel"], fg=C["text"], font=F(10),
                     anchor="w").pack(fill="x", pady=(6, 2))
            tk.Entry(rows, textvariable=var, bg=C["panel2"], fg=C["text"],
                     relief="flat", insertbackground=C["text"], font=F(10),
                     highlightthickness=1,
                     highlightbackground=C["line"]).pack(fill="x", ipady=6)
            tk.Label(rows, text=hint, bg=C["panel"], fg=C["sub"], font=F(8),
                     anchor="w").pack(fill="x")

        def ok():
            self.ep[task]["url"] = v_url.get().strip()
            self.ep[task]["model"] = v_md.get().strip()
            win.destroy()
            self._show("model")
        win.actions(ok)

    def _edit_key(self):
        win = _Dialog(self, "API Key")
        v = tk.StringVar(value=self.api_key)
        tk.Label(win.body, text="本地端点可留空；云端或带鉴权的端点必须填。",
                 bg=C["panel"], fg=C["sub"], font=F(9)).pack(anchor="w",
                                                            padx=20, pady=(12, 4))
        tk.Entry(win.body, textvariable=v, show="•", bg=C["panel2"], fg=C["text"],
                 relief="flat", insertbackground=C["text"], font=F(10),
                 highlightthickness=1, highlightbackground=C["line"]).pack(
            fill="x", padx=20, ipady=7)

        def ok():
            self.api_key = v.get().strip()
            win.destroy()
            self._show("model")
        win.actions(ok)

    def _edit_timeout(self):
        win = _Dialog(self, "请求超时")
        v = tk.StringVar(value=self.timeout)
        tk.Entry(win.body, textvariable=v, bg=C["panel2"], fg=C["text"], relief="flat",
                 insertbackground=C["text"], font=F(10), highlightthickness=1,
                 highlightbackground=C["line"]).pack(fill="x", padx=20, pady=16, ipady=7)

        def ok():
            t = v.get().strip()
            if t.isdigit() and 1 <= int(t) <= 1800:
                self.timeout = t
            win.destroy()
            self._show("model")
        win.actions(ok)

    def _test(self):
        self.test_lbl.configure(text="正在检查 /models …", fg=C["warn"])
        import threading

        def worker():
            try:
                out = self._mp.test_profile(self.cfg, self.active, timeout=2.5)
                parts = [f"{e.get('task')}: {'OK' if e.get('ok') else 'FAIL'} "
                         f"{e.get('url')}" for e in out.get("endpoints", [])]
                parts.append("结论：" + ("全部可访问" if out.get("ok") else "有端点不可访问"))
                text = "\n".join(parts)
            except Exception as ex:
                text = f"自检失败：{ex}"
            self.after(0, lambda: self.test_lbl.configure(
                text=text, fg=C["ok"] if "全部可访问" in text else C["warn"]))

        threading.Thread(target=worker, daemon=True).start()

    # -------------------------------------------------- 保存
    def _save(self):
        try:
            from .config import save_config
            name = self.active
            orig = (self._mp.get(self.cfg, name).get("endpoints") or {})
            patch = {"endpoints": {}}
            for task in ("ground", "vision", "chat"):
                ep = dict(orig.get(task) or {})
                ep["base_url"] = self.ep[task]["url"]
                ep["model"] = self.ep[task]["model"]
                ep["api_key"] = self.api_key
                try:
                    ep["timeout"] = float(self.timeout)
                except Exception:
                    ep["timeout"] = 120
                patch["endpoints"][task] = ep
            if orig.get("complex"):
                patch["endpoints"]["complex"] = dict(orig["complex"])
            chat = patch["endpoints"]["chat"]
            patch.update({"base_url": chat["base_url"], "model": chat["model"],
                          "api_key": chat["api_key"], "timeout": chat["timeout"]})
            self._mp.update(self.cfg, name, patch, persist=False)
            self._mp.activate(self.cfg, name, persist=False)

            self.cfg.setdefault("llm", {})["secret_portable"] = bool(self.portable.get())
            ui = self.cfg.setdefault("ui", {})
            ui["hide_system_cursor"] = bool(self.hide_cursor.get())
            ui["start_mode"] = self.start_mode.get() or "ball"
            ui["no_idle_work"] = bool(self.quiet.get())
            sel = self.cfg.setdefault("model_selection", {})
            sel["auto"] = bool(self.auto_pick.get())
            sel["locked"] = not bool(self.auto_pick.get())
            sel["last_profile"] = name
            # 快捷键与报告口径：只存用户真改过的，默认值留在代码里，
            # 以后调默认键不用改每个用户的 config.json。
            from . import hotkeys as _hk
            _dft = _hk.defaults()
            self.cfg["hotkeys"] = {a: (self._keys.get(a) or "") for a in _hk.ACTION_IDS
                                   if (self._keys.get(a) or "") != _dft.get(a, "")}
            self.cfg.setdefault("reports", {})["days"] = int(self.report_days)
            self.cfg.setdefault("data_source", {})["strict_gate"] = bool(self.strict.get())
            save_config(self.cfg)
            # 存完立刻重绑：不然改了键要重启才生效。
            try:
                _hk.install(self.app, self.cfg)
            except Exception as e:
                from . import swallow
                swallow.note("settings.rebind_hotkeys", e, level=swallow.MANUAL)

            try:
                from .llm import LLM
                from .ocr import OCR
                self.app.llm = LLM(self.cfg)
                self.app.ocr = OCR(self.cfg)
                self.app.assistant.refresh_llm(self.cfg)
            except Exception:
                pass
            try:
                self.app._apply_cursor_policy()
            except Exception:
                pass
            try:
                self.app.log(f"设置已保存 · 档位 {self._labels.get(name, name)}", "ok")
            except Exception:
                pass
            self.hint.configure(text="已保存", fg=C["ok"])
            self.after(500, self.destroy)
        except Exception as e:
            self.hint.configure(text=f"保存失败：{e}", fg=C["err"])


class _Dialog(tk.Toplevel):
    """小输入弹窗：银白玻璃底，底部确定 / 取消。"""

    def __init__(self, parent, title):
        super().__init__(parent)
        self.configure(bg=C["panel"])
        self.title(title)
        self.geometry(f"540x250+{parent.winfo_rootx() + 240}+{parent.winfo_rooty() + 190}")
        self.transient(parent)
        try:
            self.grab_set()
            self.lift()
        except Exception:
            pass
        tk.Label(self, text=title, bg=C["panel"], fg=C["text"], font=F(13, "bold"),
                 anchor="w").pack(fill="x", padx=20, pady=(16, 2))
        self.body = tk.Frame(self, bg=C["panel"])
        self.body.pack(fill="both", expand=True)

    def actions(self, on_ok):
        bar = tk.Frame(self, bg=C["panel"])
        bar.pack(fill="x", pady=10)
        button(bar, "确定", on_ok, accent=True).pack(side="right", padx=(8, 20))
        button(bar, "取消", self.destroy).pack(side="right")


def open_settings(app):
    """工作台点「设置」进这里；已经开着就抬到前面，不重复开两个。"""
    old = getattr(app, "_settings_win", None)
    try:
        if old is not None and old.winfo_exists():
            old.lift()
            old.focus_force()
            return old
    except Exception:
        pass
    win = SettingsWindow(app)
    app._settings_win = win
    return win
