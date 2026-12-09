# -*- coding: utf-8 -*-
"""小莹工作台：一个主页 + 一个半自动选品页。

不是两个全屏指挥台：
- 主页入口：半自动选品 / 商品库 / 利润测算 / 内置浏览器；
- 选品页同一窗口内三个平台按钮：FastMoss / 郑和数据 / 飞瓜数据；
- 点平台按钮只切换该平台的榜单、国家、一级类目，不另开窗口。
"""
from __future__ import annotations

import math
import os
import json
import queue
import random
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import font as tkfont, messagebox, simpledialog, ttk, filedialog
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from PIL import Image, ImageTk, ImageOps
except Exception:  # 极少数精简运行库缺少 Pillow 时，主页退回纯 Canvas 渐变
    Image = None
    ImageTk = None
    ImageOps = None

from . import fastmoss_api, selection_data, selection_store, selection_calibration, theme, __version__
from . import category_tree
from . import app_log
from . import swallow
from .vtable import VirtualTable
from . import auto_login
from . import imagefetch, glass, activity
from . import smooth_scroll as smooth
from .cursor_layer import cursor_layer
from .browser import browser
from .config import load_config
from .cosmic_ui import CosmicFlow, LIGHT_THEME
from .profit_ui import ProfitPage
from .selection_pipeline import SelectionPipeline


C = theme.C
FAM = theme.pick_family()
_FONTS: Dict[tuple, Any] = {}


def _alive(widget) -> bool:
    """控件是否仍存在且已映射；销毁/路径失效时返回 False，不抛 TclError。"""
    try:
        if widget is None or not widget.winfo_exists():
            return False
        return bool(widget.winfo_ismapped())
    except Exception:
        return False


def _font(size: int, weight: str = "normal"):
    """复用 Tk Font 对象；直接传 (family, size) 元组会反复解析字体，首屏很慢。"""
    key = (int(size), str(weight))
    f = _FONTS.get(key)
    if f is None:
        try:
            f = tkfont.Font(family=FAM, size=int(size), weight=str(weight))
        except Exception:
            return (FAM, int(size), str(weight))
        _FONTS[key] = f
    return f


def _mix_hex(c1: str, c2: str, t: float) -> str:
    """在两个十六进制颜色之间取中间值，用于 Canvas 渐变。"""
    t = max(0.0, min(1.0, t))
    a = tuple(int(c1[i:i + 2], 16) for i in (1, 3, 5))
    b = tuple(int(c2[i:i + 2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{int(a[i] + (b[i] - a[i]) * t):02x}" for i in range(3))


class TechHeader(tk.Canvas):
    """流动星云标题栏：星点漂移 + 暗玻璃面纱 + 标题。"""

    def __init__(self, master: tk.Misc, height: int = 104, title: str = "", subtitle: str = "") -> None:
        super().__init__(master, height=height, bg=C["bg"], highlightthickness=0)
        self._title = title
        self._subtitle = subtitle
        self._flow = CosmicFlow(self, top="#05020F", bottom="#211044",
                                stars=34, glows=2, tag="header_flow", fps=20)
        self._redraw_job = None
        self._last_size = (0, 0)
        # 尺寸拖动过程中不整页重绘：节流 120ms，稳定后只画一次，避免卡顿/白屏。
        self.bind("<Configure>", self._on_configure)

    def _on_configure(self, _event: Any) -> None:
        w, h = self.winfo_width(), self.winfo_height()
        if (w, h) == self._last_size:
            return
        self._last_size = (w, h)
        if self._redraw_job is not None:
            try:
                self.after_cancel(self._redraw_job)
            except Exception:
                pass
        self._redraw_job = self.after(120, self._draw)

    def _draw(self) -> None:
        self._redraw_job = None
        self.delete("header_ui")
        w = max(self.winfo_width(), 800)
        h = max(self.winfo_height(), 1)
        # 半透明暗玻璃：用 stipple 让下面的流动星云透出来（浅色模式跳过）
        if not LIGHT_THEME:
            self.create_rectangle(0, 0, w, h, fill="#0A0E1A", outline="",
                                  stipple="gray50", tags="header_ui")
        title_y = h / 2
        self.create_text(34, title_y, anchor="w", text=self._title, fill=C["text"],
                         font=_font(24, "bold"), tags="header_ui")
        self.create_line(0, h - 1, w, h - 1, fill=C["line"], tags="header_ui")


def _round_points(x1: float, y1: float, x2: float, y2: float, r: float) -> List[float]:
    r = max(1.0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    return [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]


def _round_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float,
                r: float, **kwargs) -> int:
    return canvas.create_polygon(_round_points(x1, y1, x2, y2, r),
                                 smooth=True, splinesteps=36, **kwargs)


# ---------------------------------------------------------------- 表格列显示
# 为什么要有这套东西：Tk 表格一帧重绘的成本 ≈ 可见行数 × 显示列数 × 0.37ms，
# 实测 16 列 13 行 = 168ms（≈6fps），这是滚动、刷表顿挫的真正上限。列数是唯一
# 能直接砍的乘数，所以默认只显示核心列，其余列从表头右键随时勾回来（不丢数据）。
_COL_PREF_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "runtime", "ui_columns.json")


def _load_col_prefs() -> Dict[str, Any]:
    try:
        with open(_COL_PREF_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_col_prefs(key: str, keys: Sequence[str]) -> None:
    data = _load_col_prefs()
    data[key] = list(keys)
    try:
        os.makedirs(os.path.dirname(_COL_PREF_PATH), exist_ok=True)
        tmp = _COL_PREF_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _COL_PREF_PATH)
    except Exception:
        pass


def _shown_cols(tree) -> List[str]:
    """当前真正显示的数据列 key（顺序即屏幕从左到右）。"""
    try:
        cols = [str(c) for c in tree["columns"]]
    except Exception:
        return []
    try:
        disp = tree["displaycolumns"]
    except Exception:
        disp = "#all"
    if isinstance(disp, (tuple, list)):
        keys = [str(c) for c in disp]
    else:
        s = str(disp or "").strip()
        keys = [] if s in ("", "#all") else s.split()
    keys = [k for k in keys if k != "#all"]
    return keys or cols


def _col_key_at(tree, col_id: str):
    """identify_column 给的是"显示位置"，要换成真实列 key 才能排序/触发动作。

    displaycolumns 设过之后，显示序号和 columns 下标不再一致，直接用
    cols[idx] 会点 A 列排 B 列，这是必须走这层映射的原因。
    """
    if not col_id or not str(col_id).startswith("#"):
        return None
    try:
        idx = int(str(col_id)[1:]) - 1
    except Exception:
        return None
    shown = _shown_cols(tree)
    return shown[idx] if 0 <= idx < len(shown) else None


def _column_picker(tree, titles: Dict[str, str], default_keys: Sequence[str],
                   pref_key: str) -> None:
    """表头右键 → 勾选要显示的列；选择记到 runtime/ui_columns.json。"""
    try:
        all_keys = [str(c) for c in tree["columns"]]
    except Exception:
        return
    prefs = _load_col_prefs()
    shown = [k for k in (prefs.get(pref_key) or default_keys) if k in all_keys]
    if not shown:
        shown = [k for k in default_keys if k in all_keys] or all_keys
    try:
        tree.configure(displaycolumns=shown)
    except Exception:
        return

    menu = tk.Menu(tree, tearoff=0)
    state = {"keys": list(shown)}
    vars_: Dict[str, Any] = {}

    def toggle(key: str) -> None:
        keys = list(state["keys"])
        if key in keys:
            if len(keys) <= 1:          # 至少留一列，否则表头空了没法右键回来
                return
            keys.remove(key)
        else:
            # 按 columns 的原始顺序插回去，避免勾一个跳一个
            keys = [k for k in all_keys if k in keys or k == key]
        state["keys"] = keys
        try:
            tree.configure(displaycolumns=keys)
        except Exception:
            return
        for k, v in vars_.items():
            v.set(k in keys)
        _save_col_prefs(pref_key, keys)

    for key in all_keys:
        var = tk.BooleanVar(value=(key in shown))
        vars_[key] = var
        menu.add_checkbutton(label=titles.get(key, key), variable=var, onvalue=True,
                             offvalue=False, command=lambda k=key: toggle(k))
    menu.add_separator()
    menu.add_command(label="恢复默认", command=lambda: toggle_reset())

    def toggle_reset() -> None:
        keys = [k for k in default_keys if k in all_keys] or all_keys
        state["keys"] = keys
        try:
            tree.configure(displaycolumns=keys)
        except Exception:
            return
        for k, v in vars_.items():
            v.set(k in keys)
        _save_col_prefs(pref_key, keys)

    def popup(event) -> None:
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    tree.bind("<Button-3>", popup, add="+")
    # 防 GC：菜单和变量必须挂在控件上，否则一弹出就被回收
    tree._col_menu = menu
    tree._col_vars = vars_


# ---------------------------------------------------------------- 电商大屏配色
DASH = {
    "bg0": "#03060B", "bg1": "#091722",
    "panel": "#0A1A24", "panel2": "#0E2029",
    "line": "#173744", "grid": "#0C1A24",
    "text": "#EAF6FA", "sub": "#86A6B4", "dim": "#4E6E7C",
    "cyan": "#37E8CE", "blue": "#3FA9F5", "violet": "#A98BFF",
    "ok": "#37E39B", "warn": "#FFD166", "err": "#FF6B6B",
    "gold": "#FF9F45", "glow": "#0A2A33",
}

# 平台 -> (商品库 platform 键, 大屏标题, 副标口径)
DASH_PLATFORMS = {
    "TK": ("fastmoss", "TK 跨境", "TikTok Shop · 马来西亚 / 印尼 / 越南 / 美国"),
    "抖音": ("feigua", "抖音电商", "国内全域 · 抖店 / 精选联盟"),
}


# 雷达基线：平台平均水平，作为当前五维的对比参照
DASH_BASELINE = [0.55, 0.50, 0.48, 0.60, 0.52]

# 抖音商品标题/店铺里能认出来的城市（国内区域销售额归集用）
DASH_CITY_WORDS = (
    "成都", "广州", "杭州", "上海", "北京", "深圳", "义乌", "泉州", "苏州",
    "武汉", "西安", "重庆", "南京", "长沙", "郑州", "青岛", "厦门", "宁波",
    "佛山", "东莞", "合肥", "济南", "福州", "温州", "南昌", "昆明", "沈阳",
)

# 国内已经带省份/大区写法的值，直接按原样参与排名
DASH_CN_REGIONS = (
    "广东", "浙江", "江苏", "福建", "山东", "河南", "四川", "湖北", "湖南",
    "河北", "安徽", "江西", "陕西", "辽宁", "云南", "广西", "山西", "贵州",
    "重庆", "上海", "北京", "天津",
)


def _dash_num(value: Any) -> float:
    """把 "1.2万" / "3,450" / "8.6K" / "RM12" 这类的展示值折成数字。"""
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").replace(",", "").replace(" ", "")
    if not text:
        return 0.0
    m = re.search(r"(\d+(?:\.\d+)?)\s*(亿|万|w|W|k|K|m|M)?", text)
    if not m:
        return 0.0
    try:
        num = float(m.group(1))
    except Exception:
        return 0.0
    unit = m.group(2) or ""
    if unit in ("亿",):
        return num * 1e8
    if unit in ("万", "w", "W"):
        return num * 1e4
    if unit in ("k", "K"):
        return num * 1e3
    if unit in ("m", "M"):
        return num * 1e6
    return num


def _dash_money(value: float) -> str:
    """大屏数字缩写：12.3万 / 4.56亿。"""
    v = float(value or 0)
    if abs(v) >= 1e8:
        return f"{v / 1e8:.2f}亿"
    if abs(v) >= 1e4:
        return f"{v / 1e4:.1f}万"
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    return f"{v:.0f}"


def _dash_tint(color: str, base: str, ratio: float) -> str:
    """把高亮色按比例混进底色，做出“半透明”填充（Tk 画布不支持 alpha）。"""
    try:
        c = color.lstrip("#")
        b = base.lstrip("#")
        out = []
        for i in range(0, 6, 2):
            cv_ = int(c[i:i + 2], 16)
            bv = int(b[i:i + 2], 16)
            out.append(round(cv_ * ratio + bv * (1 - ratio)))
        return "#%02X%02X%02X" % tuple(out)
    except Exception:
        return base


class RoundChip(tk.Canvas):
    """圆角筛选标签，保留 Button 的 configure(state/bg/fg) 用法。"""

    def __init__(self, master: tk.Misc, text: str, command, selected: bool = False) -> None:
        self._text = text
        self._command = command
        self._selected = selected
        self._fill = C["accent2"] if selected else C["panel2"]
        self._fg = "#FFFFFF" if selected else C["sub"]
        self._state = "normal"
        self._hover = False
        self._cw = max(48, min(160, 13 * len(text) + 24))
        super().__init__(master, width=self._cw, height=30, bd=0,
                         bg=master.cget("bg"), highlightthickness=0, cursor="hand2")
        self.bind("<Button-1>", self._click)
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self._paint()

    def _paint(self) -> None:
        self.delete("all")
        fill = self._fill
        fg = self._fg
        if self._state == "disabled":
            fill, fg = C["panel2"], C["sub"]
        elif self._hover and self._state != "disabled":
            fill, fg = (C["accent"], "#FFFFFF") if self._selected else (C["hover"], C["text"])
        outline = "" if self._selected else C["line"]
        _round_rect(self, 1, 1, self._cw - 2, 28, 14, fill=fill,
                    outline=outline, width=1)
        self.create_text(self._cw / 2, 15, text=self._text, fill=fg,
                         font=_font(9, "bold" if self._selected else "normal"))

    def configure(self, cnf=None, **kw):
        if cnf:
            kw.update(cnf)
        for key in ("bg", "fg", "state"):
            if key in kw:
                val = kw.pop(key)
                if key == "bg":
                    self._fill = val
                    self._selected = val in (C["panel2"], "#007AFF", "#007aff",
                                             C["accent"], C["accent2"])
                elif key == "fg":
                    self._fg = val
                else:
                    self._state = val
        super().configure(**kw)
        self._paint()

    def _click(self, _event=None) -> None:
        if self._state != "disabled":
            try:
                self._command()
            except Exception:
                pass

    def _enter(self, _event=None) -> None:
        self._hover = True
        self._paint()

    def _leave(self, _event=None) -> None:
        self._hover = False
        self._paint()


def _chip(master: tk.Misc, text: str, command, selected: bool = False,
          width: int = 0) -> RoundChip:
    return RoundChip(master, text, command, selected=selected)


def _library_metrics() -> Dict[str, int]:
    """工作台 KPI 只读本地商品库，取不到就返回 0，不编造数字。"""
    total = today = review = abnormal = 0
    today_key = time.strftime("%Y-%m-%d")
    try:
        # 总数 / 今日新增走 SQL 聚合，不全量反序列化；审查/异常再轻量过滤。
        counts = selection_store.library_counts(today_key)
        total = counts["total"]
        today = counts["today"]
        rows = selection_store.latest_rows("fastmoss") \
            + selection_store.latest_rows("zhenghe") \
            + selection_store.latest_rows("feigua")
    except Exception:
        rows = []
    for row in rows:
        risk = str(row.get("风险提示") or "")
        trust = str(row.get("数据可信度") or "")
        missing = str(row.get("缺失字段") or "").strip()
        if "待核" in risk or "待核" in trust or missing:
            review += 1
        if any(word in risk + trust + str(row.get("数据校验") or "")
               for word in ("异常", "超限", "校验失败")):
            abnormal += 1
    return {"total": total, "today": today, "review": review, "abnormal": abnormal}


def _section(master: tk.Misc, label: str, items: List[str], var: tk.StringVar,
             on_pick, columns: int, key: str) -> Dict[str, tk.Button]:
    row = tk.Frame(master, bg=C["panel"])
    row.pack(fill="x", pady=(2, 4))
    tk.Label(row, text=label, bg=C["panel"], fg=C["sub"], width=8,
             anchor="w", font=_font(10)).pack(side="left", anchor="n", pady=7)
    wrap = tk.Frame(row, bg=C["panel"])
    wrap.pack(side="left", fill="x", expand=True)
    btns: Dict[str, tk.Button] = {}
    for i, item in enumerate(items):
        b = _chip(wrap, item, lambda v=item: on_pick(v), item == var.get())
        b.grid(row=i // columns, column=i % columns, sticky="w", padx=3, pady=2)
        btns[item] = b
    return btns


class Workbench(tk.Toplevel):
    def __init__(self, app: tk.Misc) -> None:
        super().__init__(app)
        self.withdraw()
        self.app = app
        self.title(f"小莹 · v{__version__}")
        # 先在隐藏状态把首页画完，再一次性显示，避免窗口刚映射时每条 Canvas 文字都触发重绘
        self.withdraw()
        self.configure(bg=C["bg"])
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        # 默认"半全屏"：占屏幕 90% 宽、88% 高并居中，不再开一个小窗口让人自己拉；
        # 位置只由这里定一次，之后切页一律不改几何（见 _keep_geometry）。
        w, h = int(min(1900, max(1040, sw * 0.90))), int(min(1120, max(700, sh * 0.88)))
        saved = str(getattr(app, "_workbench_geometry", "") or "")
        # 兜底：最小化瞬间 Tk 记的是 160x28+-32000+-32000，格式合法但还原出去
        # 工作台就"消失"了——尺寸太小、坐标落到虚拟屏外的一律不认，用默认几何。
        _gm = re.match(r"^(\d+)x(\d+)\+(-?\d+)\+(-?\d+)$", saved)
        _gsane = bool(_gm) and int(_gm.group(1)) >= 1000 and int(_gm.group(2)) >= 620 \
            and -20000 < int(_gm.group(3)) < sw - 120 and -20000 < int(_gm.group(4)) < sh - 120
        self._target_geometry = saved if _gsane else (
            f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
        self.geometry(self._target_geometry)
        # 默认整屏：网页层要铺满，不再左右各留一大块桌面。
        # 一律最大化启动；存档几何只在"还原窗口"时用（_toggle_geometry）。
        try:
            self.after(120, self._go_fullscreen)
        except Exception:
            pass
        # 最小窗口尺寸约束：宽不低于 1040、高不低于 680，防止拖太窄把表格/按钮压成竖条；
        # 窗口缩放只改容器占比，内部文字与列宽保持不被压缩。
        self.minsize(1040, 680)
        self.protocol("WM_DELETE_WINDOW", self._close)

        self.current_platform = "fastmoss"
        self.rank_var = tk.StringVar(value="销量榜")
        self.period_var = tk.StringVar(value="日榜")
        self.country_var = tk.StringVar(value="马来西亚")
        self.category_var = tk.StringVar(value="全部")
        self.subcategory_var = tk.StringVar(value="全部")
        self.subsubcategory_var = tk.StringVar(value="全部")
        self.shop_type_var = tk.StringVar(value="全部")
        self.sub_rank_var = tk.StringVar(value="全部")
        self.start_var = tk.StringVar(value="1")
        self.end_var = tk.StringVar(value="20")
        self.page_start_var = tk.StringVar(value="1")
        self.page_end_var = tk.StringVar(value="1")
        self.page_mode_var = tk.BooleanVar(value=False)
        self.mode_var = tk.StringVar(value="web")
        self.collect_ads_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="就绪")
        self.scope_var = tk.StringVar(value="")
        self.unified_var = tk.StringVar(value="FastMoss · 仅网页")
        self.auth_var = tk.StringVar(value="登录：检测中")
        self._login_flowing = False
        self._auth_probing = False
        self._pending_cfg: Optional[Dict[str, Any]] = None
        self.estimate_var = tk.StringVar(value="预计：20 条")
        self.calib_var = tk.StringVar(value="结果 0 条 · 未校准")
        self._active_run_id = ""
        self._run_error = False
        self._run_done = 0
        self._run_total = 0
        self.progress_var = tk.StringVar(value="0 / 0")
        self.date_start_var = tk.StringVar(value="")
        self.date_end_var = tk.StringVar(value="")

        self.events: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        # 后台线程不能直接碰 Tk，统一投到这个队列由主线程执行
        self._ui_q: "queue.Queue" = queue.Queue()
        self._ui_q_alive = True
        self._filters_locked = False
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.worker: Optional[threading.Thread] = None
        self.rows: List[Dict[str, Any]] = []
        self.export_info: Dict[str, str] = {}
        self.run_meta: Dict[str, Any] = {}
        self.last_new = 0
        self.last_updated = 0
        self.rank_btns: Dict[str, tk.Button] = {}
        self.period_btns: Dict[str, tk.Button] = {}
        self.country_btns: Dict[str, tk.Button] = {}
        self.category_btns: Dict[str, tk.Button] = {}
        self._selection_built = False
        self._row_data: Dict[str, Dict[str, Any]] = {}
        self._kb_index = -1
        self._all_rows: List[Dict[str, Any]] = []
        self._last_event_ts = time.monotonic()
        self._watchdog_fired = False
        # 首页重绘/指标读取都做节流，避免拖窗口或切页时每一帧都扫库重画
        self._home_draw_job = None
        self._home_preview_job = None     # 拖动中的廉价过渡帧
        self._glass_cheap = False         # True 时不烘玻璃材质，只画纯色圆角
        self._home_size: Optional[tuple] = None
        self._home_dirty = True
        self._metrics_cache: Optional[Dict[str, int]] = None
        self._metrics_ts = 0.0
        self._fm_cache: Optional[bool] = None
        self._fm_ts = 0.0
        self._search_job = None
        self._tree_last_see = 0.0
        self._tree_last_status = 0.0
        self._auth_probing = False
        self._batch_busy = False
        self._thumb_generation = 0
        self._thumb_pool = None
        # 大表滚动状态：0.2 秒内动过滚动就不再挂图，等手停了再补可视窗口
        self._scroll_hot_at = 0.0
        self._scroll_kind = ""
        self._scroll_settle_job = None
        self._thumb_req: Dict[str, int] = {}
        self._log_see_job = None
        self._log_buf: list = []
        self._log_flush_job = None
        self._log_follow = True

        self._build_home()
        self._build_veil()
        self.after(1500, self._veil_watch)
        self.bind("<Control-b>", lambda _e: self._open_browser())
        self.bind("<Control-Key-1>", lambda _e: self._back_home())
        self.bind("<Control-Key-3>", lambda _e: self.show_selection())
        self.bind("<Control-Key-4>", lambda _e: self.show_profit())
        self.bind("<Control-f>", self._focus_search)
        self.bind("<Control-Return>", self._shortcut_start)
        self.bind("<Control-p>", self._shortcut_pause)
        self.bind("<Control-Shift-S>", self._shortcut_stop)
        # 快捷键直达商品库
        self.bind("<Control-Key-5>", lambda _e: self.show_products())
        # Ctrl+Alt+M：手动演示一次屏幕光标散开 → 收拢
        self.bind("<Control-Alt-m>", lambda _e: self._cursor_demo())
        self.bind("<Control-Alt-M>", lambda _e: self._cursor_demo())
        self.bind("<Escape>", self._on_escape)
        # 禁止 Ctrl + 滚轮缩放界面（Tk 在部分机器上会把内容整体压扁/放大）
        self.bind("<Control-MouseWheel>", lambda _e: "break")
        self.bind_all("<Control-MouseWheel>", lambda _e: "break", add="+")
        self.update_idletasks()
        # 隐藏态先画第一帧，显示时 Tk 直接贴图，不再逐条文字慢绘
        try:
            self._home_dirty = True
            self._draw_home_now()
        except Exception:
            pass
        self.update_idletasks()
        # 透明上屏：映射瞬间系统会用类背景（白）刷客户区，直接 deiconify 会闪白。
        _alpha_ok = False
        try:
            self.attributes("-alpha", 0.0)
            _alpha_ok = True
        except Exception:
            _alpha_ok = False
        self.deiconify()
        # Windows 有时会按“层叠窗口”改写隐藏期间设置的坐标，显示后再钉一次
        self.geometry(self._target_geometry)
        try:
            self.update_idletasks()
        except Exception:
            pass
        if _alpha_ok:
            def _alpha_back():
                try:
                    if self.winfo_exists():
                        self.attributes("-alpha", 1.0)
                except Exception:
                    pass
            try:
                self.after(20, _alpha_back)
                self.after(500, _alpha_back)     # 兜底：主线程忙也不会一直是透明窗
            except Exception:
                _alpha_back()
        self.lift()
        # 后台线程 → 主线程的消息泵
        self.after(80, self._drain_ui_q)
        # 屏幕上的多光标层：等窗口坐标稳定后再贴上去，失败也只是不显示
        self.after(600, self._attach_cursor_layer)
        if os.environ.get("XY_CURSOR_DEMO"):
            self.after(2200, self._cursor_demo_loop)

    # ------------------------------------------------------------ 光标层
    def _go_fullscreen(self) -> None:
        """切换到整屏：先最大化，再按屏幕实尺寸重画首页（一次成型，不做两次缩放）。"""
        try:
            self.state("zoomed")
        except Exception:
            try:
                sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
                self.geometry(f"{sw}x{sh}+0+0")
            except Exception:
                return
        try:
            self._home_dirty = True
            self._home_draw_job = None
            self.after(60, self._draw_home_now)
        except Exception:
            pass

    def _attach_cursor_layer(self) -> None:
        """把可见光标层贴到窗口上；只负责"好看 + 有目的性"，出错不报。"""
        try:
            if cursor_layer.attached():
                return
            n = 8
            try:
                n = max(4, min(12, int((load_config() or {}).get("cursor_agents") or 8)))
            except Exception:
                n = 8
            if cursor_layer.attach(self, count=n):
                # 待命时只放一只干净的箭头在右下角，不散开、不闪，干活时才出手
                cursor_layer.idle(hard=True)
            # 主窗口失焦就藏起箭头，回到本窗口再显出来
            try:
                self.bind("<FocusIn>", lambda _e: cursor_layer.set_visible(True), add="+")
                self.bind("<FocusOut>", lambda _e: cursor_layer.set_visible(False), add="+")
            except Exception:
                pass
        except Exception:
            pass

    def _cursor_screen(self, x: float, y: float):
        try:
            return (self.home.winfo_rootx() + int(x), self.home.winfo_rooty() + int(y))
        except Exception:
            return None

    def _cursor_fan(self, pts: List[Tuple[float, float]], purpose: str = "") -> None:
        """pts 是画布坐标，这里换算成屏幕坐标交给覆盖层。"""
        try:
            if not cursor_layer.attached():
                return
            scr = []
            for x, y in pts:
                p = self._cursor_screen(x, y)
                if p:
                    scr.append(p)
            if scr:
                cursor_layer.fan(scr, purpose=purpose)
                self._cursor_last_active = time.time()
        except Exception:
            pass

    def _cursor_fan_widgets(self, names: Sequence[str], purpose: str = "") -> None:
        """按控件名取屏幕坐标：光标落在真实的按钮/表格上，不是随便乱飞。"""
        try:
            if not cursor_layer.attached():
                return
            scr = []
            for n in names:
                wdg = getattr(self, n, None)
                if wdg is None:
                    continue
                try:
                    wx = wdg.winfo_rootx() + wdg.winfo_width() * 0.5
                    wy = wdg.winfo_rooty() + wdg.winfo_height() * 0.5
                    scr.append((wx, wy))
                except Exception:
                    continue
            if scr:
                cursor_layer.fan(scr, purpose=purpose)
                self._cursor_last_active = time.time()
        except Exception:
            pass

    def _cursor_demo(self) -> None:
        """Ctrl+Alt+M：手动看一次光标散开/收拢（不调也能看，方便验收）。"""
        try:
            self._attach_cursor_layer()
            pts = self._dash_anchor_pts()
            if not pts:
                return
            self._cursor_fan(pts, purpose="演示")
            self._cursor_idle_soon(4000)
        except Exception:
            pass

    def _cursor_demo_loop(self) -> None:
        """调试/演示用：每 7 秒散开一次又收拢（只有设了 XY_CURSOR_DEMO 才会跑）。"""
        self._cursor_demo()
        try:
            self.after(7000, self._cursor_demo_loop)
        except Exception:
            pass

    def _cursor_idle_soon(self, ms: int = 3600) -> None:
        job = getattr(self, "_cursor_idle_job", None)
        if job:
            try:
                self.after_cancel(job)
            except Exception:
                pass
        try:
            self._cursor_idle_job = self.after(
                ms, lambda: (setattr(self, "_cursor_idle_job", None),
                             cursor_layer.idle()))
        except Exception:
            self._cursor_idle_job = None

    def _dash_anchor_pts(self) -> List[Tuple[float, float]]:
        """默认落到大屏几块图上：没干活时就在这些锚点之间待命式游走。"""
        pts = list(getattr(self, "_dash_fan_pts", None) or [])
        if pts:
            return pts
        try:
            w = self.home.winfo_width()
            h = self.home.winfo_height()
            return [(w * 0.20, h * 0.18), (w * 0.50, h * 0.40),
                    (w * 0.80, h * 0.30), (w * 0.68, h * 0.72)]
        except Exception:
            return []

    # ------------------------------------------------------------ 主页
    def _open_browser(self) -> None:
        """浏览器已并入工作台：不再另开窗口，顶部标签 + 号在页面内嵌 WebView2。"""
        try:
            self.app.act_browser()
        except Exception as exc:
            messagebox.showerror("浏览器", f"打开失败：{exc}", parent=self)

    def _open_settings(self) -> None:
        try:
            self.app.act_settings()
        except Exception as exc:
            messagebox.showerror("设置", f"打开失败：{exc}", parent=self)

    def _browser_pill(self, master: tk.Misc) -> tk.Button:
        return tk.Button(
            master, text="◉  浏览器  Ctrl+B", command=self._open_browser,
            bd=0, relief="flat", bg=C["accent2"], fg="#ffffff",
            activebackground=C["accent"], activeforeground="#ffffff",
            font=_font(10, "bold"), padx=14, pady=7, cursor="hand2",
        )

    def _build_home(self) -> None:
        self._stop_home_flow()
        old = getattr(self, "home", None)
        if old is not None:
            try:
                old.destroy()
            except Exception:
                pass
        self._home_hits: List[tuple] = []
        self._home_cursor = None
        self._home_draw_job = None
        self._home_size = None
        self._home_dirty = True
        self._home_bg_photo = None
        self._home_bg_key = None
        self._home_bg_pil = None
        self._home_bg_gen = 0
        self._home_bg_thread = None
        self._metrics_cache = None
        self._metrics_ts = 0.0
        self._fm_cache = None
        self._fm_ts = 0.0
        self.home = tk.Canvas(self, bg=C["bg"], highlightthickness=0, bd=0,
                              takefocus=1)
        # 首页和工作台叠在同一格里：切页只做 tkraise，不先拆旧的，
        # 这样中间一帧永远不会露出窗口底色（以前那一下“闪”就是底色露出来的）。
        try:
            self.grid_rowconfigure(0, weight=1)
            self.grid_columnconfigure(0, weight=1)
        except Exception:
            pass
        self.home.grid(row=0, column=0, sticky="nsew")
        self.home.bind("<Configure>", self._draw_home)
        self.home.bind("<Button-1>", self._home_click)
        self.home.bind("<Motion>", self._home_motion)
        self.home.bind("<Leave>", lambda _e: self.home.configure(cursor=""))
        self.home.bind("<Tab>", self._kb_next)
        self.home.bind("<Shift-Tab>", self._kb_prev)
        self.home.bind("<Return>", self._kb_activate)
        self.home.bind("<KP_Enter>", self._kb_activate)
        self.home.bind("<space>", self._kb_activate)

    # ------------------------------------------------------------ 工作台绘制
    def _draw_home(self, _event=None) -> None:
        """合并连续 Configure：只在尺寸稳定后重画一次，拖动窗口不再逐帧卡。"""
        if not getattr(self, "home", None) or not self.home.winfo_exists():
            return
        w = self.home.winfo_width()
        h = self.home.winfo_height()
        if w < 80 or h < 80:
            return
        if not self._home_dirty and self._home_size == (w, h):
            return
        # 尺寸变了先把新几何推给网页窗口（廉价），再等防抖做整页重绘，
        # 否则拖动过程中网页停在旧尺寸，边上会一直露一条底色。
        try:
            from . import web_shell
            web_shell.sync_geometry(self)
        except Exception:
            pass
        if self._home_draw_job:
            try:
                self.after_cancel(self._home_draw_job)
            except Exception:
                pass
        # 拖动/缩放期间不重画：连续变化时把重画一路往后推，停手 180ms 才画一次。
        # 之前 60ms 一画，等于拖动中每帧跑一次全量 Canvas，越拖越卡。
        self._resize_busy_until = time.monotonic() + 0.18
        self._home_draw_job = self.after(180, self._draw_home_now)
        # 另外先排一版"廉价预览"（纯色圆角，20~40ms 画完）：拖窗口时画面跟着尺寸走，
        # 不至于盯着上一帧的旧版面等 180ms 才重排。
        if self._home_size and not self._home_preview_job:
            self._home_preview_job = self.after(24, self._draw_home_preview)

    def _draw_home_preview(self) -> None:
        """拖动/缩放期间的过渡帧：跳过玻璃材质，只铺纯色圆角，几十毫秒出图。"""
        self._home_preview_job = None
        if not getattr(self, "home", None) or not self.home.winfo_exists():
            return
        if self._home_size == (self.home.winfo_width(), self.home.winfo_height()):
            return
        self._glass_cheap = True
        _job = self._home_draw_job
        try:
            self._draw_home_now(force=True)
        except Exception:
            pass
        finally:
            self._glass_cheap = False
            # _draw_home_now 进门就把 _home_draw_job 置空，这里要还回去，
            # 否则拖动中再来的 Configure 取消不掉那一次整页重绘，会白画两遍。
            self._home_draw_job = _job

    def _draw_home_now(self, force: bool = False) -> None:
        self._home_draw_job = None
        cheap = bool(getattr(self, "_glass_cheap", False))
        if not getattr(self, "home", None) or not self.home.winfo_exists():
            return
        w = self.home.winfo_width()
        h = self.home.winfo_height()
        if w < 80 or h < 80:
            self.home.after_idle(self._draw_home)
            return
        if not force and not self._home_dirty and self._home_size == (w, h):
            return
        cv = self.home
        self._stop_home_flow()
        cv.delete("all")
        # 这一帧的玻璃材质图清单要重置：旧代码只 append 不清，每重画一次首页就
        # 多留一整套 PhotoImage（1240×700 一张约 3.5MB，六张卡一趟就是 20MB），
        # 拖窗口十几下内存就吃满，Tk 分配位图也越来越慢。画面是整页重画的，
        # 旧引用没有任何地方还会用到。
        self._gl_keep = []
        self._home_hits = []

        # 电商数据大屏（TK / 抖音 双平台）：整页替换原“工作台”首页
        try:
            if self._draw_ecom_dash(w, h):
                if not cheap:
                    self._home_size = (w, h)
                    self._home_dirty = False
                return
        except Exception as exc:
            # 大屏画崩了不能整页空白，退回宇宙首页，同时把原因写进日志
            try:
                app_log.warn("电商大屏绘制", exc)
            except Exception:
                pass
        try:
            if self._draw_cosmic_home(w, h):
                if not cheap:
                    self._home_size = (w, h)
                    self._home_dirty = False
                return
        except Exception:
            pass

        # 参考图里的核心语言：玻璃底（有光影层次）、轻玻璃卡、圆角、深色主按钮
        bg_img = None
        # 廉价预览帧跳过 backdrop：那是一张 w×h 的整窗渐变+噪点位图，拖动时尺寸
        # 每帧都在变，等于每帧重烘一张大图。直接用 Canvas 矢量渐变顶上，肉眼几乎一样。
        if not cheap:
            try:
                bg_img = glass.backdrop(w, h)
                if bg_img is not None:
                    self._home_plain_bg = glass.photo(bg_img)
                    cv.create_image(0, 0, anchor="nw", image=self._home_plain_bg, tags="home_bg")
            except Exception:
                bg_img = None
        if bg_img is None:
            self._vgrad(0, 0, w, h, "#F4F6F9", "#DCE1E7", tags="home_bg")
            cv.create_oval(w - 430, -170, w + 150, 420, fill="#75878E", outline="", tags="home_bg")

        m = self._metrics()
        fm_ok = self._fastmoss_ok()
        now = time.localtime()
        date_text = time.strftime("%Y.%m.%d", now) + " · 星期" + "一二三四五六日"[now.tm_wday]
        hour = now.tm_hour
        greeting = "早上好" if 6 <= hour < 12 else ("下午好" if 12 <= hour < 18 else "晚上好")

        side_x, side_y, side_w = 24, 24, 196
        side_h = h - 48
        content_x = side_x + side_w + 26
        content_right = w - 24
        content_w = max(400, content_right - content_x)
        kpi_y = 124
        kpi_h = max(154, min(178, int(h * 0.20)))
        action_h = max(154, min(192, int(h * 0.20)))

        self._draw_sidebar(side_x, side_y, side_w, side_h, fm_ok)
        self._draw_topbar(content_x, content_right, content_w, greeting, date_text, fm_ok)

        gap = 12
        hero_w = int(content_w * 0.36)
        small_w = (content_w - hero_w - gap * 3) / 3
        self._draw_kpi_hero(content_x, kpi_y, hero_w, kpi_h, m)
        x = content_x + hero_w + gap
        self._draw_metric_card(x, kpi_y, small_w, kpi_h, "今日新增", m["today"],
                               "今天首次入库" if m["today"] else "今天还没有新商品", C["ok"])
        x += small_w + gap
        self._draw_metric_card(x, kpi_y, small_w, kpi_h, "待核数据", m["review"],
                               "风险提示 / 缺失字段" if m["review"] else "当前没有待核项", C["warn"])
        x += small_w + gap
        self._draw_metric_card(x, kpi_y, small_w, kpi_h, "异常提醒", m["abnormal"],
                               "异常数字 / 校验失败" if m["abnormal"] else "当前没有异常", C["err"])

        section_y = kpi_y + kpi_h + 24
        self._txt(content_x, section_y, "今天先做", 12, C["text"], "bold")
        self._txt(content_right, section_y + 1, "一个窗口 · 两个入口", 8, "#6B7783", anchor="e")
        cards_y = section_y + 26
        sel_w = content_w
        self._draw_selection_card(content_x, cards_y, sel_w, action_h)

        rules_y = cards_y + action_h + 16
        rules_h = max(122, h - 24 - rules_y)
        rules_w = int(content_w * 0.64)
        self._draw_rules(content_x, rules_y, rules_w, rules_h)
        self._draw_status_panel(content_x + rules_w + gap, rules_y,
                                content_w - rules_w - gap, rules_h, m, fm_ok)
        self._draw_kb_focus()
        if not cheap:
            self._home_size = (w, h)
            self._home_dirty = False

    # ------------------------------------------------------------ 电商数据大屏
    def _dash_plat_file(self):
        try:
            return str(selection_data.OUTPUT_DIR) + os.sep + "dash_platform.json"
        except Exception:
            return ""

    def _dash_plat_load(self) -> str:
        """记住上次选的平台；没记过就按库里已有数据猜，别让用户一进来看到空屏。"""
        path = self._dash_plat_file()
        if path and os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    v = str((json.load(fh) or {}).get("plat") or "")
                if v in DASH_PLATFORMS:
                    return v
            except Exception:
                pass
        for plat in ("TK", "抖音"):
            try:
                if selection_store.latest_rows(DASH_PLATFORMS[plat][0], limit=1):
                    return plat
            except Exception:
                pass
        return "选择平台"

    def _dash_plat_save(self, plat: str) -> None:
        path = self._dash_plat_file()
        if not path or plat not in DASH_PLATFORMS:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"plat": plat}, fh, ensure_ascii=False)
        except Exception:
            pass

    @staticmethod
    def _dash_region(row: Dict[str, Any], plat: str) -> str:
        """把一条商品归到区域：TK 按国家；抖音按省市，识别不到的落“其他地区”。"""
        country = str(row.get("国家/地区") or "").strip()
        if plat == "TK":
            return country or "未知市场"
        # 抖音：字段里本身就是省市就直接用
        if country:
            for r in DASH_CN_REGIONS:
                if r in country:
                    return r
        blob = f"{row.get('标题') or ''} {row.get('店铺') or ''}"
        for city in DASH_CITY_WORDS:
            if city in blob:
                return city
        return "其他地区"

    def _dash_data(self, plat: str) -> Dict[str, Any]:
        """按平台取大屏数据；数据全部来自本机商品库，取不到就如实留零。"""
        out: Dict[str, Any] = {
            "plat": plat, "label": plat, "sub": "",
            "has": False, "total": 0, "today": 0, "sales7": 0.0, "gmv7": 0.0,
            "comm": 0.0, "top": [], "cats": [], "trend": [0] * 7,
            "radar": [0.0] * 5, "health": 0.0, "runs": 0,
            "regions": [], "cat_money": [], "currency": "RM", "updated": "",
        }
        if plat not in DASH_PLATFORMS:
            out["label"] = "选择平台"
            out["sub"] = "左上角选 TK 或抖音，整屏数据跟着切"
            out["trend"] = [0] * 7
            return out

        key, label, sub = DASH_PLATFORMS[plat]
        out["label"], out["sub"] = label, sub
        rows: List[Dict[str, Any]] = []
        try:
            rows = selection_store.latest_rows(key, limit=400) or []
        except Exception:
            rows = []
        try:
            out["runs"] = int(selection_store.outcome_stats(key).get("runs", 0) or 0)
        except Exception:
            out["runs"] = 0

        fields = ("标题", "售价下限", "近7天销量", "佣金比例")
        cats: Dict[str, int] = {}
        cat_money: Dict[str, float] = {}
        regions: Dict[str, float] = {}
        region_cnt: Dict[str, int] = {}
        region_pct: Dict[str, float] = {}
        days = [0] * 7
        base = time.localtime()
        day_keys = []
        for i in range(6, -1, -1):
            t = time.localtime(time.time() - i * 86400)
            day_keys.append(time.strftime("%Y-%m-%d", t))
        items = []
        latest_seen = ""
        for r in rows:
            sales = _dash_num(r.get("近7天销量"))
            gmv = _dash_num(r.get("近7天销售额") or r.get("近7天GMV") or r.get("总GMV"))
            pct = _dash_num(r.get("佣金比例"))
            if pct > 1.5:      # "12.5%" 已按显示值进来，压成 0.125
                pct = pct / 100.0
            sold = str(r.get("采集时间") or "")[:10]
            seen = str(r.get("采集时间") or r.get("最近采集时间") or "")
            if seen > latest_seen:
                latest_seen = seen
            region = self._dash_region(r, plat)
            items.append({
                "title": str(r.get("标题") or "(无标题)"),
                "shop": str(r.get("店铺") or ""),
                "cat": str(r.get("类目") or "未分类"),
                "region": region,
                "sales": sales, "gmv": gmv, "pct": pct,
            })
            out["sales7"] += sales
            out["gmv7"] += gmv
            out["comm"] += gmv * pct
            regions[region] = regions.get(region, 0.0) + gmv
            region_cnt[region] = region_cnt.get(region, 0) + 1
            region_pct[region] = region_pct.get(region, 0.0) + pct
            if sold:
                today_key = time.strftime("%Y-%m-%d", base)
                if sold == today_key:
                    out["today"] += 1
                if sold in day_keys:
                    days[day_keys.index(sold)] += 1
            cat = str(r.get("类目") or "未分类").split("/")[0]
            cats[cat] = cats.get(cat, 0) + 1
            cat_money[cat] = cat_money.get(cat, 0.0) + gmv

        out["total"] = len(rows)
        out["has"] = bool(rows)
        out["trend"] = days or [0] * 7
        out["top"] = sorted(items, key=lambda i: i["sales"], reverse=True)[:5]
        out["cats"] = sorted(cats.items(), key=lambda kv: kv[1], reverse=True)[:5]
        out["cat_money"] = sorted(cat_money.items(), key=lambda kv: kv[1], reverse=True)[:5]
        out["updated"] = latest_seen[5:16] if latest_seen else ""
        total_money = sum(regions.values()) or 1.0
        out["regions"] = [
            {"name": name, "money": money, "share": money / total_money,
             "count": region_cnt.get(name, 0),
             "comm": (region_pct.get(name, 0.0) / max(1, region_cnt.get(name, 0)))}
            for name, money in sorted(regions.items(), key=lambda kv: kv[1], reverse=True)[:6]
        ]
        out["currency"] = "RM" if plat == "TK" else "¥"

        # ---- 雷达五维：销量热度 / 动销广度 / 佣金空间 / 类目分散 / 数据完整度
        peak = max([i["sales"] for i in items] + [1.0])
        act = len([i for i in items if i["sales"] > 0]) / max(1, len(items))
        pct_avg = (sum(i["pct"] for i in items) / len(items)) if items else 0.0
        spread = len(cats) / max(1, len(items))
        filled = 0
        for r in rows:
            for f in fields:
                if str(r.get(f) or "").strip():
                    filled += 1
        health = filled / max(1, len(rows) * len(fields))
        if items:
            out["radar"] = [
                min(1.0, (out["sales7"] / 7.0) / (peak * max(1, len(items))) * 3.0) if peak else 0.0,
                act, min(1.0, pct_avg / 0.25), min(1.0, spread * 2.4), health,
            ]
        out["health"] = health

        if not rows:
            # 没有真实数据就如实留空：不编样例商品、样例地区、样例趋势。
            # 图表处在 dash2 侧显示空态提示，用户跑一轮采集后自动变成真实值。
            out["currency"] = "RM" if plat == "TK" else "¥"
            out["updated"] = ""
            out["top"] = []
        return out

    def _dash_card(self, x1: float, y1: float, x2: float, y2: float, title: str,
                   note: str = "", accent: str = "") -> None:
        """深色玻璃卡：外扩一圈更暗的底做"厚度"，顶边一条亮线压出玻璃高光。"""
        acc = accent or DASH["cyan"]
        cv = self.home
        _round_rect(cv, x1 - 1, y1 - 1, x2 + 1, y2 + 1, 17, fill="#061219",
                    outline="", width=0)
        _round_rect(cv, x1, y1, x2, y2, 16, fill=DASH["panel"],
                    outline=DASH["line"], width=1)
        # 顶部高光：中间亮、两端淡，像玻璃边缘吃到一道光
        cv.create_line(x1 + 18, y1 + 1, x1 + (x2 - x1) * 0.55, y1 + 1,
                       fill="#2C5C6B")
        # 左上小色条 + 标题
        cv.create_line(x1 + 16, y1 + 16, x1 + 16, y1 + 34, fill=acc, width=3)
        self._txt(x1 + 26, y1 + 25, title, 11, DASH["text"], "bold")
        if note:
            # 只有真放得下才画右侧小注：卡片窄的时候宁可不画，也不能压到标题上
            try:
                tw = _font(11, "bold").measure(title)
                nw = _font(8).measure(note)
                fits = (x1 + 26 + tw + 18) < (x2 - 14 - nw)
            except Exception:
                fits = True
            if fits:
                self._txt(x2 - 14, y1 + 25, note, 8, DASH["dim"], anchor="e")

    def _dash_kpi(self, x: float, y: float, cw: float, ch: float, title: str,
                  value: str, note: str, accent: str, icon: str = "") -> None:
        cv = self.home
        _round_rect(cv, x - 1, y - 1, x + cw + 1, y + ch + 1, 17, fill="#061219",
                    outline="", width=0)
        _round_rect(cv, x, y, x + cw, y + ch, 16, fill=DASH["panel2"],
                    outline=DASH["line"], width=1)
        cv.create_line(x + 16, y + 1, x + cw * 0.62, y + 1, fill="#2C5C6B")
        cv.create_line(x + 14, y + 13, x + cw - 14, y + 13, fill=accent, width=2,
                       stipple="gray50")
        self._txt(x + 18, y + 32, title, 9, DASH["sub"])
        cv.create_text(x + 18, y + ch * 0.60, text=value, anchor="w",
                       fill=accent, font=_font(19, "bold"))
        self._txt(x + 18, y + ch - 20, note, 8, DASH["dim"])
        if icon:
            _round_rect(cv, x + cw - 40, y + 20, x + cw - 14, y + 46, 9,
                        fill="#0B222B", outline="#1D4152", width=1)
            self._txt(x + cw - 27, y + 33, icon, 10, accent, anchor="center")

    # ------------------------------------------------------------ 星野与动效
    def _dash_stars(self, w: int, h: int) -> None:
        """星野：按窗口大小生成一次，缩窗口就重算，平时不参与重绘。"""
        cv = self.home
        key = (int(w // 50), int(h // 50))
        if getattr(self, "_star_key", None) != key:
            rng = random.Random(20261129)
            cnt = max(200, int(w * h / 2600))
            stars: List[Tuple[float, float, float, str]] = []
            for _ in range(cnt):
                x = rng.uniform(2, w - 2)
                y = rng.uniform(2, h - 2)
                r = rng.choice((0.8, 0.9, 1.0, 1.2, 1.4, 1.7, 2.0))
                c = rng.choice(("#B6C8E0", "#D7E3F4", "#FFFFFF", "#9AB0CC",
                                "#C3D2E8", "#8FA3C0"))
                stars.append((x, y, r, c))
            self._star_key = key
            self._stars = stars
        for x, y, r, c in getattr(self, "_stars", []):
            cv.create_oval(x - r, y - r, x + r, y + r, fill=c, outline="",
                           tags=("star",))
        # 挑十几颗做闪烁（数量少，itemconfigure 才不心疼）
        try:
            all_ids = cv.find_withtag("star")
            rng = random.Random(7788)
            picks = all_ids[:]
            rng.shuffle(picks)
            self._star_twinkle = picks[:16]
        except Exception:
            self._star_twinkle = []

    def _dash_fx(self, w: int, h: int) -> None:
        """界面动效层：KPI 扫光、趋势线游标（地球/卫星/星野已随大屏改版去掉）。

        性能：光条/游标图元按布局建一次，之后每帧只改坐标（原来每帧 delete + create）。
        """
        cv = self.home
        t = time.time()
        lines = getattr(self, "_dash_kpi_lines", [])
        tl = getattr(self, "_dash_trend_line", None)
        has_tl = bool(tl and len(tl[0]) >= 2)
        key = (len(lines), round(w, 1), round(h, 1),
               tuple(x[3] for x in lines) if lines else (),
               has_tl, tl[1] if has_tl else "")
        if getattr(self, "_fx_key", None) != key:
            cv.delete("dashfx")
            ids = []
            for _i, (kx1, ky, kx2, col) in enumerate(lines):
                ids.append(cv.create_line(kx1, ky, kx1, ky, fill=col, width=2,
                                          stipple="gray50", tags="dashfx"))
            col = tl[1] if has_tl else DASH["panel"]
            cur = cv.create_oval(0, 0, 0, 0, fill=col, outline="",
                                 state="normal" if has_tl else "hidden",
                                 tags="dashfx")
            halo = cv.create_oval(0, 0, 0, 0, outline=col, width=1,
                                  stipple="gray12",
                                  state="normal" if has_tl else "hidden",
                                  tags="dashfx")
            self._fx_ids = (ids, cur, halo)
            self._fx_key = key
        ids, cur, halo = self._fx_ids
        # 1) KPI 顶边扫光：一条亮光沿着细线走，四张卡错开相位
        for i, (kx1, ky, kx2, col) in enumerate(lines):
            span = max(1.0, kx2 - kx1)
            frac = (t * 0.42 + i * 0.31) % 1.0
            sx = kx1 + span * frac
            cv.coords(ids[i], sx, ky, min(kx2, sx + 42), ky)
        # 2) 趋势线游标：一个亮点沿折线来回走，表示"正在采集中"
        if has_tl:
            pts = tl[0]
            n = len(pts) - 1
            pos = (t * 0.34) % 1.0
            pos = pos * 2 if pos <= 0.5 else (1 - pos) * 2
            f = pos * n
            i = int(min(n - 1, f))
            k2 = f - i
            x = pts[i][0] + (pts[i + 1][0] - pts[i][0]) * k2
            y = pts[i][1] + (pts[i + 1][1] - pts[i][1]) * k2
            cv.coords(cur, x - 3.4, y - 3.4, x + 3.4, y + 3.4)
            cv.coords(halo, x - 7.5, y - 7.5, x + 7.5, y + 7.5)

    # 雷达五维：名称 + 一句人话解释（直接写在卡片里，别让人猜）
    DASH_RADAR_AXES = (
        ("销量热度", "近 7 天卖得多不多"),
        ("动销广度", "有销量的商品占比"),
        ("佣金空间", "平均佣金率高低"),
        ("类目分散", "品类是不是太集中"),
        ("数据完整", "字段齐全程度"),
    )

    def _dash_radar_static(self, cx: float, cy: float, r: float,
                           vals: Optional[List[float]], labels: List[str], accent: str,
                           baseline: Optional[List[float]] = None) -> None:
        """雷达底图 + 数据面（只在整屏重画时画一次，动画只刷扫描）。"""
        cv = self.home
        cv.delete("radarbase")
        n = len(labels)
        if not n:
            return
        vals = list(vals) if vals else []
        step = 360.0 / n
        ang0 = -90.0
        base = baseline or DASH_BASELINE

        def pt(i: int, ratio: float):
            a = math.radians(ang0 + i * step)
            return cx + math.cos(a) * r * ratio, cy + math.sin(a) * r * ratio

        # 底盘：外环轻微填充，做出“仪表盘”的层次
        outer = []
        for i in range(n):
            x, y = pt(i, 1.0)
            outer.extend((x, y))
        cv.create_polygon(outer, outline="#2C2D35", fill="#141519", width=1,
                          tags="radarbase")
        # 三层刻度环
        for ring in (0.25, 0.5, 0.75):
            poly = []
            for i in range(n):
                x, y = pt(i, ring)
                poly.extend((x, y))
            cv.create_polygon(poly, outline="#26272E", fill="", width=1, tags="radarbase")
        # 轴线
        for i in range(n):
            x, y = pt(i, 1.0)
            cv.create_line(cx, cy, x, y, fill="#26272E", tags="radarbase")
        # 轴名（贴着环外一点点，别飘到卡片边缘）
        for i in range(n):
            lx, ly = pt(i, 1.24)
            anchor = "center"
            if lx < cx - 6:
                anchor = "e"
            elif lx > cx + 6:
                anchor = "w"
            cv.create_text(lx, ly, text=labels[i], anchor=anchor,
                           fill=DASH["sub"], font=_font(7, "bold"), tags="radarbase")

        # 同类基线（虚线）
        if base and len(base) == n:
            bpoly = []
            for i, v in enumerate(base):
                x, y = pt(i, max(0.04, min(1.0, float(v))))
                bpoly.extend((x, y))
            cv.create_polygon(bpoly, outline="#4B4C55", fill="", width=1,
                              dash=(4, 3), tags="radarbase")

        # 当前值：半透明填充（stipple 模拟透明度）+ 亮边
        poly = []
        for i, v in enumerate(vals[:n]):
            x, y = pt(i, max(0.04, min(1.0, float(v))))
            poly.extend((x, y))
        if len(poly) >= n * 2:
            cv.create_polygon(poly, outline=accent,
                              fill=_dash_tint(accent, DASH["panel"], 0.20),
                              stipple="gray50", width=2, tags="radarbase")
            for i, v in enumerate(vals[:n]):
                vv = max(0.04, min(1.0, float(v)))
                x, y = pt(i, vv)
                cv.create_oval(x - 2.6, y - 2.6, x + 2.6, y + 2.6, fill=accent,
                               outline="", tags="radarbase")

    def _dash_radar_sweep(self, cx: float, cy: float, r: float, angle: float,
                          accent: str, pulse: float = 0.0) -> None:
        """扫描扇 + 呼吸脉冲环。

        以前是一根从圆心射出去的线（用户说"中间这一条线像啥呀"），
        现在改成一片有淡出梯度的扇形：读起来就是雷达在转，不是一根棍子。

        性能：图元建一次、之后只改角度/坐标（不再每帧 delete + create + tag_lower）。
        Tk 里"重建 + 点阵 stipple"是最贵的一步，复用后单帧从 ~10ms 降到 1–2ms。
        """
        cv = self.home
        key = (round(cx, 1), round(cy, 1), round(r, 1), accent)
        if getattr(self, "_sweep_key", None) != key:
            cv.delete("radarsweep")
            beam = _dash_tint(accent, DASH["panel"], 0.16)
            # 1) 扇面：很淡的一层，只用来"打亮"正在扫的那一块，不抢数据面
            ids = [cv.create_arc(cx - r, cy - r, cx + r, cy + r,
                                 start=0, extent=26.0, style="pieslice",
                                 fill=beam, outline="", tags="radarsweep")]
            seg = 7.0
            cols = (accent, accent, _dash_tint(accent, DASH["panel"], 0.45),
                    _dash_tint(accent, DASH["panel"], 0.45),
                    _dash_tint(accent, DASH["panel"], 0.80))
            widths = (3, 2, 2, 1, 1)
            for i in range(5):
                ids.append(cv.create_arc(cx - r, cy - r, cx + r, cy + r,
                                         start=0, extent=seg, style="arc",
                                         outline=cols[i], width=widths[i],
                                         tags="radarsweep"))
            pulse_id = cv.create_oval(cx - 1, cy - 1, cx + 1, cy + 1,
                                      outline=accent, width=1,
                                      state="hidden", tags="radarsweep")
            dot = cv.create_oval(cx - 2.0, cy - 2.0, cx + 2.0, cy + 2.0,
                                 fill=accent, outline="", tags="radarsweep")
            self._sweep_ids = (ids, pulse_id, dot)
            self._sweep_key = key
            # 光束压到雷达网格下面：数据面永远清晰，扫描只当背景光（只做一次）
            try:
                cv.tag_lower("radarsweep", "radarbase")
            except Exception:
                pass
        ids, pulse_id, _dot = self._sweep_ids
        # 1) 扇面角度
        cv.itemconfigure(ids[0], start=90.0 - (angle + 26.0))
        # 2) 外环扫描弧：沿圆边跑的一道光，带渐暗拖尾
        seg = 7.0
        for i in range(5):
            a = angle - i * seg
            cv.itemconfigure(ids[i + 1], start=90.0 - (a + seg + 0.6), extent=seg)
        # 3) 圆心脉冲：一圈从中间扩到边缘再消失
        if 0.02 < pulse < 1.0:
            rr = r * pulse
            cv.coords(pulse_id, cx - rr, cy - rr, cx + rr, cy + rr)
            if cv.itemcget(pulse_id, "state") == "hidden":
                cv.itemconfigure(pulse_id, state="normal")
        elif cv.itemcget(pulse_id, "state") != "hidden":
            cv.itemconfigure(pulse_id, state="hidden")

    DASH_LAND_BOXES = (
        (-18, 52, -35, 37),    # 非洲
        (-11, 45, 36, 71),     # 欧洲
        (40, 145, 3, 72),      # 亚洲
        (60, 180, 50, 72),     # 西伯利亚
        (95, 122, -11, 22),    # 东南亚
        (112, 155, -39, -10),  # 澳洲
        (-170, -52, 24, 73),   # 北美
        (-82, -34, -56, 13),   # 南美
        (-56, -20, 59, 84),    # 格陵兰
    )

    @classmethod
    def _dash_on_land(cls, lon: float, lat: float) -> bool:
        for x1, x2, y1, y2 in cls.DASH_LAND_BOXES:
            if x1 <= lon <= x2 and y1 <= lat <= y2:
                return True
        return False

    def _dash_radar_bars(self, x: float, y: float, right: float, h: float,
                         vals: Optional[List[float]], accent: str) -> None:
        """五项分数条：雷达看形状，这里给具体数值，卡片不空。"""
        cv = self.home
        n = len(self.DASH_RADAR_AXES)
        rowh = max(26.0, min(38.0, h / n))
        for i, (name, _tip) in enumerate(self.DASH_RADAR_AXES):
            ry = y + i * rowh
            v = float(vals[i]) if (vals and i < len(vals)) else 0.0
            v = max(0.0, min(1.0, v))
            self._txt(x, ry, name, 7, DASH["sub"])
            self._txt(right, ry, f"{v * 100:.0f}", 7,
                      accent if v > 0.02 else DASH["dim"], "bold", anchor="e")
            by = ry + 9
            cv.create_rectangle(x, by, right, by + 4, fill="#0E2029", outline="")
            if v > 0.02:
                cv.create_rectangle(x, by, x + (right - x) * v, by + 4,
                                    fill=accent, outline="")

    def _dash_radar_note(self, x: float, y: float, w: float,
                         vals: Optional[List[float]], accent: str) -> None:
        """用一句人话告诉用户：哪项最弱、哪项最强，省得自己对着网格算。"""
        if not vals:
            return
        names = [a[0] for a in self.DASH_RADAR_AXES]
        pairs = [(float(v), names[i]) for i, v in enumerate(vals[:len(names)])]
        if not pairs:
            return
        lo = min(pairs)
        hi = max(pairs)
        self.home.create_rectangle(x, y - 3, x + 8, y + 3, fill=DASH["err"], outline="")
        self._txt(x + 14, y, f"短板 · {lo[1]} {lo[0] * 100:.0f}", 8, DASH["sub"])
        self.home.create_rectangle(x, y + 16 - 3, x + 8, y + 16 + 3,
                                   fill=DASH["ok"], outline="")
        self._txt(x + 14, y + 16, f"强项 · {hi[1]} {hi[0] * 100:.0f}", 8, DASH["sub"])

    def _dash_earth(self, cx: float, cy: float, R: float, rot_deg: float,
                    accent: str) -> None:
        """真实地球：Blue Marble 日面 + 城市夜灯 + 晨昏线 + 大气辉光。

        优先用贴图逐像素渲染（earth_render）；万一贴图缺失/渲染失败，
        自动退回原来的点云球，绝不给用户一个空白圆。
        """
        cv = self.home
        cv.delete("earth")
        done = False
        try:
            from .earth_render import renderer
            size = int(max(96, min(720, R * 2.32)))
            img = renderer.frame(rot_deg, size)
            if img is not None:
                key = (size, int(round(float(rot_deg) / 1.2)))
                photo = getattr(self, "_earth_photo", None)
                if photo is None or getattr(self, "_earth_photo_key", None) != key:
                    from PIL import ImageTk
                    photo = ImageTk.PhotoImage(img, master=self.home)
                    self._earth_photo = photo
                    self._earth_photo_key = key
                cv.create_image(cx, cy, image=photo, tags="earth")
                # 轨道圈贴在球缘附近（不能超出卡片，免得压到隔壁的卡片上）
                for rr, sq in ((1.10, 0.26), (1.16, 0.20)):
                    cv.create_oval(cx - R * rr, cy - R * rr * sq,
                                   cx + R * rr, cy + R * rr * sq,
                                   outline="#26344A", width=1, stipple="gray12",
                                   tags="earth")
                done = True
        except Exception:
            done = False
        if not done:
            self._dash_earth_dots(cx, cy, R, rot_deg, accent)

    def _dash_earth_dots(self, cx: float, cy: float, R: float, rot_deg: float,
                         accent: str) -> None:

        # 外圈两道极细环，压住球体边界
        cv.create_oval(cx - R - 11, cy - R - 11, cx + R + 11, cy + R + 11,
                       outline="#0E2029", width=1, tags="earth")
        cv.create_oval(cx - R - 4, cy - R - 4, cx + R + 4, cy + R + 4,
                       outline="#173744", width=1, tags="earth")

        # 球体：多圈细步长叠出左上高光的哑光渐变（24 圈，基本看不出色带）
        ox, oy = -R * 0.18, -R * 0.22
        steps = 24
        for i in range(steps):
            k = 1.0 - 0.030 * i
            col = _dash_tint("#39404F", "#0A0B0F", 0.04 + 0.26 * (i / (steps - 1.0)))
            cv.create_oval(cx + ox - R * k, cy + oy - R * k,
                           cx + ox + R * k, cy + oy + R * k,
                           fill=col, outline="", tags="earth")

        # 纬线（透视椭圆）
        for lat in (-60, -30, 0, 30, 60):
            l = math.radians(lat)
            rx = R * math.cos(l)
            ry = rx * 0.30
            y = cy - R * math.sin(l)
            cv.create_oval(cx - rx, y - ry, cx + rx, y + ry,
                           outline="#173744", width=1, tags="earth")
        # 经线
        for lon in (-60, -30, 0, 30, 60):
            lo = math.radians(lon)
            rx = R * abs(math.sin(lo)) if lon else 0.0
            if lon == 0:
                cv.create_line(cx, cy - R, cx, cy + R, fill="#173744", tags="earth")
            else:
                cv.create_oval(cx - rx, cy - R, cx + rx, cy + R,
                               outline="#173744", width=1, tags="earth")

        # 球面点云：按大陆轮廓取点，远看真像地球；坐标只算一次，每帧只做投影
        dots = getattr(self, "_dash_dots", None)
        if not dots:
            rng = random.Random(20261129)
            dots = []
            for lat in range(-56, 84, 4):
                for lon in range(-180, 180, 4):
                    if not self._dash_on_land(lon, lat):
                        continue
                    if rng.random() < 0.10:
                        continue
                    dots.append((lat + rng.uniform(-1.2, 1.2),
                                 lon + rng.uniform(-1.2, 1.2)))
            self._dash_dots = dots

        def project(lon: float, lat: float):
            lo = math.radians(lon + rot_deg)
            la = math.radians(lat)
            x = math.cos(la) * math.sin(lo)
            z = math.cos(la) * math.cos(lo)
            y = math.sin(la)
            return cx + R * x, cy - R * y, z

        for lat, lon in dots:
            px, py, z = project(lon, lat)
            if z < -0.02:
                continue
            k = max(0.0, min(1.0, z))
            size = 0.6 + 0.9 * k
            col = "#ADBECD" if k > 0.45 else ("#7C8FA3" if k > 0.18 else "#5E6E7E")
            cv.create_oval(px - size, py - size, px + size, py + size,
                           fill=col, outline="", tags="earth")

        # 边缘描边压暗，让球真正“圆”起来
        cv.create_oval(cx - R, cy - R, cx + R, cy + R,
                       outline="#101115", width=2, tags="earth")
        cv.create_oval(cx - R + 1, cy - R + 1, cx + R - 1, cy + R - 1,
                       outline="#3A3D47", width=1, tags="earth")

    @staticmethod
    def _dash_cut(text: str, n: int) -> str:
        t = str(text or "").strip()
        return t if len(t) <= n else t[:max(1, n - 1)] + "…"

    # ============================================================ 电商数据大屏
    # 深青蓝玻璃大屏：近黑 navy 底 + 青绿主色 + 金橙点缀。
    # 口径：数字都能一句话读懂（标题带单位，副标说明怎么来的）；
    # 销售额与实时订单先留空，等店铺数据接入后再实时填。
    def _draw_ecom_dash(self, w: int, h: int) -> bool:
        """首页 = 网页层（docs/shell.html 内承载三个业务页）。

        深色数据大屏已按用户要求整体删除；首页默认停在半自动选品，其余两页
        在同一个 shell 文档里预载，切页只切显隐。
        """
        job = getattr(self, "_dash_anim_job", None)
        if job:
            try:
                self.after_cancel(job)
            except Exception:
                pass
        self._dash_anim_job = None
        try:
            from . import web_shell
            if web_shell.draw(self, w, h):
                self._home_size = (w, h)
                self._home_dirty = False
                return True
        except Exception as exc:
            try:
                app_log.warn("网页层", exc)
            except Exception:
                pass
        # 引擎没起来：只给一句人话，不再另画一套版式顶上
        cv = self.home
        cv.create_rectangle(0, 0, w, h, fill="#050A10", outline="")
        self._txt(w / 2, h / 2 - 12, "正在启动", 20, "#E8F1F8",
                  weight="bold", anchor="center")
        self._txt(w / 2, h / 2 + 20,
                  "网页引擎没起来时，到 设置 → 补取运行资源 重新安装 WebView2",
                  11, "#7E8C99", anchor="center")
        self._home_size = (w, h)
        return True

    def _shop_metrics(self) -> Dict[str, Any]:
        """店铺成交数据：接了店铺就有，没接返回空 dict（大屏对应位置留空）。"""
        try:
            from . import config as _cfg
            shop = (_cfg.load_config().get("shop") or {})
            if isinstance(shop, dict) and shop.get("gmv"):
                return shop
        except Exception:
            pass
        return {}

    def _dash_orders_empty(self, x: float, y: float, w: float, h: float,
                           d: Dict[str, Any], acc: str) -> None:
        """实时订单：表头 + 三行虚线占位 + 一句人话说明（等店铺数据接入）。"""
        cv = self.home
        hy = y + 56
        hx1, hx2, hx3 = x + 18, x + int(w * 0.42), x + w - 16
        self._txt(hx1, hy, "订单号", 8, DASH["sub"], "bold")
        self._txt(hx2, hy, "商品 / 店铺", 8, DASH["sub"], "bold")
        self._txt(hx3, hy, "金额", 8, DASH["sub"], "bold", anchor="e")
        cv.create_line(x + 16, hy + 12, x + w - 16, hy + 12, fill="#1B3440")
        for i in range(3):
            ry = hy + 40 + i * 34
            cv.create_line(x + 16, ry + 18, x + w - 16, ry + 18,
                           fill="#132A34", dash=(3, 5))
            self._txt(x + 18, ry, "—", 9, "#3D5560")
            self._txt(x + w - 16, ry, "—", 9, "#3D5560", anchor="e")
        self._txt(x + w / 2.0, y + h - 46, "还没有店铺成交数据", 10, DASH["sub"],
                  "bold", anchor="center")
        self._txt(x + w / 2.0, y + h - 26,
                  "在商品库里绑定店铺后，这里逐笔实时进来", 8, DASH["dim"],
                  anchor="center")

    def _dash_trend_chart(self, x: float, y: float, w: float, h: float,
                          d: Dict[str, Any], acc: str, plat: str) -> None:
        """近 7 天采集趋势：发光面积线 + 峰值标注 + 每点日期。"""
        cv = self.home
        trend = [float(v) for v in (d["trend"] or [0] * 7)]
        px0, px1 = x + 26, x + w - 22
        py0, py1 = y + 66, y + h - 38
        tpeak = max(trend + [1.0])
        for k in range(1, 5):
            gy = py1 - (py1 - py0) * k / 4.0
            cv.create_line(px0, gy, px1, gy, fill="#142833")
            self._txt(px0 - 6, gy, f"{int(tpeak * k / 4)}", 7, "#456A78", anchor="e")
        pts = []
        for i, v in enumerate(trend):
            ppx = px0 + (px1 - px0) * i / max(1, len(trend) - 1)
            ppy = py1 - (py1 - py0) * (v / tpeak)
            pts.append((ppx, ppy))
        if pts:
            poly = [pts[0][0], py1]
            for (ppx, ppy) in pts:
                poly.extend((ppx, ppy))
            poly.extend([pts[-1][0], py1])
            cv.create_polygon(poly, fill="#0C2C32", outline="")
            flat = [c for p in pts for c in p]
            cv.create_line(flat, fill="#0B6B70", width=6, smooth=True,
                           stipple="gray25")
            cv.create_line(flat, fill=acc, width=3, smooth=True, stipple="gray50")
            cv.create_line(flat, fill=acc, width=2, smooth=True)
            for i, (ppx, ppy) in enumerate(pts):
                cv.create_oval(ppx - 3, ppy - 3, ppx + 3, ppy + 3, fill="#04121A",
                               outline=acc, width=1)
                label = time.strftime("%m.%d",
                                      time.localtime(time.time() - (6 - i) * 86400))
                self._txt(ppx, py1 + 14, label, 7, "#4C6D7B", anchor="center")
            hx, hy = pts[-1]
            self._txt(min(hx, x + w - 26), hy - 16,
                      f"{_dash_money(trend[-1])} 条", 9, acc, "bold", anchor="e")
            best = max(range(len(trend)), key=lambda i: trend[i])
            self._txt(x + 20, y + 46,
                      "峰值 " + time.strftime("%m.%d", time.localtime(
                          time.time() - (6 - best) * 86400))
                      + f" · {_dash_money(trend[best])} 条", 8, DASH["dim"])
            self._dash_trend_line = (pts, acc)
        if plat == "选择平台":
            self._txt((px0 + px1) / 2, (py0 + py1) / 2 - 6,
                      "选平台后显示", 9, DASH["dim"], anchor="center")

    DASH_CAT_COLORS = ("#37E8CE", "#FF9F45", "#3FA9F5", "#A98BFF", "#37E39B")

    def _dash_region_card(self, x: float, y: float, w: float, h: float,
                          d: Dict[str, Any], acc: str, plat: str) -> None:
        """区域销售额榜：TOP1 大块 + 下面四行。TK 是国家，抖音是省市/城市。"""
        cv = self.home
        regs = d.get("regions") or []
        cur = d.get("currency") or "RM"
        if plat == "选择平台":
            self._txt(x + w / 2.0, y + h / 2.0, "先选平台", 10, DASH["dim"],
                      anchor="center")
            return
        if not regs:
            self._txt(x + w / 2.0, y + h / 2.0 - 8, "还没有区域数据", 10,
                      DASH["dim"], anchor="center")
            self._txt(x + w / 2.0, y + h / 2.0 + 14, "跑一轮选品后自动出现", 8,
                      DASH["dim"], anchor="center")
            return

        top = regs[0]
        gx1, gy1 = x + 16, y + 52
        gx2 = x + w - 16
        dominant = len(regs) < 3
        gh = 168 if dominant else 116
        _round_rect(cv, gx1, gy1, gx2, gy1 + gh, 12, fill="#0E2029", outline="")
        _round_rect(cv, gx1 + 12, gy1 + 16, gx1 + 58, gy1 + 34, 9, fill=acc, outline="")
        self._txt(gx1 + 35, gy1 + 25, "TOP1", 8, "#0B0B0D", "bold", anchor="center")
        self._txt(gx1 + 68, gy1 + 26, self._dash_cut(top["name"], 9), 15,
                  DASH["text"], "bold")
        self._txt(gx2 - 14, gy1 + 24, f"占 {top['share'] * 100:.0f}%", 8,
                  DASH["sub"], anchor="e")
        self._txt(gx1 + 68, gy1 + (58 if dominant else 54),
                  f"{cur} {_dash_money(top['money'])}" if dominant else
                  f"{cur} {_dash_money(top['money'])}", 24 if dominant else 17,
                  acc, "bold")
        if dominant:
            chips = [f"{int(top.get('count') or 0)} 件商品",
                     f"平均佣金 {float(top.get('comm') or 0) * 100:.1f}%",
                     "近 7 天口径"]
            cx0 = gx1 + 68
            for c in chips:
                tw = max(52.0, 7.2 * len(c) + 16)
                _round_rect(cv, cx0, gy1 + 96, cx0 + tw, gy1 + 116, 9,
                            fill="#102631", outline="#1D4152")
                self._txt(cx0 + tw / 2.0, gy1 + 106, c, 7, DASH["sub"], anchor="center")
                cx0 += tw + 8
        bar_w = gx2 - gx1 - 28
        bar_y = gy1 + gh - 22
        cv.create_rectangle(gx1 + 14, bar_y, gx1 + 14 + bar_w, bar_y + 8,
                            fill="#173744", outline="")
        cv.create_rectangle(gx1 + 14, bar_y,
                            gx1 + 14 + max(3.0, bar_w * top["share"]), bar_y + 8,
                            fill=acc, outline="")

        rest = regs[1:5]
        peak = max([r["money"] for r in rest] + [1.0])
        avail = (y + h - 20) - (gy1 + gh + 12)
        row_h = max(40.0, min(84.0, avail / max(1, len(rest))))
        for idx, r in enumerate(rest):
            ry = gy1 + gh + 16 + idx * row_h
            self._txt(x + 18, ry, f"{idx + 2:02d}", 8, DASH["dim"])
            self._txt(x + 44, ry, self._dash_cut(r["name"], 9), 9, DASH["text"])
            self._txt(x + w - 16, ry, f"{cur} {_dash_money(r['money'])}", 9,
                      DASH["sub"], anchor="e")
            bw = w - 152
            by = ry + 12
            cv.create_rectangle(x + 44, by, x + 44 + bw, by + 5,
                                fill="#26272E", outline="")
            cv.create_rectangle(x + 44, by, x + 44 + max(2.0, bw * r["money"] / peak),
                                by + 5, fill=acc, outline="")

        tip = ("按商品「国家/地区」汇总近 7 天销售额"
               if plat == "TK" else "按标题/店铺里的城市识别，识别不到归其他地区")
        unit = "市场" if plat == "TK" else "地区"
        cover = f"共覆盖 {len(regs)} 个{unit}"
        if len(regs) < 2:
            cover += " · 其余暂无销售数据"
        # 市场太单一时，用两行说明把空白填得有信息量
        if len(regs) < 3:
            iy = gy1 + gh + 16 + len(rest) * row_h + 4
            self._txt(x + 16, iy, f"这张卡＝你的钱来自哪里：榜一就是卖得最多的{unit}",
                      8, DASH["sub"], width=w - 32)
            self._txt(x + 16, iy + 34,
                      f"再多跑 1 个{unit}的榜单，这里才会出现第二、第三名",
                      8, DASH["dim"], width=w - 32)
        self._txt(x + 16, y + h - 24, cover, 8, DASH["sub"])
        self._txt(x + 16, y + h - 10, tip, 7, DASH["dim"])

    def _dash_donut_card(self, x: float, y: float, w: float, h: float,
                         d: Dict[str, Any], acc: str, plat: str) -> None:
        """品类销售额环形图 + 右侧图例（按金额，不按条数）。"""
        cv = self.home
        items = d.get("cat_money") or []
        cur = d.get("currency") or "RM"
        if plat == "选择平台" or not items:
            self._txt(x + w / 2.0, y + h / 2.0, "先选平台" if plat == "选择平台"
                      else "还没有品类数据", 10, DASH["dim"], anchor="center")
            return
        total = sum(float(v) for _n, v in items) or 1.0
        r = max(40.0, min(h * 0.36, w * 0.24))
        dcx, dcy = x + 26 + r, y + h * 0.5 + 4
        start = 90.0
        for idx, (name, money) in enumerate(items):
            col = self.DASH_CAT_COLORS[idx % len(self.DASH_CAT_COLORS)]
            ext = -360.0 * float(money) / total
            cv.create_arc(dcx - r, dcy - r, dcx + r, dcy + r, start=start,
                          extent=max(-359.9, ext), style="arc", outline=col, width=9)
            start += ext
        self._txt(dcx, dcy - 6, cur, 7, DASH["dim"], anchor="center")
        self._txt(dcx, dcy + 10, _dash_money(total), 11, DASH["text"], "bold",
                  anchor="center")
        lx = dcx + r + 22
        top_y = dcy - (len(items) * 24) / 2.0 + 10
        for idx, (name, money) in enumerate(items):
            col = self.DASH_CAT_COLORS[idx % len(self.DASH_CAT_COLORS)]
            ly = top_y + idx * 24
            cv.create_oval(lx - 3, ly - 3, lx + 3, ly + 3, fill=col, outline="")
            self._txt(lx + 8, ly, self._dash_cut(name, 8), 8, DASH["sub"])
            self._txt(x + w - 14, ly, f"{float(money) / total * 100:.0f}%", 8,
                      DASH["sub"], anchor="e")

    def _dash_data_sig(self):
        """商品库的轻量指纹（条数 + 最新采集时间）。同步版只在建首页时算一次。"""
        plat = getattr(self, "_dash_platform", "")
        info = DASH_PLATFORMS.get(plat)
        if not info:
            return None
        try:
            rows = selection_store.latest_rows(info[0], limit=200) or []
            return (len(rows), max([str(r.get("采集时间") or "") for r in rows] + [""]))
        except Exception:
            return None

    def _dash_sig_pull(self):
        """运行期用这个：主线程只读缓存，到点在后台线程查库，避免每 2.4 秒卡一下。"""
        now = time.monotonic()
        if (not getattr(self, "_dash_sig_busy", False)) \
                and now - getattr(self, "_dash_sig_t0", 0.0) > 6.0:
            self._dash_sig_t0 = now
            self._dash_sig_busy = True
            plat = getattr(self, "_dash_platform", "")

            def work():
                try:
                    info = DASH_PLATFORMS.get(plat)
                    if info:
                        rows = selection_store.latest_rows(info[0], limit=200) or []
                        self._dash_sig_next = (len(rows),
                                               max([str(r.get("采集时间") or "") for r in rows] + [""]))
                except Exception:
                    pass
                finally:
                    self._dash_sig_busy = False

            try:
                threading.Thread(target=work, name="dash-signal", daemon=True).start()
            except Exception:
                self._dash_sig_busy = False
        return getattr(self, "_dash_sig_next", None)

    def _dash_tick(self) -> None:
        """动效帧：雷达扫扇 + 地球自转 + 星光/卫星/扫光/游标。

        只删重画动的东西（radarsweep / earth / dashfx），
        卡片、文字、星野这些静态层一次画好就不再碰。
        """
        self._dash_anim_job = None
        _t_frame = time.perf_counter()
        if not getattr(self, "home", None) or not self.home.winfo_exists():
            return
        if not getattr(self, "_dash_live", False) or self._home_dirty:
            return
        # 拖动/缩放窗口期间让出主线程：不跑动效帧，等停手了再继续，拖起来顺手
        if time.monotonic() < getattr(self, "_resize_busy_until", 0.0) \
                or not self.home.winfo_ismapped():
            self._dash_anim_job = self.after(220, self._dash_tick)
            return
        # 窗口切到后台（焦点不在小莹上）时把动效帧降到 1/3，省电也不影响观感
        try:
            foc = self.focus_displayof()
            self._dash_focused = bool(foc) and self.home.winfo_ismapped()
            # 最小化（iconic）时焦点句柄为空，按后台处理，不跑动效帧
            if self.home.winfo_toplevel().state() == "iconic":
                self._dash_focused = False
        except Exception:
            self._dash_focused = True
        # 动画相位按"真实时间"推进，而不是"按帧数"推进。
        # 这样即使为了省 CPU 把帧率降到 2.5fps，雷达转速、脉冲节奏、扫光速度都和别人看到的一模一样，
        # 只是少了中间的采样点 —— 省算力不改观感。
        _now = time.monotonic()
        dt = _now - getattr(self, "_dash_t_last", _now)
        dt = max(0.004, min(0.5, dt))
        self._dash_t_last = _now
        k = dt / 0.016
        self._dash_angle = (getattr(self, "_dash_angle", 0.0) + 3.4 * k) % 360
        self._dash_earth_rot = getattr(self, "_dash_earth_rot", 0.0) - 0.38 * k
        self._dash_pulse = (getattr(self, "_dash_pulse", 0.0) + 0.006 * k) % 1.0
        try:
            w = self.home.winfo_width()
            h = self.home.winfo_height()
            geo = getattr(self, "_dash_geo", None)
            if geo:
                self._dash_radar_sweep(geo[0], geo[1], geo[2], self._dash_angle,
                                       geo[5], self._dash_pulse)
            eg = getattr(self, "_dash_earth_geo", None)
            if eg:
                self._dash_earth(eg[0], eg[1], eg[2], self._dash_earth_rot, eg[3])
            self._dash_fx(w, h)
            # 时钟走字每帧都改一次文字是白费：一秒变一次就够
            clock_txt = time.strftime("%H:%M:%S")
            if clock_txt != getattr(self, "_dash_clock_txt", None):
                self._dash_clock_txt = clock_txt
                self.home.itemconfigure("dashclock", text=clock_txt)
        except Exception:
            pass
        ticks = getattr(self, "_dash_ticks", 0) + 1
        self._dash_ticks = ticks
        sig = self._dash_sig_pull() if ticks % 30 == 0 else getattr(self, "_dash_sig", None)
        if ticks % 30 == 0 and sig is not None and sig != getattr(self, "_dash_sig", None):
            # 关键：先记住新指纹再重画，否则数据一变就每 2.4 秒整屏重画一次，越跑越卡
            self._dash_sig = sig
            self._home_dirty = True
            self._dash_wake = True
            try:
                self._draw_home_now()
            except Exception:
                pass
            return
        gap = getattr(self, "_dash_tick_gap", 11)
        # 窗口不在前台就降到 15fps：看不见的动画没必要烧 CPU
        if not getattr(self, "_dash_focused", True):
            gap = max(gap * 4, 66)
        # 本帧真实代价 = Python 计算 + Tk 实际重绘（update_idletasks 会把这一帧真的画上屏）
        try:
            self.home.update_idletasks()
        except Exception:
            pass
        cost_ms = (time.perf_counter() - _t_frame) * 1000.0
        # 算力按"用户是否在场"分级（每秒允许的动效算力）：
        #   正在操作 / 刚动过鼠标 3 秒内 → 70ms（帧率拉满，手感最滑）
        #   人还在看但手停了        → 20ms（帧率降下来，但相位按真实时间推进，转速一点不慢）
        #   窗口失焦                → 6ms （纯背景，几乎不动）
        try:
            idle_s = activity.idle_seconds()
        except Exception:
            idle_s = 0.0
        if not getattr(self, "_dash_focused", True):
            budget_ms_per_sec = 6.0
            gap_cap = 600
        elif idle_s < 3.0:
            budget_ms_per_sec = 720.0
            gap_cap = 40
        else:
            budget_ms_per_sec = 20.0
            gap_cap = 600
        self._dash_fps_budget = gap
        need_gap = int(round(cost_ms * 1000.0 / budget_ms_per_sec)) if cost_ms > 0 else gap
        gap = max(11, min(gap_cap, need_gap))
        self._dash_anim_job = self.after(gap, self._dash_tick)

    def _dash_close_menu(self) -> None:
        w = getattr(self, "_dash_menu", None)
        if w is not None:
            try:
                if isinstance(w, tk.Menu):
                    w.unpost()
                w.destroy()
            except Exception:
                pass
            self._dash_menu = None
        self._dash_menu_open = False
        try:
            self.home.delete("dashcombo")
        except Exception:
            pass

    def _dash_pick(self, key: str) -> None:
        self._dash_menu_open = False
        self._dash_set_platform(key)

    def _dash_open_menu(self) -> None:
        """点左上“选择平台”：在画布上摊开下拉，选完立刻换整屏口径。"""
        self._dash_close_menu()
        self._dash_menu_open = True
        self._home_dirty = True
        try:
            self._draw_home_now()
        except Exception:
            pass

    def _dash_set_platform(self, plat: str) -> None:
        self._dash_close_menu()
        self._dash_platform = plat
        self._dash_plat_save(plat)
        self._dash_angle = 210.0
        self._dash_geo = None
        self._home_dirty = True
        try:
            self._draw_home_now()
        except Exception:
            pass

    def _stop_home_flow(self) -> None:
        # 大屏的雷达动画也要停，否则切页后还在后台抢主线程重画
        job = getattr(self, "_dash_anim_job", None)
        if job:
            try:
                self.after_cancel(job)
            except Exception:
                pass
        self._dash_anim_job = None
        self._dash_live = False
        try:
            wv = getattr(self, "_d2_wave", None)
            if wv is not None:
                wv.stop()
                self._d2_wave = None
        except Exception:
            pass
        flow = getattr(self, "_home_flow", None)
        if flow is not None:
            try:
                flow.stop(clear=True)
            except Exception:
                pass
        self._home_flow = None

    def _draw_cosmic_home(self, w: int, h: int) -> bool:
        """深紫宇宙风的首页：流动星云背景 + 暗玻璃卡片，入口和指标全部保留。"""
        # 浅色（纯白底）主题：跳过整套深紫星云首页，改走下方浅色兜底绘制分支。
        from .cosmic_ui import LIGHT_THEME
        if LIGHT_THEME:
            return False
        m = self._metrics()
        fm_ok = self._fastmoss_ok()
        now = time.localtime()
        date_text = time.strftime("%Y.%m.%d", now) + " · 星期" + "一二三四五六日"[now.tm_wday]

        # 先铺一层会漂移的星云，再压上行星背景；最后把星云抬到背景之上、
        # 但仍在所有卡片之下，形成“背景在流动、内容仍然清楚”的层次。
        self._home_flow = CosmicFlow(
            self.home, base=False, stars=62, glows=3, tag="home_flow",
            fps=20, auto_resize=False, lower=False, defer=False, seed=20261126)
        self._draw_cosmic_background(w, h)
        if getattr(self, "_home_bg_item", None):
            self._home_flow.raise_above(self._home_bg_item)
        self._draw_cosmic_sidebar(24, 24, 176, h - 48, fm_ok)
        right = w - 24
        content_x = 226
        content_w = max(420, right - content_x)
        self._draw_cosmic_topbar(content_x, right, content_w, date_text, fm_ok)

        hero_top = 88
        hero_h = max(178, min(286, int(h * 0.27)))
        self._draw_cosmic_hero(content_x, hero_top, content_w, hero_h)

        kpi_y = hero_top + hero_h + 4
        kpi_h = max(98, min(126, int(h * 0.125)))
        gap = 10
        hero_w = int(content_w * 0.32)
        small_w = (content_w - hero_w - gap * 3) / 3
        self._draw_cosmic_total(content_x, kpi_y, hero_w, kpi_h, m)
        x = content_x + hero_w + gap
        self._draw_cosmic_metric(x, kpi_y, small_w, kpi_h, "今日新增", m["today"],
                                 "今天首次入库", "#1F7A4C")
        x += small_w + gap
        self._draw_cosmic_metric(x, kpi_y, small_w, kpi_h, "待核数据", m["review"],
                                 "风险 / 缺失字段", "#9A6414")
        x += small_w + gap
        self._draw_cosmic_metric(x, kpi_y, small_w, kpi_h, "异常提醒", m["abnormal"],
                                 "异常数字 / 校验失败", "#FB7185")

        section_y = kpi_y + kpi_h + 14
        self._txt(content_x, section_y, "今天先做", 10, "#F5F1FF", "bold")
        self._txt(right, section_y + 1, "一个窗口 · 两个入口", 7, C["sub"], anchor="e")
        cards_y = section_y + 22
        action_h = max(116, min(162, int(h * 0.165)))
        sel_w = content_w
        self._draw_cosmic_selection_card(content_x, cards_y, sel_w, action_h)

        rules_y = cards_y + action_h + 14
        rules_h = max(96, h - 24 - rules_y)
        rules_w = int(content_w * 0.64)
        self._draw_cosmic_rules(content_x, rules_y, rules_w, rules_h)
        self._draw_cosmic_status(content_x + rules_w + gap, rules_y,
                                 content_w - rules_w - gap, rules_h, m, fm_ok)
        return True

    def _bg_asset_path(self) -> str:
        asset_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets")
        path = os.path.join(asset_dir, "home_cosmic_bg.jpg")
        if not os.path.exists(path):
            path = os.path.join(asset_dir, "home_cosmic_bg.png")
        return path

    def _raise_flow_above_bg(self) -> None:
        flow = getattr(self, "_home_flow", None)
        if flow is not None and getattr(self, "_home_bg_item", None):
            try:
                flow.raise_above(self._home_bg_item)
            except Exception:
                pass

    def _paint_bg_fallback(self, w: int, h: int) -> None:
        # 纯 Canvas 兜底：没有图片也不让首页变白
        try:
            base = self._vgrad(0, 0, w, h, "#070313", "#180A35", tags="home_bg")
            self._home_bg_item = base
            oval = self.home.create_oval(w * 0.15, h * 0.52, w * 1.15, h * 1.25,
                                         fill="#2B1458", outline="", tags="home_bg")
            self._home_bg_item = oval
            for i in range(54):
                x = (i * 137 + 19) % max(1, w)
                y = (i * 79 + 31) % max(1, h)
                r = 1 if i % 5 else 2
                self._home_bg_item = self.home.create_oval(
                    x, y, x + r, y + r, fill="#8B7AC8", outline="", tags="home_bg")
        except Exception:
            pass

    def _draw_cosmic_background(self, w: int, h: int) -> None:
        self._home_bg_item = None
        key = (int(w), int(h))
        # 命中已烘好的 PIL 缓存：主线程只包一层 PhotoImage 直接贴图
        if self._home_bg_pil is not None and self._home_bg_key == key:
            try:
                self._home_bg_photo = ImageTk.PhotoImage(self._home_bg_pil, master=self.home)
                self._home_bg_item = self.home.create_image(
                    0, 0, anchor="nw", image=self._home_bg_photo, tags="home_bg")
                self._raise_flow_above_bg()
                return
            except Exception:
                self._home_bg_pil = None
        # 未命中：先铺兜底渐变避免空白，PIL 解码/缩放/合成挪到后台线程，
        # 烘完经主线程队列回包再贴图，首屏主线程不被图片处理卡住。
        self._paint_bg_fallback(w, h)
        self._raise_flow_above_bg()
        path = self._bg_asset_path()
        if Image is None or ImageTk is None or not os.path.exists(path):
            return
        self._home_bg_gen += 1
        gen = self._home_bg_gen
        t = threading.Thread(target=self._bg_bake, args=(path, w, h, key, gen),
                             daemon=True, name="home-bg-bake")
        self._home_bg_thread = t
        t.start()

    def _bg_bake(self, path: str, w: int, h: int, key, gen: int) -> None:
        try:
            im = Image.open(path).convert("RGB")
            im = ImageOps.fit(im, (w, h), method=Image.LANCZOS)
            # 压暗一档，保证白色字和 KPI 在星云上仍然清楚
            overlay = Image.new("RGBA", (w, h), (4, 2, 16, 58))
            im = Image.alpha_composite(im.convert("RGBA"), overlay).convert("RGB")
        except Exception:
            return
        # 回主线程建 PhotoImage 并贴图；代际不符则丢弃旧结果
        self._ui_post(lambda im=im, key=key, gen=gen: self._bg_baked(im, key, gen))

    def _bg_baked(self, im, key, gen: int) -> None:
        if gen != self._home_bg_gen:
            return
        try:
            self._home_bg_pil = im
            self._home_bg_key = key
            self._home_bg_photo = ImageTk.PhotoImage(im, master=self.home)
            self._home_bg_item = self.home.create_image(
                0, 0, anchor="nw", image=self._home_bg_photo, tags="home_bg")
            self._raise_flow_above_bg()
        except Exception:
            pass

    def _cosmic_panel(self, x1: float, y1: float, x2: float, y2: float,
                      r: int = 20, fill: str = "#0D0824",
                      outline: str = "#34265F") -> None:
        _round_rect(self.home, x1, y1, x2, y2, r, fill=fill, outline=outline, width=1)
        # 顶部一条极细高光，模拟玻璃边缘
        self.home.create_line(x1 + 18, y1 + 1, x2 - 18, y1 + 1,
                              fill="#5B4690", width=1)

    def _cosmic_chip(self, x: float, y: float, text: str, w: float = 62) -> None:
        _round_rect(self.home, x, y, x + w, y + 22, 11,
                    fill="#1B2338", outline="#2C3852", width=1)
        self.home.create_text(x + w / 2, y + 11, text=text, fill="#B9A6F5",
                              font=_font(7))

    def _draw_cosmic_sidebar(self, x: float, y: float, w: float, h: float,
                            fm_ok: bool) -> None:
        self._cosmic_panel(x, y, x + w, y + h, 24, "#0B0720", "#33255C")
        # logo
        _round_rect(self.home, x + 18, y + 16, x + 58, y + 56, 13,
                    fill=C["panel2"], outline=C["line"], width=1)
        self.home.create_text(x + 38, y + 36, text="莹", fill="#FFFFFF",
                              font=_font(16, "bold"))
        self._txt(x + 70, y + 30, "小莹", 14, "#F5F1FF", "bold")
        self._txt(x + 70, y + 48, "智能选品系统", 7, C["sub"], "bold")
        self.home.create_line(x + 18, y + 78, x + w - 18, y + 78,
                              fill="#2A1E4D")
        self._txt(x + 20, y + 98, "主菜单", 7, "#8F82BB", "bold")

        nav = (
            ("home", "工作台", self._noop),
            ("selection", "半自动选品", self.show_selection),
            ("products", "商品库", self.show_products),
            ("profit", "利润测算", self.show_profit),
        )
        item_y = y + 116
        for kind, label, cmd in nav:
            active = kind == "home"
            if active:
                _round_rect(self.home, x + 12, item_y, x + w - 12, item_y + 42, 12,
                            fill=C["panel2"], outline=C["line"], width=1)
            color = "#FFFFFF" if active else "#C7B9F2"
            self._nav_icon(x + 26, item_y + 12, kind, color)
            self.home.create_text(x + 50, item_y + 21, text=label, anchor="w",
                                  fill=color, font=_font(10, "bold" if active else "normal"))
            self._home_hits.append((x + 12, item_y, x + w - 12, item_y + 42, cmd))
            item_y += 46

        self._dot(x + 20, y + h - 112, 6, "#1F7A4C" if fm_ok else "#9A6414")
        self._txt(x + 34, y + h - 118,
                  "FastMoss · API" if fm_ok else "FastMoss · 网页",
                  8, "#B9A6F5", "bold")
        bw = w - 36
        self._pill(x + 18, y + h - 58, bw, 36, "打开浏览器   Ctrl+B",
                   C["panel2"], "#FFFFFF", key=self._open_browser, size=8)

    def _draw_cosmic_topbar(self, x: float, right: float, content_w: float,
                            date_text: str, fm_ok: bool) -> None:
        self._txt(x, 36, "XIAOYING AI  /  WORKSPACE", 7, C["sub"], "bold")
        self._txt(x, 62, "今天，先做最值钱的一步。", 15, "#F5F1FF", "bold")
        self._txt(right - 90, 36, date_text, 8, C["sub"], anchor="e")
        # 设置固定在右上角
        self._pill(right - 78, 14, 78, 28, "⚙ 设置", "#120D2B", "#C9BDF0",
                   "#2C3852", key=self._open_settings, size=8)

        browser_w = 154
        px = right - browser_w
        self._pill(px, 54, browser_w, 34, "浏览器   Ctrl+B",
                   C["panel2"], "#FFFFFF", key=self._open_browser, size=9)
        status_w = 136
        px -= status_w + 10
        _round_rect(self.home, px, 54, px + status_w, 88, 17,
                    fill="#120D2B", outline="#2C3852", width=1)
        self._dot(px + 14, 67, 6, "#1F7A4C" if fm_ok else "#9A6414")
        self.home.create_text(px + 26, 71, anchor="w",
                              text="FastMoss · API" if fm_ok else "FastMoss · 网页",
                              fill="#B9A6F5", font=_font(8, "bold"))

    def _draw_cosmic_hero(self, x: float, y: float, w: float, h: float) -> None:
        cx = x + w / 2
        cy = y + h * 0.46
        # 很淡的轨道/光晕，主要让品牌字从背景里浮起来
        for rr, col in ((int(h * 0.48), "#1B0E3C"), (int(h * 0.35), "#2A155D")):
            self.home.create_oval(cx - rr, cy - rr * 0.72, cx + rr, cy + rr * 0.72,
                                  outline=col, width=1)
        self.home.create_line(cx, y + 8, cx, y + 22, fill=C["line"], width=2)
        self._txt(cx, y + 28, "✦  精准 · 速度 · 智能", 8, "#C4B5FD",
                  "bold", anchor="center")

        brand_size = max(38, min(58, int(h * 0.22)))
        brand_y = y + int(h * 0.37)
        self.home.create_text(cx + 2, brand_y + 2, text="小莹", fill="#3B1D78",
                              font=_font(brand_size, "bold"))
        self.home.create_text(cx, brand_y, text="小莹", fill="#FFFFFF",
                              font=_font(brand_size, "bold"))
        self._txt(cx, brand_y + int(brand_size * 0.62), "X I A O Y I N G   A I",
                  8, C["line"], "bold", anchor="center")

        tag_y = y + int(h * 0.62)
        self._txt(cx, tag_y, "不再猜，开始选。", max(13, min(18, int(h * 0.065))),
                  "#F5F1FF", "bold", anchor="center")
        self._txt(cx, tag_y + 20, "选品、利润测算，一个工作台跑完。",
                  9, "#C4B5FD", anchor="center")

        cta_y = y + h - 42
        bw = 174
        bx = cx - bw / 2
        self._pill(bx, cta_y, bw, 34, "进入半自动选品  →",
                   C["panel2"], "#FFFFFF", outline=C["line"],
                   key=self.show_selection, size=9)

    def _draw_cosmic_total(self, x: float, y: float, w: float, h: float,
                           m: Dict[str, int]) -> None:
        self._cosmic_panel(x, y, x + w, y + h, 20, "#1A0D3D", "#51308C")
        cx, cy = x + w - 46, y + h * 0.47
        for rr, col in ((int(h * 0.43), "#3A1D70"), (int(h * 0.30), "#5B2E9B")):
            self.home.create_oval(cx - rr, cy - rr, cx + rr, cy + rr,
                                  outline=col, width=1)
        self._dot(cx - 5, cy - 5, 10, "#C4B5FD")
        self._txt(x + 20, y + 18, "商品库总量", 8, "#C3D0E6", "bold")
        self.home.create_text(x + 20, y + 40, anchor="nw", text=f"{int(m['total']):,}",
                              fill="#FFFFFF", font=_font(max(26, min(34, int(h * 0.27))), "bold"))
        self._txt(x + 20, y + h - 22,
                  "还没有数据，先跑一轮" if not m["total"] else "FastMoss / 郑和 / 飞瓜 · 持续更新",
                  7, "#B9A6F5")
        self._home_hits.append((x, y, x + w, y + h, self.show_selection))

    def _draw_cosmic_metric(self, x: float, y: float, w: float, h: float,
                            label: str, value: int, foot: str, color: str) -> None:
        self._cosmic_panel(x, y, x + w, y + h, 20)
        self._dot(x + 18, y + 20, 7, color if value else "#4B3C78")
        self._txt(x + 32, y + 16, label, 8, "#B9A6F5", "bold")
        self.home.create_text(x + 18, y + 40, anchor="nw", text=f"{int(value):,}",
                              fill=color if value else "#8F82BB",
                              font=_font(max(22, min(28, int(h * 0.23))), "bold"))
        self._txt(x + 18, y + h - 20, foot, 7, "#8F82BB")

    def _draw_cosmic_selection_card(self, x: float, y: float, w: float, h: float) -> None:
        self._cosmic_panel(x, y, x + w, y + h, 20, "#23124E", "#56349A")
        _round_rect(self.home, x + 18, y + 16, x + 56, y + 54, 12,
                    fill=C["panel2"], outline=C["line"], width=1)
        self.home.create_text(x + 37, y + 35, text="选", fill="#FFFFFF",
                              font=_font(14, "bold"))
        self._txt(x + 68, y + 26, "半自动选品", 16, "#FFFFFF", "bold")
        if h >= 150:
            self._cosmic_chip(x + 18, y + 88, "FastMoss", 70)
            self._cosmic_chip(x + 94, y + 88, "郑和", 50)
            self._cosmic_chip(x + 150, y + 88, "飞瓜", 56)
            self._cosmic_chip(x + 212, y + 88, "智能评分", 68)
        self._pill(x + 18, y + h - 40, 130, 32, "TikTok选品  →",
                   C["panel2"], "#FFFFFF", outline=C["line"],
                   key=lambda: self.show_selection("fastmoss"), size=8)
        self._pill(x + 156, y + h - 40, 130, 32, "抖音选品  →",
                   C["metal"], "#FFFFFF", outline=C["line"],
                   key=lambda: self.show_selection("feigua"), size=8)

    def _draw_cosmic_rules(self, x: float, y: float, w: float, h: float) -> None:
        self._cosmic_panel(x, y, x + w, y + h, 20)
        self._txt(x + 20, y + 18, "流水线规则", 10, "#F5F1FF", "bold")
        self._txt(x + 112, y + 19, "自动执行 · 只读", 7, "#8F82BB")
        self._txt(x + w - 20, y + 18, "风控优先", 7, "#8F82BB", anchor="e")
        self.home.create_line(x + 20, y + 38, x + w - 20, y + 38,
                              fill="#2A1E4D")
        rules = (
            "按榜单名次 1 → N 逐条进详情，不并发、不跳过。",
            "同一商品持续更新销量、排名与 7 天数据，每次另存历史。",
            "郑和与 FastMoss 的国家、一级类目完全分开。",
            "没抓到的数字留空，不写 0；7 天数据缺失不估算。",
        )
        cols = 2 if w >= 430 else 1
        rows = (len(rules) + cols - 1) // cols
        col_w = (w - 52 - (cols - 1) * 10) / cols
        row_h = max(16, min(34, (h - 54) / max(1, rows)))
        for i, text in enumerate(rules):
            col = i % cols
            row = i // cols
            ix = x + 20 + col * (col_w + 10)
            iy = y + 46 + row * row_h
            self._txt(ix, iy, f"0{i + 1}", 7, "#6D5C9E", "bold", anchor="nw")
            self._txt(ix + 20, iy, text, 7, "#B9A6F5",
                      width=int(col_w - 22), anchor="nw")
        if h >= 190:
            self.home.create_line(x + 20, y + h - 70, x + w - 20, y + h - 70,
                                  fill="#2A1E4D")
            self._txt(x + 20, y + h - 52, "缺失字段", 7, "#8F82BB", "bold")
            self._txt(x + 20, y + h - 36, "留空不补 0", 7, "#C3D0E6")
            self._txt(x + 20 + (w - 40) / 2, y + h - 52, "异常数字", 7, "#8F82BB", "bold")
            self._txt(x + 20 + (w - 40) / 2, y + h - 36, "单独标待核", 7, "#C3D0E6")

    def _draw_cosmic_status(self, x: float, y: float, w: float, h: float,
                            m: Dict[str, int], fm_ok: bool) -> None:
        self._cosmic_panel(x, y, x + w, y + h, 20)
        self._txt(x + 20, y + 18, "运行状态", 10, "#F5F1FF", "bold")
        self._dot(x + w - 44, y + 21, 5, "#1F7A4C")
        self._txt(x + w - 20, y + 18, "实时", 7, "#8F82BB", anchor="e")
        self.home.create_line(x + 20, y + 38, x + w - 20, y + 38,
                              fill="#2A1E4D")
        rows = (
            ("商品库", f"{int(m['total']):,} 条" if m["total"] else "暂无数据",
             "#1F7A4C" if m["total"] else "#4B3C78"),
            ("FastMoss", "API 已配置" if fm_ok else "网页模式",
             "#1F7A4C" if fm_ok else "#9A6414"),
            ("榜单平台", "FastMoss / 郑和 / 飞瓜", C["line"]),
        )
        row_h = max(22.0, (h - 58 - (54 if h >= 190 else 0)) / max(1, len(rows)))
        for i, (label, value, color) in enumerate(rows):
            iy = y + 46 + i * row_h
            self._dot(x + 22, iy + 4, 6, color)
            self._txt(x + 36, iy, label, 7, "#8F82BB")
            self._txt(x + w - 20, iy, value, 8, "#F5F1FF", "bold", anchor="e")
            if i < len(rows) - 1:
                self.home.create_line(x + 20, iy + row_h - 7, x + w - 20,
                                      iy + row_h - 7, fill="#2A1E4D")
        if h >= 190:
            self._pill(x + 20, y + h - 48, w - 40, 30, "打开选品页  →",
                       "#140D2F", "#C3D0E6", outline="#46337A",
                       key=self.show_selection, size=8)

    def _metrics(self) -> Dict[str, int]:
        """首页 KPI 30 秒内复用，避免每次拖动/重画都重新读库。"""
        if self._metrics_cache is not None and time.monotonic() - self._metrics_ts < 30:
            return self._metrics_cache
        self._metrics_cache = _library_metrics()
        self._metrics_ts = time.monotonic()
        return self._metrics_cache

    def _fastmoss_ok(self) -> bool:
        if self._fm_cache is not None and time.monotonic() - self._fm_ts < 15:
            return self._fm_cache
        try:
            self._fm_cache = bool(fastmoss_api.status().get("configured"))
        except Exception:
            self._fm_cache = False
        self._fm_ts = time.monotonic()
        return self._fm_cache

    def _mark_home_dirty(self) -> None:
        self._home_dirty = True
        self._metrics_cache = None
        self._metrics_ts = 0.0

    def _vgrad(self, x1: int, y1: int, x2: int, y2: int, c1: str, c2: str,
               tags: str = "") -> None:
        """竖向渐变：烘一张 1px 宽的渐变再拉伸，整块色只占 1 个 Canvas 图元。

        以前是每 4px 画一条线（1440 高就是 360 个图元），拖动窗口时全量重画很卡；
        现在按尺寸缓存成 PhotoImage，同尺寸复用，重画只贴一张图。
        """
        w, h = int(x2 - x1), int(y2 - y1)
        if w < 2 or h < 2:
            return
        cache = getattr(self, "_vgrad_cache", None)
        if cache is None:
            cache = self._vgrad_cache = {}
        key = (w, h, c1, c2)
        photo = cache.get(key)
        if photo is None:
            try:
                from PIL import Image, ImageTk
                t = tuple(int(c1.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
                b = tuple(int(c2.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
                col = Image.new("RGB", (1, h))
                px = col.load()
                for y in range(h):
                    k = y / max(1, h - 1)
                    px[0, y] = (int(t[0] + (b[0] - t[0]) * k),
                                int(t[1] + (b[1] - t[1]) * k),
                                int(t[2] + (b[2] - t[2]) * k))
                im = col.resize((w, h), Image.BILINEAR)
                photo = ImageTk.PhotoImage(im, master=self.home)
                if len(cache) > 16:
                    cache.clear()
                cache[key] = photo
            except Exception:
                photo = None
        if photo is not None:
            self.home.create_image(x1, y1, anchor="nw", image=photo, tags=tags)
            return
        span = max(1, h)
        for y in range(y1, y2, 4):
            self.home.create_line(x1, y, x2, y, width=min(4, y2 - y),
                                  fill=_mix_hex(c1, c2, (y - y1) / span), tags=tags)

    def _panel(self, x1: float, y1: float, x2: float, y2: float, r: int,
               fill: str, outline: str = "", shadow: bool = True, tags: str = "") -> None:
        """玻璃卡：一张烘好的材质图，带亮边、暗底、外投影（见 glass.py）。"""
        w, h = int(x2 - x1), int(y2 - y1)
        if w < 4 or h < 4:
            return
        if getattr(self, "_glass_cheap", False):
            # 拖动中的过渡帧：不烘玻璃，直接纯色圆角，几十毫秒就能出整页
            _round_rect(self.home, x1, y1, x2, y2, r, fill=fill,
                        outline=outline or C["line"], width=1, tags=tags or "glass")
            return
        try:
            img, pad = glass.panel(w, h, int(r), fill if fill and fill.startswith("#") else C["panel"],
                                   gloss=0.36, shadow=10 if shadow else 5)
            if img is not None:
                self._gl_keep = getattr(self, "_gl_keep", [])
                self._gl_keep.append(glass.photo(img))
                self.home.create_image(x1 - pad, y1 - pad, anchor="nw",
                                       image=self._gl_keep[-1], tags=tags or "glass")
                return
        except Exception:
            pass
        _round_rect(self.home, x1, y1, x2, y2, r, fill=fill,
                    outline=outline or C["line"], width=1, tags=tags)

    def _gradient_card(self, x1: float, y1: float, x2: float, y2: float, r: int,
                       c1: str, c2: str, border: str = "#D8E2F0") -> None:
        """原来靠 4 像素色带堆的渐变卡，现在统一用带厚度玻璃，省 Canvas 调用。"""
        self._panel(x1, y1, x2, y2, r, c1, border)

    def _txt(self, x: float, y: float, text: str, size: int = 10,
             color: str = C["text"], weight: str = "normal", anchor: str = "w",
             width: int = 0, tags: str = "") -> int:
        kwargs: Dict[str, Any] = {}
        if width:
            kwargs["width"] = width
        if tags:
            kwargs["tags"] = tags
        return self.home.create_text(x, y, text=text, anchor=anchor, fill=color,
                                     font=_font(size, weight), justify="left",
                                     **kwargs)

    def _dot(self, x: float, y: float, r: int, color: str) -> None:
        self.home.create_oval(x, y, x + r, y + r, fill=color, outline="")

    def _pill(self, x: float, y: float, pw: float, ph: float, text: str,
              fill: str, fg: str, outline: str = "", key=None,
              size: int = 9) -> None:
        """玻璃胶囊：深色按钮=有色玻璃，浅色=透明玻璃，都有上亮边和下暗边。"""
        base = fill if fill and fill.startswith("#") else C["accent"]
        cheap = getattr(self, "_glass_cheap", False)
        try:
            if cheap:
                raise RuntimeError("cheap-preview")
            img, pad = glass.pill(int(pw), int(ph), base, alpha=0.94)
            if img is not None:
                self._gl_keep = getattr(self, "_gl_keep", [])
                self._gl_keep.append(glass.photo(img))
                self.home.create_image(x - pad, y - pad, anchor="nw",
                                       image=self._gl_keep[-1], tags="glass")
            else:
                raise RuntimeError("no pil")
        except Exception:
            _round_rect(self.home, x, y, x + pw, y + ph, ph / 2,
                        fill=fill, outline=outline or fill, width=1)
        self.home.create_text(x + pw / 2, y + ph / 2, text=text, fill=fg,
                              font=_font(size, "bold"))
        if key is not None:
            self._home_hits.append((x, y, x + pw, y + ph, key))

    def _chip(self, x: float, y: float, text: str, w: float = 62,
              fill: str = "#FFFFFF", outline: str = C["line"]) -> None:
        try:
            if getattr(self, "_glass_cheap", False):
                raise RuntimeError("cheap-preview")
            img, pad = glass.pill(int(w), 24, C["panel"], alpha=0.96)
            if img is not None:
                self._gl_keep = getattr(self, "_gl_keep", [])
                self._gl_keep.append(glass.photo(img))
                self.home.create_image(x - pad, y - pad, anchor="nw",
                                       image=self._gl_keep[-1], tags="glass")
            else:
                raise RuntimeError("no pil")
        except Exception:
            _round_rect(self.home, x, y, x + w, y + 24, 12,
                        fill=fill, outline=outline, width=1)
        self.home.create_text(x + w / 2, y + 12, text=text, fill=C["sub"],
                              font=_font(8))

    def _draw_sidebar(self, x: float, y: float, w: float, h: float, fm_ok: bool) -> None:
        self._panel(x, y, x + w, y + h, 24, "#F6F7F9", C["line"])
        # 黑色圆角 logo，和参考图的深色主按钮呼应
        _round_rect(self.home, x + 18, y + 16, x + 58, y + 56, 12,
                    fill=C["panel2"], outline="")
        self.home.create_text(x + 38, y + 36, text="莹", fill="#FFFFFF",
                              font=_font(16, "bold"))
        self._txt(x + 70, y + 30, "小莹", 14, C["text"], "bold")
        self._txt(x + 70, y + 48, "智能选品系统", 7, "#6B7783", "bold")
        self.home.create_line(x + 18, y + 78, x + w - 18, y + 78, fill=C["line"])
        self._txt(x + 20, y + 98, "主菜单", 7, "#6B7783", "bold")

        nav = (
            ("home", "工作台", self._noop),
            ("selection", "半自动选品", self.show_selection),
            ("products", "商品库", self.show_products),
            ("profit", "利润测算", self.show_profit),
        )
        item_y = y + 116
        for kind, label, cmd in nav:
            active = kind == "home"
            if active:
                _round_rect(self.home, x + 12, item_y, x + w - 12, item_y + 42, 12,
                            fill=C["panel2"], outline="")
            color = "#FFFFFF" if active else C["sub"]
            self._nav_icon(x + 26, item_y + 12, kind, color)
            self.home.create_text(x + 50, item_y + 21, text=label, anchor="w",
                                  fill=color, font=_font(10, "bold" if active else "normal"))
            self._home_hits.append((x + 12, item_y, x + w - 12, item_y + 42, cmd))
            item_y += 46

        # FastMoss 状态
        self._dot(x + 20, y + h - 112, 6, C["ok"] if fm_ok else C["accent"])
        self._txt(x + 34, y + h - 118,
                  "FastMoss · API" if fm_ok else "FastMoss · 网页",
                  8, C["sub"], "bold")

        bw = w - 36
        self._pill(x + 18, y + h - 58, bw, 36, "打开浏览器   Ctrl+B",
                   C["panel2"], "#FFFFFF", key=self._open_browser, size=8)

    def _draw_topbar(self, x: float, right: float, content_w: float,
                     greeting: str, date_text: str, fm_ok: bool) -> None:
        self._txt(x, 38, "工作台", 7, "#6B7783", "bold")
        self._txt(x, 68, f"{greeting}，欢迎回来", 26, C["text"], "bold")
        self._txt(x, 100, "选品和浏览器都在一个窗口里。今天从哪一步开始？",
                  9, C["sub"])
        self._txt(right, 112, "Tab 选择 · Enter 打开", 7, "#6B7783", anchor="e")
        self._txt(right, 38, date_text, 8, "#6B7783", anchor="e")
        # 设置固定在主页右上角，不再藏进流程自动化页
        self._pill(right - 74, 16, 74, 28, "⚙ 设置", "#F6F7F9", C["sub"],
                   C["line"], key=self._open_settings, size=8)

        browser_w = 154
        status_w = 138
        px = right - browser_w
        self._pill(px, 54, browser_w, 34, "浏览器   Ctrl+B",
                   C["panel2"], "#FFFFFF", key=self._open_browser, size=9)
        px -= status_w + 10
        _round_rect(self.home, px, 54, px + status_w, 54 + 34, 17,
                    fill="#F6F7F9", outline=C["line"], width=1)
        self._dot(px + 14, 66, 6, C["ok"] if fm_ok else C["accent"])
        self.home.create_text(px + 26, 71, anchor="w",
                              text="FastMoss · API" if fm_ok else "FastMoss · 网页",
                              fill=C["sub"], font=_font(8, "bold"))

    def _draw_kpi_hero(self, x: float, y: float, w: float, h: float, m: Dict[str, int]) -> None:
        self._gradient_card(x, y, x + w, y + h, 22, "#EDF4FF", "#F9FBFF",
                            border=C["line"])
        # 装饰圆环，不承载任何虚构数据
        cx, cy = x + w - 44, y + h * 0.56
        for rr, col in ((74, "#C9D0D8"), (54, C["line"]), (34, "#EDF0F4")):
            self.home.create_oval(cx - rr, cy - rr, cx + rr, cy + rr,
                                  outline=col, width=1)
        self._dot(cx - 6, cy - 6, 12, C["accent"])
        self._txt(x + 22, y + 24, "商品库总量", 9, C["sub"], "bold")
        self.home.create_text(x + 22, y + 54, anchor="nw",
                              text=f"{int(m['total']):,}", fill=C["text"],
                              font=_font(40, "bold"))
        self._txt(x + 22, y + h - 54,
                  "还没有数据，先跑一轮" if not m["total"] else "FastMoss / 郑和 / 飞瓜 · 持续更新",
                  8, C["sub"])
        self._pill(x + 22, y + h - 43, 118, 30,
                   "跑第一轮  →" if not m["total"] else "去选品  →",
                   C["accent"], "#FFFFFF", key=self.show_selection, size=8)

    def _draw_metric_card(self, x: float, y: float, w: float, h: float,
                          label: str, value: int, foot: str, color: str) -> None:
        self._panel(x, y, x + w, y + h, 20, "#F6F7F9", C["line"])
        self._dot(x + 18, y + 20, 7, color if value else C["line"])
        self._txt(x + 32, y + 16, label, 9, C["sub"], "bold")
        self.home.create_text(x + 18, y + 46, anchor="nw", text=f"{int(value):,}",
                              fill=color if value else "#6B7783",
                              font=_font(27, "bold"))
        self._txt(x + 18, y + h - 26, foot, 8, "#6B7783")

    def _draw_selection_card(self, x: float, y: float, w: float, h: float) -> None:
        self._gradient_card(x, y, x + w, y + h, 20, "#EDF4FF", "#F9FBFF",
                            border=C["line"])
        _round_rect(self.home, x + 20, y + 18, x + 62, y + 60, 12,
                    fill=C["metal"], outline="")
        self.home.create_text(x + 41, y + 39, text="选", fill="#FFFFFF",
                              font=_font(15, "bold"))
        self._txt(x + 76, y + 31, "半自动选品", 18, C["text"], "bold")
        if h >= 180:
            self._chip(x + 20, y + 108, "FastMoss", 68, "#F6F7F9", C["line"])
            self._chip(x + 96, y + 108, "郑和", 58, "#F6F7F9", C["line"])
            self._chip(x + 162, y + 108, "飞瓜", 58, "#F6F7F9", C["line"])
            self._chip(x + 228, y + 108, "智能评分", 66, "#F6F7F9", C["line"])
        self._pill(x + 20, y + h - 44, 132, 34, "TikTok选品  →",
                   C["panel2"], "#FFFFFF", key=lambda: self.show_selection("fastmoss"), size=9)
        self._pill(x + 162, y + h - 44, 132, 34, "抖音选品  →",
                   C["metal"], "#FFFFFF", outline=C["line"],
                   key=lambda: self.show_selection("feigua"), size=9)

    def _draw_rules(self, x: float, y: float, w: float, h: float) -> None:
        self._panel(x, y, x + w, y + h, 20, "#F6F7F9", C["line"])
        self._txt(x + 22, y + 18, "流水线规则", 11, C["text"], "bold")
        self._txt(x + 112, y + 19, "自动执行 · 只读", 8, "#6B7783")
        self._txt(x + w - 22, y + 18, "风控优先", 8, "#6B7783", anchor="e")
        self.home.create_line(x + 22, y + 38, x + w - 22, y + 38, fill=C["line"])

        rules = (
            "按榜单名次 1 → N 逐条进详情，不并发、不跳过。",
            "同一商品持续更新销量、排名与 7 天数据，每次另存历史。",
            "郑和与 FastMoss 的国家、一级类目完全分开。",
            "没抓到的数字留空，不写 0；7 天数据缺失不估算。",
        )
        cols = 2 if w >= 560 else 1
        rows = (len(rules) + cols - 1) // cols
        col_w = (w - 56 - (cols - 1) * 12) / cols
        row_h = max(22, min(44, (h - 70) / rows))
        for i, text in enumerate(rules):
            col = i % cols
            row = i // cols
            ix = x + 22 + col * (col_w + 12)
            iy = y + 50 + row * row_h
            self._txt(ix, iy - 1, f"0{i + 1}", 8, "#C9D0D8", "bold", anchor="nw")
            self._txt(ix + 24, iy - 2, text, 8, C["sub"], width=int(col_w - 28),
                      anchor="nw")
        if h >= 260:
            self.home.create_line(x + 22, y + h - 94, x + w - 22, y + h - 94,
                                  fill=C["line"])
            foot = (
                ("缺失字段", "留空不补 0"),
                ("异常数字", "单独标待核"),
            )
            fw = (w - 44) / 2
            for i, (label, value) in enumerate(foot):
                fx = x + 22 + i * fw
                self._txt(fx, y + h - 76, label, 7, "#6B7783", "bold")
                self._txt(fx, y + h - 59, value, 8, C["sub"])
        if h >= 220:
            self._txt(x + 22, y + h - 20, "数据缺失留空，不估算；异常字段单独标出。",
                      7, "#C9D0D8")

    def _draw_status_panel(self, x: float, y: float, w: float, h: float,
                           m: Dict[str, int], fm_ok: bool) -> None:
        self._panel(x, y, x + w, y + h, 20, "#F6F7F9", C["line"])
        self._txt(x + 20, y + 18, "运行状态", 11, C["text"], "bold")
        self._txt(x + w - 20, y + 19, "实时", 8, "#6B7783", anchor="e")
        self.home.create_line(x + 20, y + 38, x + w - 20, y + 38, fill=C["line"])
        rows = (
            ("商品库", f"{int(m['total']):,} 条" if m["total"] else "暂无数据",
             C["accent"] if m["total"] else C["line"]),
            ("FastMoss", "API 已配置" if fm_ok else "网页模式",
             C["ok"] if fm_ok else C["accent"]),
            ("榜单平台", "FastMoss / 郑和 / 飞瓜", C["accent"]),
        )
        row_h = max(24.0, (h - 58 - (60 if h >= 230 else 0)) / max(1, len(rows)))
        for i, (label, value, color) in enumerate(rows):
            iy = y + 48 + i * row_h
            self._dot(x + 22, iy + 4, 6, color)
            self._txt(x + 36, iy, label, 8, "#6B7783")
            self._txt(x + w - 20, iy, value, 9, C["text"], "bold", anchor="e")
            if i < len(rows) - 1:
                self.home.create_line(x + 20, iy + row_h - 8, x + w - 20,
                                      iy + row_h - 8, fill=C["line"])
        if h >= 230:
            self._pill(x + 20, y + h - 52, w - 40, 32, "打开选品页  →",
                       "#F8FAFC", C["panel2"], outline=C["line"],
                       key=self.show_selection, size=8)

    def _nav_icon(self, x: float, y: float, kind: str, color: str,
                  canvas: tk.Canvas | None = None) -> None:
        c = canvas or self.home
        if kind == "home":
            c.create_line(x + 2, y + 9, x + 9, y + 3, x + 16, y + 9, fill=color, width=1)
            c.create_line(x + 4, y + 8, x + 4, y + 17, x + 14, y + 17,
                          x + 14, y + 8, fill=color, width=1)
            c.create_line(x + 7, y + 17, x + 7, y + 12, x + 11, y + 12,
                          x + 11, y + 17, fill=color, width=1)
        elif kind == "rpa":
            c.create_oval(x + 1, y + 12, x + 6, y + 17, outline=color, width=1)
            c.create_oval(x + 6, y + 1, x + 11, y + 6, outline=color, width=1)
            c.create_oval(x + 11, y + 12, x + 16, y + 17, outline=color, width=1)
            c.create_line(x + 5, y + 12, x + 8, y + 7, fill=color, width=1)
            c.create_line(x + 10, y + 7, x + 13, y + 12, fill=color, width=1)
        elif kind == "selection":
            c.create_line(x + 3, y + 17, x + 3, y + 11, fill=color, width=2)
            c.create_line(x + 8, y + 17, x + 8, y + 6, fill=color, width=2)
            c.create_line(x + 13, y + 17, x + 13, y + 2, fill=color, width=2)
        elif kind == "products":
            c.create_rectangle(x + 2, y + 3, x + 16, y + 17, outline=color, width=1)
            c.create_line(x + 2, y + 8, x + 16, y + 8, fill=color, width=1)
            c.create_oval(x + 5, y + 11, x + 8, y + 14, outline=color, width=1)
            c.create_oval(x + 10, y + 11, x + 13, y + 14, outline=color, width=1)
        elif kind == "profit":
            c.create_rectangle(x + 2, y + 1, x + 16, y + 18, outline=color, width=1)
            c.create_line(x + 5, y + 7, x + 13, y + 7, fill=color, width=1)
            for dx, dy in ((5, 11), (9, 11), (13, 11), (5, 15), (9, 15), (13, 15)):
                c.create_oval(x + dx - 1, y + dy - 1, x + dx + 1, y + dy + 1,
                              outline=color, width=1)
        elif kind in ("direct", "chat"):
            c.create_oval(x + 2, y + 2, x + 16, y + 14, outline=color, width=1)
            c.create_line(x + 6, y + 14, x + 4, y + 18, x + 10, y + 14,
                          fill=color, width=1)
            c.create_oval(x + 6, y + 7, x + 8, y + 9, outline=color, width=1)
            c.create_oval(x + 10, y + 7, x + 12, y + 9, outline=color, width=1)
        else:
            c.create_oval(x + 2, y + 3, x + 16, y + 15, outline=color, width=1)
            c.create_line(x + 2, y + 9, x + 16, y + 9, fill=color, width=1)

    def _noop(self) -> None:
        return

    def _home_hit(self, x: float, y: float):
        for x1, y1, x2, y2, cmd in reversed(self._home_hits):
            if x1 <= x <= x2 and y1 <= y <= y2:
                return cmd
        return None

    def _home_motion(self, event) -> None:
        cursor = "hand2" if self._home_hit(event.x, event.y) else ""
        if cursor != getattr(self, "_home_cursor", None):
            self._home_cursor = cursor
            self.home.configure(cursor=cursor)

    def _draw_kb_focus(self) -> None:
        """键盘 Tab 焦点环，让 Canvas 卡片也能不用鼠标操作。"""
        try:
            self.home.delete("kbfocus")
            if self._kb_index < 0 or self._kb_index >= len(self._home_hits):
                return
            x1, y1, x2, y2, _cmd = self._home_hits[self._kb_index]
            self.home.create_rectangle(x1 - 3, y1 - 3, x2 + 3, y2 + 3,
                                       outline=C["line"], width=2, tags="kbfocus")
        except Exception:
            pass

    def _kb_next(self, _event=None):
        if not self._home_hits:
            return "break"
        self.home.focus_set()
        self._kb_index = (self._kb_index + 1) % len(self._home_hits)
        self._draw_kb_focus()
        return "break"

    def _kb_prev(self, _event=None):
        if not self._home_hits:
            return "break"
        self.home.focus_set()
        self._kb_index = (self._kb_index - 1) % len(self._home_hits)
        self._draw_kb_focus()
        return "break"

    def _kb_activate(self, _event=None):
        if self._kb_index < 0 or self._kb_index >= len(self._home_hits):
            self._kb_next()
        if 0 <= self._kb_index < len(self._home_hits):
            cmd = self._home_hits[self._kb_index][4]
            try:
                cmd()
            except Exception as exc:
                messagebox.showerror("工作台", f"操作失败：{exc}", parent=self)
        return "break"

    def _on_escape(self, _event=None):
        sel = getattr(self, "selection", None)
        if _alive(sel):
            self._back_home()
        return "break"

    def _focus_search(self, _event=None):
        sel = getattr(self, "selection", None)
        if _alive(sel) and getattr(self, "search_entry", None):
            self.search_entry.focus_set()
            self.search_entry.selection_range(0, "end")
        return "break"

    def _selection_visible(self) -> bool:
        return _alive(getattr(self, "selection", None))

    def _shortcut_start(self, _event=None):
        if self._selection_visible():
            self._start_pipeline()
        return "break"

    def _shortcut_pause(self, _event=None):
        if self._selection_visible():
            self._toggle_pause()
        return "break"

    def _shortcut_stop(self, _event=None):
        if self._selection_visible():
            self._stop_pipeline()
        return "break"

    def _home_click(self, event) -> None:
        self.home.focus_set()
        self._kb_index = -1
        self._draw_kb_focus()
        hit = self._home_hit(event.x, event.y)


        # 大屏下拉摊开着：点到行=选项，点到别处=收起
        if getattr(self, "_dash_menu_open", False):
            self._dash_menu_open = False
            if hit is None:
                self._home_dirty = True
                try:
                    self._draw_home_now()
                except Exception:
                    pass
                return
        cmd = hit
        if cmd:
            try:
                cmd()
            except Exception as exc:
                messagebox.showerror("工作台", f"操作失败：{exc}", parent=self)

    def _browser_pill(self, master: tk.Misc) -> tk.Button:
        return tk.Button(
            master, text="◉  浏览器  Ctrl+B", command=self._open_browser,
            bd=0, relief="flat", bg=C["accent2"], fg="#ffffff",
            activebackground=C["accent"], activeforeground="#ffffff",
            font=_font(10, "bold"), padx=14, pady=7, cursor="hand2",
        )

    # ------------------------------------------------------------ 选品页
    def _build_veil(self) -> None:
        """黑色底幕：网页层永远盖在它上面，原生页一张都不露脸。

        万一下面的网页宿主没起来（崩溃 / 被系统杀掉），用户看到的是这块
        干净的黑和一句说明 + 刷新按钮，而不是从前的深蓝旧界面。
        """
        try:
            f = tk.Frame(self, bg="#000000")
            f.place(x=0, y=0, relwidth=1, relheight=1)
            f.lift()
        except Exception:
            return
        self._veil = f
        tk.Label(f, text="小莹 AI", bg="#000000", fg="#f5f5f7",
                 font=_font(20, "bold")).place(relx=.5, rely=.45, anchor="center")
        self._veil_hint = tk.Label(f, text="页面加载中…", bg="#000000", fg="#86868b",
                                   font=_font(11))
        self._veil_hint.place(relx=.5, rely=.45, y=40, anchor="center")
        self._veil_btn = tk.Button(
            f, text="刷新页面", command=self._veil_refresh, bd=0, relief="flat",
            bg="#1d1d1f", fg="#f5f5f7", activebackground="#2c2c2e",
            activeforeground="#ffffff", font=_font(11), padx=20, pady=8, cursor="hand2")

    def _veil_watch(self) -> None:
        """每秒看一眼网页渲染进程：崩了就把它藏起来、黑幕接管，绝不会露出旧界面。"""
        try:
            from . import web_shell
            n, at = web_shell.crash_info(self)
            if n and (time.time() - at) < 30 and not getattr(self, "_veil_crashed", False):
                self._veil_crashed = True
                try:
                    web_shell.set_visible(self, False)
                except Exception:
                    pass
                try:
                    self._veil.lift()
                    self._veil_hint.configure(
                        text="页面渲染进程崩了（第 %d 次），点下面重启就好" % n
                        if n < 3 else "页面连续异常，建议重启小莹", fg="#ff9f0a")
                    self._veil_btn.configure(text="重启小莹", command=self._veil_restart)
                    self._veil_btn.place(relx=.5, rely=.45, y=84, anchor="center")
                except Exception:
                    pass
        except Exception:
            pass
        try:
            self.after(1000, self._veil_watch)
        except Exception:
            pass

    def _veil_restart(self) -> None:
        """原地重启：先放掉单实例锁，再拉一个新进程，最后把自己关掉。"""
        try:
            self._veil_btn.configure(state="disabled", text="正在重启…")
        except Exception:
            pass
        # 先释放互斥量，否则新进程启动时会以为"已有一个在跑"直接退出
        try:
            lock = getattr(self.app, "_instance_lock", None)
            if lock is not None:
                lock.release()
        except Exception:
            pass
        try:
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            pyw = os.path.join(root, "py", "pythonw.exe")
            exe = pyw if os.path.exists(pyw) else sys.executable
            subprocess.Popen([exe, "run.py"], cwd=root, close_fds=True)
        except Exception as exc:
            try:
                messagebox.showerror("重启失败", "请手动关闭后重新打开小莹：\n%s" % exc)
            except Exception:
                pass
            return
        try:
            self.app.destroy()
        except Exception:
            pass
        os._exit(0)

    def _veil_refresh(self) -> None:
        """底幕上的刷新：把 shell 文档重新导航一次，等价于点浏览器的刷新。"""
        try:
            self._veil_btn.place_forget()
        except Exception:
            pass
        try:
            from . import web_shell
            web_shell.reload(self)
        except Exception:
            pass

    def _busy_show(self, text: str = "正在准备工作台…") -> None:
        """首次构建工作台要花几秒（四个页面一起搭好），这段时间盖一块提示板，
        而不是让用户看旧页面发呆、也不是露出窗口底色。"""
        self._busy_destroy()
        try:
            w = self.winfo_width()
            h = self.winfo_height()
            if w < 200 or h < 200:
                w, h = 1250, 730
            # 用 Canvas 写字：文字进的是画布显示列表，后面再怎么重绘都不会丢，
            # 比 Frame+Label 稳（Frame 的布局要等事件循环，构建期间会被刷掉）。
            self._busy = tk.Canvas(self, bg=C["bg"], highlightthickness=0, bd=0)
            self._busy.grid(row=0, column=0, sticky="nsew")
            self._busy.create_text(w // 2, h // 2 - 16, text=text, fill="#F4F9FA",
                                   font=_font(13, "bold"))
            self._busy.create_text(
                w // 2, h // 2 + 14,
                text="第一次打开要把四个页面一起搭好，需要几秒；之后切页都是瞬间。",
                fill="#C9D8DC", font=_font(9))
            self._busy.tkraise()
            self.update_idletasks()
        except Exception:
            self._busy = None

    def _busy_destroy(self) -> None:
        busy = getattr(self, "_busy", None)
        if busy is not None:
            try:
                busy.destroy()
            except Exception:
                pass
            self._busy = None

    def _first_build(self, platform: str = "") -> None:
        """首次构建放到下一个事件循环里做：先把提示板画上屏，再开始那几秒的重活。"""
        # 空值一律用「当前选中的数据源」：以前默认 fastmoss，会把网页上刚选的
        # 郑和/飞瓜冲掉，于是点开始后后台跑去开 FastMoss 榜单。
        platform = platform or getattr(self, "current_platform", "fastmoss")
        try:
            self._build_selection()
            self._selection_built = True
            self._switch_platform(platform)
            self._switch_selection_tab(getattr(self, "_pending_kind", "selection") or "selection")
        except Exception:
            pass
        finally:
            self._busy_destroy()
            self._building_workbench = False
        # 首屏已经能用了，再在空闲里把另外三页补建好——切过去就是直接翻层
        try:
            self.after(2200, self._prebuild_rest)
        except Exception:
            pass

    def _open_workbench(self, kind: str, first_build_platform: str = "",
                        **_ignored) -> None:
        """工作台统一入口：只在后台把原生控件搭好当"引擎"（流水线、事件队列、结果表）。

        旧的深蓝原生页已整体下线，任何情况下都不上屏；网页层是唯一界面。
        ``show`` 参数保留只为兼容旧调用，传什么都不影响显示。
        """
        first_build_platform = first_build_platform or getattr(self, "current_platform", "fastmoss")
        self._engine_only = True
        self._stop_home_flow()
        if not self._selection_built:
            if getattr(self, "_building_workbench", False):
                return
            self._building_workbench = True
            self._pending_kind = kind
            self._busy_show()
            self.after(30, lambda: self._first_build(first_build_platform))
            return
        self._switch_selection_tab(kind)

    def _open_web_page(self, key: str) -> None:
        """在 shell 文档内展示对应业务页；宿主不可用时静默。"""
        try:
            from . import web_shell
            web_shell.open_view(self, key)
        except Exception:
            pass

    def show_selection(self, platform: str = "fastmoss") -> None:
        platform = platform if platform in selection_data.PLATFORMS else "fastmoss"
        self._open_web_page("selection")
        if platform != getattr(self, "current_platform", None):
            try:
                self._switch_platform(platform)
            except Exception:
                pass

    def show_profit(self) -> None:
        """打开利润测算页。"""
        self._open_web_page("profit")

    def show_products(self) -> None:
        """打开商品库浏览页：只读展示本机已采集的全量商品。"""
        self._open_web_page("products")

    PRODUCT_PLATFORMS = ("fastmoss", "zhenghe", "feigua")

    def _build_products(self, parent: tk.Frame) -> None:
        TechHeader(parent, height=64, title="商品库 · 本机已采集全量商品").pack(fill="x")
        bar = tk.Frame(parent, bg=C["bg"])
        bar.pack(fill="x", padx=24, pady=(10, 6))
        # 全选框放在平台前面：可一键勾选当前可见全部商品，再批量删除不需要的品
        self.product_all_var = tk.BooleanVar(value=False)
        tk.Checkbutton(bar, text="全选", variable=self.product_all_var,
                       command=self._toggle_products_all, bd=0, bg=C["bg"],
                       activebackground=C["hover"], fg=C["text"], selectcolor=C["panel2"],
                       font=_font(9), cursor="hand2").pack(side="left", padx=(0, 10))
        tk.Button(bar, text="删除选中", command=self._delete_products_selected, bd=0,
                  bg=C["panel2"], fg=C["err"], activebackground=C["danger_bg"],
                  font=_font(9), padx=8, pady=2, cursor="hand2").pack(side="left", padx=(0, 12))
        tk.Button(bar, text="导出 CSV", command=self._export_products_csv, bd=0,
                  bg=C["panel2"], fg=C["text"], activebackground=C["hover"],
                  font=_font(9), padx=8, pady=2, cursor="hand2").pack(side="left", padx=(0, 8))
        tk.Button(bar, text="备份数据库", command=self._backup_database, bd=0,
                  bg=C["panel2"], fg=C["text"], activebackground=C["hover"],
                  font=_font(9), padx=8, pady=2, cursor="hand2").pack(side="left", padx=(0, 8))
        tk.Button(bar, text="恢复备份", command=self._restore_database, bd=0,
                  bg=C["panel2"], fg=C["text"], activebackground=C["hover"],
                  font=_font(9), padx=8, pady=2, cursor="hand2").pack(side="left", padx=(0, 8))
        tk.Button(bar, text="重试缺图", command=self._retry_failed_thumbs, bd=0,
                  bg=C["panel2"], fg=C["text"], activebackground=C["hover"],
                  font=_font(9), padx=8, pady=2, cursor="hand2").pack(side="left", padx=(0, 12))
        tk.Label(bar, text="平台", bg=C["bg"], fg=C["sub"], font=_font(9)).pack(side="left")
        self.product_platform_var = tk.StringVar(value="全部")
        plat_names = [("全部", "全部")] + [
            (k, selection_data.PLATFORMS[k]["name"]) for k in self.PRODUCT_PLATFORMS]
        self._product_plat_map = dict(plat_names)
        ttk.Combobox(bar, textvariable=self.product_platform_var,
                     values=[n for _, n in plat_names], state="readonly", width=12).pack(
            side="left", padx=(6, 12))
        self.product_platform_var.trace_add("write", lambda *_: self._refresh_products())
        tk.Label(bar, text="关键词", bg=C["bg"], fg=C["sub"], font=_font(9)).pack(side="left")
        self.product_keyword_var = tk.StringVar()
        kw = tk.Entry(bar, textvariable=self.product_keyword_var, width=22, bg=C["panel2"],
                      fg=C["text"], font=_font(9))
        kw.pack(side="left", padx=(6, 8))
        kw.bind("<Return>", lambda _e: self._refresh_products())
        tk.Button(bar, text="搜索", command=self._refresh_products, bd=0,
                  bg=C["accent"], fg="#FFFFFF", font=_font(9), padx=10,
                  cursor="hand2").pack(side="left")
        self.product_count_var = tk.StringVar(value="共 0 个商品")
        tk.Label(bar, textvariable=self.product_count_var, bg=C["bg"], fg=C["sub"],
                 font=_font(9)).pack(side="right")

        wrap = tk.Frame(parent, bg=C["panel"])
        wrap.pack(fill="both", expand=True, padx=24, pady=(2, 10))
        wrap.rowconfigure(0, weight=1)
        wrap.columnconfigure(0, weight=1)
        cols = ("platform", "rank", "title", "link", "search", "category", "price", "shipping",
                "commission", "sold", "sales7", "pop", "creators", "logistics", "ai",
                "first_seen", "last_seen", "action")
        self.products_tree = VirtualTable(wrap, columns=cols, show="tree headings", height=16,
                                          selectmode="extended", style="Tech.Treeview")
        self._prod_titles = {"platform": "平台", "rank": "排名", "title": "商品标题",
                             "link": "FastMoss链接", "search": "以图搜款", "category": "类目", "price": "售价",
                             "shipping": "运费", "commission": "佣金", "sold": "总销量",
                             "sales7": "近7天销量", "pop": "人气", "creators": "达人",
                             "logistics": "物流", "ai": "AI分", "first_seen": "首次采集",
                             "last_seen": "最近采集", "action": "删除"}
        self._prod_widths = {"platform": 84, "rank": 52, "title": 262, "link": 176,
                             "search": 82, "category": 150, "price": 84, "shipping": 62, "commission": 62,
                             "sold": 72, "sales7": 78, "pop": 58, "creators": 58,
                             "logistics": 76, "ai": 52, "first_seen": 108, "last_seen": 108,
                             "action": 58}
        self._prod_font = _font(10)
        self._prod_head_font = _font(10, "bold")
        self.products_tree.heading("#0", text="主图")
        self.products_tree.column("#0", width=80, minwidth=80, anchor="center", stretch=False)
        for key in cols:
            head_w = self._prod_head_font.measure(self._prod_titles[key]) + 18
            w = max(self._prod_widths[key], head_w)
            self._prod_widths[key] = w
            self.products_tree.heading(key, text=self._prod_titles[key])
            self.products_tree.column(
                key, width=w, minwidth=w,
                anchor="w" if key in ("title", "link", "category") else "center",
                stretch=False)
        # 商品库表默认 9 列（+主图）：同选品表，重绘成本砍掉近一半，
# 其余列（链接/搜款/运费/人气/达人/物流/采集时间）表头右键勾出来。
        _column_picker(self.products_tree, self._prod_titles,
                       ("platform", "rank", "title", "category", "price",
                        "commission", "sold", "sales7", "ai", "action"),
                       "products_tree")
        # 商品库表加斑马纹：奇数行浅底，长表上下扫读时不串行。
        self.products_tree.tag_configure("even", background=C["panel2"])
        # 缺图行浅红提示：主图下载失败、可点「重试缺图」或点占位图重下。
        self.products_tree.tag_configure("img_miss", background="#FBECEC")
        ys = ttk.Scrollbar(wrap, orient="vertical", command=self.products_tree.yview)
        xs = ttk.Scrollbar(wrap, orient="horizontal", command=self.products_tree.xview)
        self.products_tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.products_tree.grid(row=0, column=0, sticky="nsew")
        self.products_empty = tk.Label(
            wrap, text="", bg=C["panel"], fg=C["sub"], font=_font(10), justify="center")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        self._bind_scroll_idle(ys, "products")
        self.products_tree.bind("<Button-1>", self._on_products_click)
        self.products_tree.bind("<Double-1>", self._open_product_link)
        self.products_tree.bind("<Delete>", lambda _e: self._delete_products_selected())
        self._bind_scroll_idle(self.products_tree, "products")
        self._products_rows: Dict[str, Dict[str, Any]] = {}
        self._prod_thumbs: Dict[str, Any] = {}
        self._prod_thumb_failed: Dict[str, str] = {}
        self._prod_thumb_q: "queue.Queue" = queue.Queue()
        self._prod_thumb_gen = 0
        self._prod_thumb_req: Dict[str, int] = {}
        self._prod_cache_fp = None
        self._prod_build_gen = 0
        self._prod_drain_job = None
        self._prod_thumb_job = None
        if not hasattr(self, "_thumb_placeholder"):
            self._build_placeholder(self.products_tree)
        self._pump_prod_thumbs()

    def _refresh_products(self) -> None:
        """主线程入口：读筛选条件后把读库/过滤/排序挪到后台线程，避免阻塞界面。"""
        tree = getattr(self, "products_tree", None)
        if tree is None:
            return
        try:
            sel_name = self.product_platform_var.get()
            sel_key = next((k for k, n in self._product_plat_map.items() if n == sel_name), "全部")
            kw = self.product_keyword_var.get().strip().lower()
        except Exception:
            return
        # 作废上一轮未完成的构建结果（新请求到达时旧回调直接丢弃）
        gen = getattr(self, "_prod_build_gen", 0) + 1
        self._prod_build_gen = gen
        platforms = list(self.PRODUCT_PLATFORMS)

        def _worker() -> None:
            rows: List[Dict[str, Any]] = []
            fp = None
            try:
                all_rows: List[Dict[str, Any]] = []
                for p in platforms:
                    for r in selection_store.latest_rows(p, limit=0):
                        r["_platform_key"] = p
                        all_rows.append(r)

                def _keep(r: Dict[str, Any]) -> bool:
                    if sel_key != "全部" and r.get("_platform_key") != sel_key:
                        return False
                    if kw:
                        blob = " ".join(str(r.get(k) or "") for k in
                                        ("标题", "店铺", "类目", "商品ID")).lower()
                        if kw not in blob:
                            return False
                    return True

                rows = [r for r in all_rows if _keep(r)]
                rows.sort(key=lambda r: str(r.get("最近采集时间") or r.get("采集时间") or ""),
                          reverse=True)
                fp = (sel_key, kw, len(rows), len(all_rows),
                      max((str(r.get("最近采集时间") or r.get("采集时间") or "") for r in rows), default=""),
                      tuple(sum(1 for r in rows if r.get("_platform_key") == p) for p in platforms))
            except Exception as exc:
                app_log.error("商品库加载", exc)
                rows, fp = [], None
            try:
                self.after(0, lambda: self._prod_build_done(gen, rows, fp))
            except Exception:
                pass

        threading.Thread(target=_worker, name="products-load", daemon=True).start()

    def _prod_build_done(self, gen: int, rows: List[Dict[str, Any]], fp) -> None:
        """后台取数回到主线程：指纹未变就复用，否则清表后分批灌入。"""
        if gen != getattr(self, "_prod_build_gen", 0):
            return
        tree = getattr(self, "products_tree", None)
        if tree is None:
            return
        try:
            # 筛选条件与库内数据都没变，直接复用已有表格行，不整表重建
            if fp is not None and self._prod_cache_fp == fp and tree.get_children():
                self.product_count_var.set(f"共 {len(rows)} 个商品")
                return
            self._prod_cache_fp = fp
            tree.delete(*tree.get_children())
            self._products_rows = {}
            self._prod_thumbs.clear()
            self._prod_thumb_failed.clear()
            self._prod_thumb_req = {}
            self._prod_thumb_gen = getattr(self, "_prod_thumb_gen", 0) + 1
            if self.product_all_var.get():
                self.product_all_var.set(False)
            self._drain_prod_rows(rows, gen, 0)
            self._update_products_empty(rows, fp)
        except Exception as exc:
            app_log.error("商品库加载", exc)
            try:
                self.product_count_var.set(f"加载失败：{exc}")
            except Exception:
                pass

    def _update_products_empty(self, rows: List[Dict[str, Any]], fp) -> None:
        """商品库空态：区分“库里还没数据”与“筛选/搜索无匹配”。"""
        lbl = getattr(self, "products_empty", None)
        if lbl is None:
            return
        try:
            kw = self.product_keyword_var.get().strip()
            sel = self.product_platform_var.get()
            filtering = bool(kw) or sel != "全部"
            if rows:
                lbl.place_forget()
                return
            # fp 第 3 项筛选后条数、第 4 项库内总数；无 fp（加载失败）按无匹配兜底
            total = fp[3] if fp else 0
            if total == 0 and not filtering:
                lbl.configure(text="商品库还是空的\n去「开始选品」跑一轮采集，结果会自动入库")
            else:
                lbl.configure(text="没有匹配的商品\n换个关键字，或切换平台 / 清空搜索")
            lbl.place(relx=0.5, rely=0.5, anchor="center")
        except Exception:
            pass

    def _drain_prod_rows(self, rows: List[Dict[str, Any]], gen: int,
                          start: int, batch: int = 400) -> None:
        """分批把商品行灌进表格；每批之间让出主线程，避免一次性插入上千行卡顿。

        batch 从 60 提到 400：换 Canvas 表之后单行插入只要 0.06ms，真正的成本
        在每批之后那次整帧重绘，批数越少越好（500 行 9 批 → 2 批，从 330ms 到 60ms）。
        """
        tree = getattr(self, "products_tree", None)
        if tree is None or gen != getattr(self, "_prod_build_gen", 0):
            return
        end = min(len(rows), start + batch)
        for r in rows[start:end]:
            pkey = str(r.get("_platform_key") or "")
            pname = selection_data.PLATFORMS.get(pkey, {}).get("name", pkey)
            price_n = selection_data.num(r.get("售价下限"))
            price_text = (f"{r.get('币种', '')}{price_n:g}" if price_n
                          else str(r.get("售价下限") or "") or "—")
            ship_n = selection_data.num(r.get("运费"))
            ship_text = (f"{r.get('币种', '')}{ship_n:g}" if ship_n
                         else str(r.get("运费") or "") or "—")
            commission = str(r.get("佣金比例") or "").strip() or "—"
            link_text = str(r.get("商品链接") or r.get("TikTok链接") or "").strip()
            if link_text.lower().startswith(("http://", "https://")):
                link_text = link_text.split("://", 1)[-1]
            link_text = link_text or "—"
            has_img = bool(str(r.get("主图") or "").strip())
            values = (
                self._fit_text(pname, self._prod_widths["platform"] - 12, self._prod_font),
                str(r.get("排名") or "") or "—",
                self._fit_text(r.get("标题"), self._prod_widths["title"] - 12, self._prod_font),
                self._fit_text(link_text, self._prod_widths["link"] - 12, self._prod_font),
                "以图搜款" if has_img else "无图",
                self._fit_text(r.get("类目"), self._prod_widths["category"] - 12, self._prod_font),
                price_text, ship_text, commission,
                self._fmt(r.get("总销量")) or "—",
                self._fmt(r.get("近7天销量")) or "—",
                str(r.get("人气指标") or "") or "—",
                self._fmt(r.get("关联达人")) or "—",
                self._fit_text(r.get("物流类型"), self._prod_widths["logistics"] - 12, self._prod_font),
                str(r.get("AI分") or "") or "—",
                str(r.get("首次采集时间") or "")[:16],
                str(r.get("最近采集时间") or "")[:16],
                "删除",
            )
            _row_idx = len(self._products_rows)
            row_tag = ("even",) if _row_idx % 2 == 1 else ()
            iid = tree.insert("", "end", values=values, tags=row_tag,
                              image=getattr(self, "_thumb_placeholder", None) or "")
            self._products_rows[iid] = r
            # 主图不在这里排队取：整表 1200 行都取的话要连挂 30 轮、每轮整屏重绘
            # 一次（每次 60~100ms），打开一趟表就是一路顿。灌完按可视窗口取，见
            # _request_prod_thumbs。thumb_gen 仍在，滚动回来时按新一代校验。
        if end < len(rows):
            # 用 after(0) 而不是 after(8)：实测这块表格一帧重绘就要 130~220ms
            # （20 列 × 16 行，Tk 每格文字约 0.37ms），after(8) 会强制"每批都刷一屏"，
            # 2000 行就从 0.6 秒涨到 7 秒，反而更卡。after(0) 让 Tk 把灌行一次跑完，
            # 只在结束时重绘一屏，用户看到的是一次短暂停顿，不是连续 7 秒的顿挫。
            self._prod_drain_job = self.after(
                0, lambda: self._drain_prod_rows(rows, gen, end, batch))
            return
        self._prod_drain_job = None
        self.product_count_var.set(f"共 {len(rows)} 个商品")
        # 灌完先给看得见的这一屏取图，别一次性把上千行都排进下载队列
        self._request_prod_thumbs()
        # 商品库一刷完，光标就落到表格上：看图、抓图都是这一块的事
        if rows:
            self._cursor_fan_widgets(("products_tree",), purpose="刷新商品库")
            self._cursor_idle_soon(3000)
        # 当前若开着商品库静态稿，把最新行回灌到网页
        self._sync_web_hydrate()

    # ------------------------------------------------------------ 商品库：主图 / 链接 / 删除
    def _build_placeholder(self, master=None) -> None:
        """一张「无图」占位缩略图：下载失败或没有主图时显示它，不再留一块白。"""
        try:
            if Image is None or ImageTk is None:
                self._thumb_placeholder = None
                return
            from PIL import ImageDraw
            im = Image.new("RGB", (44, 44), "#EEF2F7")
            d = ImageDraw.Draw(im)
            d.rectangle([0, 0, 43, 43], outline="#D8E0EA")
            d.polygon([(7, 33), (18, 17), (26, 26), (32, 20), (37, 33)], fill=C["line"])
            d.ellipse([9, 7, 15, 13], fill=C["line"])
            self._thumb_placeholder = ImageTk.PhotoImage(im, master=master or self)
        except Exception:
            self._thumb_placeholder = None

    def _load_prod_thumb(self, url: str, iid: str, gen: int = 0) -> None:
        """商品库缩略图：工作线程取缓存/下载缩图，失败回占位，主线程统一挂。"""
        im = None
        load_exc: Optional[BaseException] = None
        try:
            # 走统一缩略图缓存：同图命中内存/磁盘，不重复下载解码
            im = imagefetch.get_thumb(url, size=44)
        except Exception as exc:
            im = None
            load_exc = exc
            app_log.warn("商品库主图下载", exc, f"iid={iid}")
        try:
            q = getattr(self, "_prod_thumb_q", None)
            if q is not None:
                q.put((iid, gen, im, url))
                self._prod_thumb_idle = 0
        except Exception:
            pass

    def _pump_prod_thumbs(self) -> None:
        # 滚动中先不挂图：挂一次就是整屏重绘 60~100ms，会跟用户的滚动抢帧
        if self._scroll_busy():
            try:
                self._prod_thumb_job = self.after(90, self._pump_prod_thumbs)
            except Exception:
                self._prod_thumb_job = None
            return
        did = 0
        q = getattr(self, "_prod_thumb_q", None)
        if q is not None:
            # 40 张/帧：同 _pump_thumbs，重绘是整屏成本，批量越大总耗时越低。
            for _ in range(40):
                try:
                    payload = q.get_nowait()
                except queue.Empty:
                    break
                did += 1
                try:
                    iid, gen, im = payload[0], payload[1], payload[2]
                    url = payload[3] if len(payload) > 3 else ""
                    if gen != getattr(self, "_prod_thumb_gen", 0):
                        continue
                    if not self.products_tree.exists(iid):
                        continue
                    if im is None:
                        self._prod_thumb_failed[iid] = url
                        if getattr(self, "_thumb_placeholder", None) is not None:
                            self.products_tree.item(iid, image=self._thumb_placeholder)
                        self._mark_thumb_failed(iid, True)
                        continue
                    self._prod_thumb_failed.pop(iid, None)
                    self._mark_thumb_failed(iid, False)
                    photo = ImageTk.PhotoImage(im, master=self.products_tree)
                    self._prod_thumbs[iid] = photo
                    # 缩略图缓存限量：超出上限时按插入顺序淘汰最旧的位图，避免长列表把内存占满。
                    if len(self._prod_thumbs) > 240:
                        for old in list(self._prod_thumbs.keys())[:60]:
                            old_iid = old
                            if old_iid in self._prod_thumbs:
                                del self._prod_thumbs[old_iid]
                    self.products_tree.item(iid, image=photo)
                except Exception as exc:
                    app_log.warn("商品库缩略图挂载", exc)
                    continue
        # 只有真挂了图才保持快档；空闲退避到 480ms，别在没人看图时每 80ms 醒一次
        n = 0 if did else min(3, getattr(self, "_prod_thumb_idle", 0) + 1)
        self._prod_thumb_idle = n
        try:
            self._prod_thumb_job = self.after(min(480, 80 * (2 ** n)), self._pump_prod_thumbs)
        except Exception:
            self._prod_thumb_job = None

    def _mark_thumb_failed(self, iid: str, failed: bool) -> None:
        """缺图行打浅红标记；成功后还原斑马纹底。"""
        try:
            tags = list(self.products_tree.item(iid, "tags") or [])
            if failed:
                if "img_miss" not in tags:
                    tags.append("img_miss")
            else:
                tags = [t for t in tags if t != "img_miss"]
            self.products_tree.item(iid, tags=tags)
        except Exception:
            pass

    def _reload_prod_thumb(self, iid: str) -> None:
        """按行重下主图：用于点占位图或批量重试缺图。"""
        url = str(self._prod_thumb_failed.get(iid)
                  or (self._products_rows.get(iid) or {}).get("主图") or "").strip()
        if not url:
            return
        gen = self._prod_thumb_gen
        pool = getattr(self, "_thumb_pool", None)
        if pool is not None:
            pool.submit(self._load_prod_thumb, url, iid, gen)
        else:
            threading.Thread(target=self._load_prod_thumb,
                             args=(url, iid, gen), name="prod-thumb", daemon=True).start()

    def _retry_failed_thumbs(self) -> None:
        """批量重下当前所有缺图行；没有失败项时提示。"""
        failed = list(self._prod_thumb_failed.keys())
        if not failed:
            messagebox.showinfo("没有缺图", "当前商品库主图都已加载成功，无需重试。", parent=self)
            return
        for iid in failed:
            if self.products_tree.exists(iid):
                self._reload_prod_thumb(iid)
        self.log(f"已重新尝试加载 {len(failed)} 张缺失主图。", "info")

    def _export_products_csv(self) -> None:
        """把商品库可见行导出为 CSV：写盘放到后台线程，几万行也不会把界面卡住。"""
        rows = list(self._products_rows.values())
        if not rows:
            messagebox.showinfo("没有数据", "商品库当前没有可导出的商品。", parent=self)
            return
        if getattr(self, "_exporting_csv", False):
            self.log("正在导出，稍等，别重复点。", "warn")
            return
        self._exporting_csv = True
        self.log(f"开始导出 {len(rows)} 个商品…（后台进行，界面可继续用）", "info")
        rows_snapshot = rows

        def done(ok: bool, path_or_err, n: int):
            self._exporting_csv = False
            if ok:
                self.log(f"商品库已导出 CSV：{path_or_err}", "ok")
                messagebox.showinfo("已导出", f"已导出 {n} 个商品：\n{path_or_err}", parent=self)
            else:
                self.log(f"导出失败：{path_or_err}", "error")
                messagebox.showerror("导出失败", f"导出 CSV 失败：{path_or_err}", parent=self)

        def work():
            try:
                import csv as _csv
                stamp = time.strftime("%Y%m%d_%H%M%S")
                out_dir = selection_data.OUTPUT_DIR
                out_dir.mkdir(parents=True, exist_ok=True)
                path = out_dir / f"商品库_可见导出_{stamp}.csv"
                fields = selection_data.FIELDS
                with path.open("w", encoding="utf-8-sig", newline="") as f:
                    writer = _csv.DictWriter(f, fieldnames=fields)
                    writer.writeheader()
                    for r in rows_snapshot:
                        writer.writerow({k: selection_data.csv_cell(r.get(k, "")) for k in fields})
                self.after(0, lambda: done(True, path, len(rows_snapshot)))
            except Exception as exc:
                app_log.error("商品库导出 CSV", exc)
                self.after(0, lambda e=str(exc): done(False, e, 0))

        threading.Thread(target=work, daemon=True, name="export-products-csv").start()

    def _backup_database(self) -> None:
        """整库备份到 runtime/selection/backup；拷库放后台，大库也不冻界面。"""
        if getattr(self, "_backing_up", False):
            self.log("正在备份，稍等，别重复点。", "warn")
            return
        self._backing_up = True
        self.log("正在备份选品库…（后台进行）", "info")

        def done(ok: bool, info: str) -> None:
            self._backing_up = False
            if ok:
                self.log(f"数据库已备份：{info}", "ok")
                messagebox.showinfo("备份完成", f"选品库已备份到：\n{info}", parent=self)
            else:
                self.log(f"备份失败：{info}", "error")
                messagebox.showerror("备份失败", f"备份失败：{info}", parent=self)

        def work():
            try:
                path = selection_store.backup_database()
                size_mb = selection_store.database_size() / 1024 / 1024
                msg = f"{path}（当前库 {size_mb:.1f} MB）"
                self.after(0, lambda: done(True, msg))
            except Exception as exc:
                app_log.error("数据库备份", exc)
                e = str(exc)
                self.after(0, lambda: done(False, e))

        threading.Thread(target=work, daemon=True, name="backup-db").start()

    def _restore_database(self) -> None:
        """从备份 db 恢复；恢复前会自动先备份当前库作为安全网。"""
        backups = selection_store.list_backups()
        initialdir = selection_store.BACKUP_DIR
        kwargs: Dict[str, Any] = {"title": "选择要恢复的备份数据库",
                                  "filetypes": [("数据库备份", "*.db"), ("所有文件", "*.*")]}
        if initialdir.exists():
            kwargs["initialdir"] = str(initialdir)
        path = filedialog.askopenfilename(**kwargs)
        if not path:
            return
        if not backups:
            if not messagebox.askyesno("确认恢复", "未检测到历史备份，仍要从所选文件恢复吗？", parent=self):
                return
        if not messagebox.askyesno(
                "确认恢复",
                "恢复会用所选备份覆盖当前选品库（覆盖前已自动备份当前库）。\n确定继续？",
                parent=self):
            return
        try:
            selection_store.restore_database(path)
            self.log("数据库已从备份恢复，正在刷新商品库。", "ok")
            self._refresh_products()
            messagebox.showinfo("恢复完成", "选品库已恢复，商品库已刷新。", parent=self)
        except Exception as exc:
            app_log.error("数据库恢复", exc)
            messagebox.showerror("恢复失败", f"恢复失败：{exc}", parent=self)

    def _toggle_products_all(self) -> None:
        try:
            children = self.products_tree.get_children()
            self.products_tree.selection_set(children if self.product_all_var.get() else ())
        except Exception:
            pass

    def _on_products_click(self, event) -> None:
        """点「以图搜款 / 删除」列直接动作；点链接列双击打开；点占位主图重下；点标题/链接选中即可。"""
        try:
            iid = self.products_tree.identify_row(event.y)
            col = self.products_tree.identify_column(event.x)
            if not iid:
                return
            if col == "#0" and iid in self._prod_thumb_failed:
                self._reload_prod_thumb(iid)
                self.log("已重新尝试加载该行主图。", "info")
                return
            key = _col_key_at(self.products_tree, col)
            if key:
                if key == "action":
                    self._delete_product_rows([iid], confirm=True)
                elif key == "search":
                    self._image_search_1688_product(iid)
                elif key == "link":
                    self._open_product_link(event)
        except Exception as exc:
            app_log.warn("商品库点击动作", exc)

    def _image_search_1688_product(self, iid: str) -> None:
        """商品库：点「以图搜款」→ 取该行主图，打开 1688 图搜页并上传。"""
        row = self._products_rows.get(iid) or {}
        img = str(row.get("主图") or "").strip()
        if not img:
            self.log("这条商品没有主图，无法以图搜款；请先补主图。", "warn")
            try:
                messagebox.showinfo("无主图", "这条商品没有可上传的主图，无法以图搜款。",
                                    parent=self)
            except Exception:
                pass
            return
        try:
            row["图搜时间"] = time.strftime("%Y-%m-%d %H:%M")
            self._products_rows[iid] = row
        except Exception:
            pass
        self._open_1688_by_image(img)

    def _open_1688_by_image(self, img: str) -> None:
        """以图搜款：打开 1688 图搜页，并把这张图真的传上去。

        分工（按你说的口径）：
        - 点「1688搜款」→ 只跳 1688 主页；
        - 点「以图搜款」→ 打开图搜页 + 上传这一行/这一条的主图。
        主图是本地文件就直接传；是公网链接就先落盘再传。

        注意：整段（下载主图 / 起浏览器 / 注入文件 / 剪贴板兜底）都可能耗时几秒到二十秒，
        一律放后台线程，主线程只更新状态文字，绝不冻界面。
        """
        # 重入保护：连续点两行会起两个 worker 抢同一浏览器的文件注入队列，
        # 待上一次收尾（含兜底）后再允许下一次。
        if getattr(self, "_img_search_busy", False):
            self.log("上一次 1688 图搜还在准备，请稍候再点。", "warn")
            return
        self._img_search_busy = True
        self.log("正在准备主图并打开 1688 图搜页…", "info")

        def _run() -> None:
            try:
                self._image_search_worker(img)
            finally:
                self._img_search_busy = False

        threading.Thread(target=_run, name="img-search-1688", daemon=True).start()

    def _image_search_worker(self, img: str) -> None:
        """后台线程：下载主图 → 起浏览器 → 注入上传；失败退回剪贴板兜底。"""

        def post(level: str, msg: str) -> None:
            try:
                self.after(0, lambda: self.log(msg, level))
            except Exception:
                pass

        local = self._localize_image(img)
        if not local or not os.path.exists(local):
            try:
                self.after(0, lambda: messagebox.showinfo(
                    "没有主图", "这条商品没有可上传的主图。", parent=self))
            except Exception:
                pass
            return
        # 在主文档与一层 iframe 内查找 file input；跨域 iframe 取不到 contentDocument 时跳过。
        js_find = ("(function(){function f(d){if(!d)return null;"
                   "var i=d.querySelector('input[type=file]');if(i)return i;"
                   "var fr=d.querySelectorAll('iframe');"
                   "for(var k=0;k<fr.length;k++){try{var j=fr[k].contentDocument;"
                   "if(j){var x=f(j);if(x)return x;}}catch(e){}}return null;}"
                   "return f(document)?'yes':'no';})()")
        js_click = ("(function(){function f(d){if(!d)return null;"
                    "var i=d.querySelector('input[type=file]');if(i)return i;"
                    "var fr=d.querySelectorAll('iframe');"
                    "for(var k=0;k<fr.length;k++){try{var j=fr[k].contentDocument;"
                    "if(j){var x=f(j);if(x)return x;}}catch(e){}}return null;}"
                    "var i=f(document);if(i){i.click();return 'clicked';}return 'none';})()")
        try:
            b = browser()
            # 用 new_tab 而不是 start：浏览器已在跑榜单时 start 只复用进程、不导航，
            # 会停留在旧页面找不到上传控件；new_tab 另开标签并切过去，保留榜单页。
            r = b.new_tab("https://s.1688.com/youyuan/index.htm")
            if r.get("ok"):
                b.show()
                # 等上传控件就绪（约 8 秒，0.5 秒轮询一次），避免页面没加载完就注入。
                ready = False
                # 退避轮询：页面通常 0.2–0.5 秒就绪，固定 0.5 秒×16 次要白等最多 8 秒。
                delay = 0.15
                for _ in range(12):
                    chk = b.call("eval", {"js": js_find}, timeout=4)
                    if chk.get("result") in (True, "yes"):
                        ready = True
                        break
                    time.sleep(delay)
                    delay = min(delay * 1.6, 1.2)
                if ready:
                    up = b.call("upload_files", {"files": [local]}, timeout=10)
                    click = b.call("eval", {"js": js_click}, timeout=10)
                    if up.get("ok") and click.get("result") == "clicked":
                        post("ok", "已打开 1688 图搜页并上传主图。")
                        return
                    if not up.get("ok"):
                        app_log.warn("1688图搜上传", up.get("error") or "upload_files 未成功", local[:120])
                    post("warn", "文件注入未成功，改走剪贴板兜底。")
                else:
                    post("warn", "1688 图搜页上传控件未就绪，改走剪贴板兜底。")
            else:
                post("warn", f"内置浏览器没起来：{r.get('error')}，改用系统浏览器")
        except Exception as exc:
            app_log.error("1688图搜上传", exc)
            post("warn", f"上传 1688 图搜失败：{exc}")

        # 兜底：系统浏览器开图搜页 + 把图片放进剪贴板，手动 Ctrl+V 也能搜
        try:
            import webbrowser
            webbrowser.open("https://s.1688.com/youyuan/index.htm")
            copied = self._copy_image_to_clipboard(local)
            if copied:
                post("ok", "已打开 1688 图搜页，主图已复制到剪贴板（页面里 Ctrl+V 即可）。")
            else:
                post("warn", "已打开 1688 图搜页，但剪贴板复制失败；可手动在页面上传主图。")
        except Exception as exc:
            app_log.error("1688图搜兜底", exc)
            post("warn", f"以图搜款打开失败：{exc}")

    def _localize_image(self, img: str) -> str:
        """把主图变成本地绝对路径：本地文件直接用，http 链接先下载到缓存目录。

        下载走 imagefetch（curl 优先 + 图片 magic 校验），与流水线主图一致：
        FastMoss 图床会按 Python TLS 指纹返回 567 拦截码，裸 urllib 容易把
        HTML 错误页当成图存下来，再上传给 1688 就搜不到同款。
        """
        img = str(img or "").strip()
        if not img:
            return ""
        if not img.lower().startswith("http"):
            return img if os.path.exists(img) else ""
        try:
            from .config import ROOT
            import hashlib
            cache = ROOT / "runtime" / "cache" / "img_search"
            cache.mkdir(parents=True, exist_ok=True)
            ext = os.path.splitext(img.split("?")[0])[1].lower() or ".jpg"
            if ext not in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
                ext = ".jpg"
            dst = cache / (hashlib.md5(img.encode("utf-8")).hexdigest() + ext)
            # 复用旧缓存前先校验是真图片，避免历史坏文件（HTML 错误页）被再次上传。
            if dst.exists() and dst.stat().st_size > 1024:
                try:
                    if imagefetch.looks_like_image(dst.read_bytes()[:512]):
                        return str(dst)
                except Exception:
                    pass
            if imagefetch.save(img, dst, timeout=12):
                return str(dst) if dst.exists() and dst.stat().st_size > 1024 else ""
            return ""
        except Exception as exc:
            # 这里可能跑在后台线程，不能直接动 Tk 控件，只记日志
            app_log.warn("主图落盘", exc, img[:120])
            return ""

    def _copy_image_to_clipboard(self, path: str) -> bool:
        """把本地图片放到系统剪贴板；成功返回 True，失败返回 False（不影响主流程）。"""
        try:
            if not path or not os.path.exists(path):
                return False
            ps = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
                  "$i=[System.Drawing.Image]::FromFile('" + path.replace("'", "''") + "');"
                  "[System.Windows.Forms.Clipboard]::SetImage($i)")
            r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps],
                               capture_output=True, timeout=10,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return r.returncode == 0
        except Exception as exc:
            app_log.warn("剪贴板复制主图", exc, str(path)[:120])
            return False

    def _open_product_link(self, event=None) -> None:
        try:
            iid = self.products_tree.identify_row(event.y) if event is not None else ""
            if not iid:
                sel = self.products_tree.selection()
                iid = sel[0] if sel else ""
            row = self._products_rows.get(iid) or {}
            url = str(row.get("商品链接") or row.get("TikTok链接") or "").strip()
            if not url:
                messagebox.showinfo("没有链接", "这条商品没有采到商品链接；登录后重跑可补全。", parent=self)
                return
            self._open_url(url)
            self.log(f"已打开商品链接：{url[:80]}", "ok")
        except Exception as exc:
            self.log(f"打开商品链接失败：{exc}", "warn")

    def _delete_products_selected(self) -> None:
        try:
            sel = list(self.products_tree.selection())
        except Exception:
            sel = []
        self._delete_product_rows(sel, confirm=True)

    def _delete_product_rows(self, iids: List[str], confirm: bool = True) -> None:
        items = []
        for iid in iids:
            r = self._products_rows.get(iid)
            if not r:
                continue
            items.append((str(r.get("_platform_key") or ""), str(r.get("_key") or "")))
        if not items:
            messagebox.showinfo("先选商品", "先勾选或点选要删的商品行。", parent=self)
            return
        if confirm:
            row0 = self._products_rows.get(iids[0], {}) if iids else {}
            title = str(row0.get("标题") or "")
            msg = (f"确定删除这 1 个商品？\n{title[:60]}\n\n只删本机商品库这一行，"
                   "不影响观测历史与结果台账。" if len(items) == 1 else
                   f"确定删除选中的 {len(items)} 个商品？\n只删本机商品库，不影响观测历史与结果台账。")
            if not messagebox.askyesno("删除商品", msg, parent=self):
                return
        snapshot = list(items)
        if self._batch_busy:
            self.log("正在处理上一批，请稍候。", "warn")
            return
        self._batch_busy = True

        def work() -> None:
            try:
                n = selection_store.delete_products(snapshot)

                def done() -> None:
                    self._batch_busy = False
                    self.log(f"已从商品库删除 {n} 个商品（观测历史与结果台账保留）。", "ok")
                    self._refresh_products()

                self.after(0, done)
            except Exception as exc:
                def fail() -> None:
                    self._batch_busy = False
                    messagebox.showwarning("删除失败", str(exc), parent=self)
                self.after(0, fail)

        threading.Thread(target=work, daemon=True, name="delete-products").start()

    def _on_page_configure(self, _event=None) -> None:
        """内容高度变化后更新滚动范围。"""
        try:
            self.page_canvas.configure(scrollregion=self.page_canvas.bbox("all"))
        except Exception:
            pass

    def _on_page_canvas_configure(self, event) -> None:
        """让内层页面始终和可视宽/高一致。

        宽度对齐可视宽度，避免只占左侧一条；高度取「内容需求高度」与「可视高度」的较大值，
        这样内容比窗口短时页面也铺满视口，结果表能吃到 expand 的多余纵向空间，
        不会在表格下面留一大片空白；内容更长时仍是原来的滚动行为。
        """
        try:
            self.page_canvas.itemconfigure(self._page_window, width=event.width)
            need = max(int(self.page.winfo_reqheight()), int(event.height))
            self.page_canvas.itemconfigure(self._page_window, height=need)
        except Exception:
            pass

    def _wheel_text(self, text, event, linux_dir=0) -> str:
        """只读 Text（state=disabled）也响应滚轮。"""
        delta = getattr(event, "delta", 0) or 0
        if linux_dir:
            delta = linux_dir * 120
        if not delta:
            return "break"
        steps = max(1, int(abs(delta) / 120 + 0.5)) if abs(delta) >= 120 else 1
        signed = -steps * 3 if delta > 0 else steps * 3
        if not smooth.scroll(text, signed):
            try:
                text.yview_scroll(signed, "units")
            except Exception:
                pass
        if text is getattr(self, "log_text", None):
            self._sync_log_follow()
        return "break"

    @staticmethod
    def _is_inside(widget, parent) -> bool:
        while widget is not None:
            if widget == parent:
                return True
            widget = getattr(widget, "master", None)
        return False

    def _on_selection_wheel(self, event) -> None:
        """鼠标滚轮滚整页；结果表和日志区保留自己的滚动。

        注：页面滚动实际由 App._scroll_at 的全局滚轮统一处理（它能跨窗口找到指针下的
        可滚画布）；这里保留兜底逻辑，不再单独 bind_all，避免同一次滚动被处理两遍。
        """
        if not _alive(getattr(self, "selection", None)):
            return
        if not _alive(getattr(self, "selection_view", None)):
            return
        # 别的窗口（主对话窗等）的滚轮事件不要在这里滚选品页；判断不了就放行
        try:
            _w = event.widget
            _top = _w.winfo_toplevel() if hasattr(_w, "winfo_toplevel") else None
            if _top is not None and getattr(_top, "_w", "") != getattr(self, "_w", ""):
                return
        except Exception:
            pass
        for inner in (getattr(self, "tree", None), getattr(self, "log_text", None)):
            if inner is not None and self._is_inside(event.widget, inner):
                return
        if not getattr(event, "delta", 0):
            return
        # 滚轮：把一次滚动里连发的多个 delta 累计起来，16ms 内只落一次地。
        # 以前是"8ms 内直接丢掉"，快滚时会丢行程、一卡一跳；现在是累计后整帧应用，
        # 滚轮手感是一格一格连着走，既顺又不重复滚。
        try:
            self._wheel_acc = getattr(self, "_wheel_acc", 0) + int(event.delta or 0)
        except Exception:
            return "break"
        if getattr(self, "_wheel_job", None) is None:
            try:
                self._wheel_job = self.after(16, self._apply_wheel)
            except Exception:
                self._wheel_job = None
        # 阻断工作台那层 bind_all 再滚一次，避免一次滚动跑两倍
        return "break"

    def _apply_wheel(self) -> None:
        """把累计的滚轮量一次滚完：每格 120 对应 3 行，跟手且不丢行程。"""
        self._wheel_job = None
        acc = getattr(self, "_wheel_acc", 0)
        self._wheel_acc = 0
        if not acc:
            return
        try:
            steps = max(1, round(abs(acc) / 120)) * 3
            signed = -steps if acc > 0 else steps
            if smooth.scroll(self.page_canvas, signed):
                return
            self.page_canvas.yview_scroll(signed, "units")
        except Exception:
            pass

    def _build_selection_rail(self) -> None:
        """选品页左侧导航：和工作台同一套流动星云 + 暗玻璃。"""
        try:
            # 1360 宽默认展开到 176，保留参考图的侧栏比例；窄窗再收成 96。
            self._rail_expanded = self.winfo_width() >= 1180
        except Exception:
            self._rail_expanded = True
        rail = tk.Canvas(self.selection_shell, bg=C["bg"], width=176,
                         highlightthickness=0, bd=0, cursor="hand2")
        rail.pack(side="left", fill="y", padx=(10, 8), pady=12)
        self.selection_rail = rail
        self._rail_hits = []
        self._rail_flow = CosmicFlow(rail, top="#05020F", bottom="#211044",
                                     stars=30, glows=2, tag="rail_flow", fps=20)
        rail.bind("<Configure>", self._on_rail_configure, add="+")
        rail.bind("<Button-1>", self._rail_click, add="+")
        self._rail_draw_job = None
        self._apply_rail_mode()

    def _on_rail_configure(self, _event=None) -> None:
        """侧栏尺寸变化防抖：拖动/缩放期间不逐帧整段重绘，停手 180ms 再画一次。"""
        if self._rail_draw_job is not None:
            try:
                self.after_cancel(self._rail_draw_job)
            except Exception:
                pass
        self._rail_draw_job = self.after(180, self._draw_selection_rail)

    def _draw_selection_rail(self) -> None:
        rail = getattr(self, "selection_rail", None)
        if rail is None or not rail.winfo_exists():
            return
        w = max(2, rail.winfo_width())
        h = max(2, rail.winfo_height())
        rail.delete("rail_ui")
        self._rail_hits = []
        expanded = bool(getattr(self, "_rail_expanded", False))

        # 磨砂玻璃面板
        _round_rect(rail, 1, 1, w - 2, h - 2, 20, fill=C["panel"],
                    outline=C["line"], width=1, tags="rail_ui")
        rail.create_line(18, 2, w - 18, 2, fill=C["hover"], tags="rail_ui")

        # logo
        _round_rect(rail, 16, 16, 52, 52, 12, fill=C["accent"],
                    outline=C["line"], width=1, tags="rail_ui")
        rail.create_text(34, 34, text="莹", fill="#FFFFFF",
                         font=_font(14, "bold"), tags="rail_ui")
        if expanded:
            rail.create_text(62, 27, text="小莹", anchor="w", fill=C["text"],
                             font=_font(12, "bold"), tags="rail_ui")
            rail.create_text(62, 45, text="智能选品系统", anchor="w", fill=C["sub"],
                             font=_font(7, "bold"), tags="rail_ui")
        rail.create_line(16, 72, w - 16, 72, fill=C["line"], tags="rail_ui")

        if expanded:
            rail.create_text(18, 92, text="主菜单", anchor="w", fill=C["sub"],
                             font=_font(7, "bold"), tags="rail_ui")

        nav = (
            ("home", "工作台", "工作台", self._back_home),
            ("selection", "半自动选品", "选品", self.show_selection),
            ("products", "商品库", "商品", self.show_products),
            ("profit", "利润测算", "利润", self.show_profit),
            ("browser", "内置浏览器", "浏览", self._open_browser),
        )
        item_y = 108 if expanded else 84
        active_key = getattr(self, "_selection_tab", "selection")
        for kind, full, compact, cmd in nav:
            active = kind == active_key
            if active:
                _round_rect(rail, 10, item_y, w - 10, item_y + 42, 12,
                            fill=C["accent"], outline=C["line"], width=1, tags="rail_ui")
            color = "#FFFFFF" if active else C["sub"]
            if expanded:
                before = set(rail.find_all())
                self._nav_icon(24, item_y + 12, kind, color, canvas=rail)
                for item in set(rail.find_all()) - before:
                    rail.addtag_withtag("rail_ui", item)
                rail.create_text(48, item_y + 21, text=full, anchor="w",
                                 fill=color, font=_font(9, "bold" if active else "normal"),
                                 tags="rail_ui")
            else:
                rail.create_text(w / 2, item_y + 15, text=compact,
                                 fill=color, font=_font(7, "bold" if active else "normal"),
                                 tags="rail_ui")
            self._rail_hits.append((8, item_y, w - 8, item_y + 44, cmd))
            item_y += 46

        bottom = h - 76
        if expanded:
            rail.create_line(16, bottom - 14, w - 16, bottom - 14,
                             fill=C["line"], tags="rail_ui")
            rail.create_text(18, bottom + 2, text="切换页面不丢当前筛选",
                             anchor="w", fill=C["sub"], font=_font(7), tags="rail_ui")
            rail.create_text(w - 18, bottom + 2, text=("收起 «" if expanded else "展开 »"),
                             anchor="e", fill=C["sub"], font=_font(7), tags="rail_ui")
            self._rail_hits.append((10, bottom - 10, w - 10, bottom + 16,
                                    self._toggle_selection_rail))
            rail.create_text(18, bottom + 26, text="←  返回工作台", anchor="w",
                             fill=C["accent"], font=_font(8, "bold"), tags="rail_ui")
            self._rail_hits.append((10, bottom + 16, w - 10, bottom + 40,
                                    self._back_home))
        else:
            rail.create_text(w / 2, bottom + 2, text="«" if expanded else "»",
                             fill=C["sub"], font=_font(9, "bold"), tags="rail_ui")
            self._rail_hits.append((10, bottom - 10, w - 10, bottom + 18,
                                    self._toggle_selection_rail))
            rail.create_text(w / 2, bottom + 28, text="←", fill=C["accent"],
                             font=_font(10, "bold"), tags="rail_ui")
            self._rail_hits.append((10, bottom + 18, w - 10, bottom + 44,
                                    self._back_home))

        # 底部状态灯：FastMoss 可用时青色，否则琥珀色
        try:
            fm_ok = self._fastmoss_ok()
        except Exception:
            fm_ok = False
        rail.create_oval(17, h - 35, 23, h - 29,
                         fill="#1F7A4C" if fm_ok else "#9A6414", outline="", tags="rail_ui")
        if expanded:
            rail.create_text(31, h - 32, text="FastMoss 在线" if fm_ok else "FastMoss 待配置",
                             anchor="w", fill=C["sub"], font=_font(7), tags="rail_ui")

    def _rail_click(self, event) -> None:
        for x1, y1, x2, y2, cmd in getattr(self, "_rail_hits", []):
            if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                try:
                    cmd()
                except Exception:
                    pass
                return

    def _apply_rail_mode(self) -> None:
        expanded = bool(getattr(self, "_rail_expanded", False))
        try:
            self.selection_rail.configure(width=176 if expanded else 96)
        except Exception:
            pass
        self._draw_selection_rail()

    def _toggle_selection_rail(self) -> None:
        self._rail_expanded = not bool(getattr(self, "_rail_expanded", False))
        self._apply_rail_mode()


    def _set_rail_active(self, kind: str) -> None:
        self._selection_tab = kind
        self._draw_selection_rail()

    def _ensure_page(self, kind: str) -> None:
        """按需建页：只建第一回切过去的那一页，之后复用。

        每页几十块玻璃面板，建一次要几百毫秒；攒在一起就是“切页卡半天”。
        这里按页精准建，配合 _prebuild_rest() 在空闲时把剩下的补上。
        """
        if kind in self._built_pages:
            return
        try:
            if kind == "profit":
                self.profit_page = ProfitPage(self.profit_view, on_back=self.show_selection)
                self.profit_page.pack(fill="both", expand=True)
            elif kind == "products":
                self._build_products(self.products_view)
        except Exception as exc:
            app_log.warn("建页(%s)" % kind, exc)
        finally:
            self._built_pages.add(kind)

    def _prebuild_rest(self) -> None:
        """把剩下的子页面在空闲里一页一页补建好，切过去时就直接是“翻层”。

        每次只建一页、间隔 60ms，避免连续占住主线程让窗口发顿。
        """
        rest = [k for k in ("products", "profit") if k not in self._built_pages]
        if not rest:
            return
        kind = rest[0]

        def _step():
            try:
                if kind not in self._built_pages:
                    self._ensure_page(kind)
            except Exception:
                pass
            try:
                # 一页建完歇 260ms 再建下一页：既不拖住输入，也不让用户察觉
                self.after(260, self._prebuild_rest)
            except Exception:
                pass

        try:
            self.after(260, _step)
        except Exception:
            pass

    def _switch_selection_tab(self, kind: str) -> None:
        """右侧四个视图叠在同一格里，切页只翻最上面那层。

        顺序很重要：先把目标页的内容准备好（拉数、重建列表），这时用户看到
        的还是上一页；全部就绪后才 tkraise，所以切换过程中不会露出窗口底色。
        """
        self._ensure_page(kind) if kind != "selection" else None
        try:
            if kind == "profit" and self.profit_page is not None:
                self.profit_page.on_show()
            elif kind == "products" and "products" in self._built_pages:
                self._refresh_products()
        except Exception as exc:
            app_log.warn("切页预载(%s)" % kind, exc)
        name = {"profit": "profit_view",
                "products": "products_view"}.get(kind, "selection_view")
        # 先刷左侧导航的高亮，再翻页：两处同时变，不会出现“页面换了但高亮还留在上一项”
        self._set_rail_active(kind)
        try:
            target = getattr(self, name)
            target.grid(row=0, column=0, sticky="nsew")
            target.tkraise()
        except Exception:
            try:
                getattr(self, name).pack(fill="both", expand=True)
            except Exception:
                pass
        # 切页后把整页滚动条归位到顶部，避免停留在上一页的中间位置看漏筛选区
        try:
            self.page_canvas.yview_moveto(0.0)
        except Exception:
            pass
        try:
            self._veil.lift()
        except Exception:
            pass

    def _build_selection(self) -> None:
        self.selection = tk.Frame(self, bg=C["bg"])
        # 首页在底层，工作台盖上去；两者共用一个格子，只换谁在上面
        self.selection.grid(row=0, column=0, sticky="nsew")
        self.selection_shell = tk.Frame(self.selection, bg=C["bg"])
        self.selection_shell.pack(fill="both", expand=True)
        self._build_selection_rail()
        self.selection_content = tk.Frame(self.selection_shell, bg=C["bg"])
        self.selection_content.pack(side="left", fill="both", expand=True)
        # 四个视图全部叠进同一格：切页只 tkraise，不做“先拿掉旧的再放新的”
        try:
            self.selection_content.grid_rowconfigure(0, weight=1)
            self.selection_content.grid_columnconfigure(0, weight=1)
        except Exception:
            pass
        self.selection_view = tk.Frame(self.selection_content, bg=C["bg"])
        # 整页纵向滚动：筛选/运行区再长，也能用右侧滚轮或鼠标滚轮往下看。
        self.page_canvas = tk.Canvas(self.selection_view, bg=C["bg"], highlightthickness=0, bd=0)
        self.page_scroll = ttk.Scrollbar(self.selection_view, orient="vertical",
                                         command=self.page_canvas.yview)
        self.page_canvas.configure(yscrollcommand=self.page_scroll.set)
        smooth.bind_scrollbar(self.page_canvas, self.page_scroll)
        self.page_scroll.pack(side="right", fill="y")
        self.page_canvas.pack(side="left", fill="both", expand=True)
        self.page = tk.Frame(self.page_canvas, bg=C["bg"])
        self._page_window = self.page_canvas.create_window((0, 0), window=self.page, anchor="nw")
        self.page.bind("<Configure>", self._on_page_configure)
        self.page_canvas.bind("<Configure>", self._on_page_canvas_configure)
        # 页面滚动交给 App._scroll_at 的全局滚轮统一处理（跨窗口、只滚有滚动范围的画布）；
        # 这里不再重复 bind_all，否则同一次滚轮会被两处处理，滚动距离翻倍。
        # self.selection.bind_all("<MouseWheel>", self._on_selection_wheel, add="+")

        # 三个子页面【懒建】：先只搭空壳，页面内容等真正切过去（或空闲时）再建。
        # 原来四页一起建，首开要等几秒且中途整窗不响应——这是“打开就卡”的主因。
        self.profit_view = tk.Frame(self.selection_content, bg=C["bg"])
        self.products_view = tk.Frame(self.selection_content, bg=C["bg"])
        self.profit_page = None
        self._built_pages: set = set()
        for _view in (self.selection_view, self.profit_view, self.products_view):
            _view.grid(row=0, column=0, sticky="nsew")
        self.selection_view.tkraise()
        self._set_rail_active("selection")

        # 下面按“壳 → 页头 → 平台条 → 筛选 → 运行 → 结果 → 日志”顺序装配。
        # 拆件的意义不只是行数：改运行区不用再滚过 300 行表格列定义。
        # 顺序不能改——Tk 的 pack(side=...) 是“先到先占边”，结果区先占左边、
        # 日志区再占右边，反了就会把表格挤成一条缝。
        self._build_selection_head()
        self._build_platform_bar()
        self._build_filter_card()
        self._build_run_panel()
        bottom = self._build_results_tree()
        self._build_log_panel(bottom)
        self._refresh_unified_status()
        self._refresh_calibration_label()
        self.after(250, self._refresh_auth_async)
        self.after(900, self._show_onboarding_once)

    def _build_selection_head(self) -> None:
        """页头：标题 + 返回工作台 / 1688 采购 / 状态文案。"""
        TechHeader(self.page, height=64, title="小莹半自动选品").pack(fill="x")

        nav = tk.Frame(self.page, bg=C["bg"])
        nav.pack(fill="x", padx=24, pady=(10, 6))
        tk.Button(nav, text="←  返回工作台", command=self._back_home, bd=0,
                  bg=C["bg"], fg=C["accent"], activebackground=C["hover"],
                  font=_font(10), cursor="hand2").pack(side="left")
        tk.Button(nav, text="1688 采购", command=self._open_1688, bd=0,
                  bg=C["panel2"], fg=C["text"], activebackground=C["hover"],
                  font=_font(9), padx=10, pady=3, cursor="hand2").pack(side="right", padx=(0, 12))
        tk.Label(nav, textvariable=self.status_var, bg=C["bg"], fg=C["sub"],
                 font=_font(10)).pack(side="right")

    def _build_platform_bar(self) -> None:
        """平台切换胶囊（FastMoss / 郑和 / 飞瓜）+ 登录状态。"""
        # 平台切换：胶囊标签，不再用两块占满整行的大卡片
        pbar = tk.Frame(self.page, bg=C["bg"])
        pbar.pack(fill="x", padx=22, pady=(4, 2))
        self.platform_buttons: Dict[str, tk.Button] = {}
        for key, title, sub in (
            ("fastmoss", "FastMoss", "TikTok 商品榜 · 7 个榜单 · 接口仅销量/新品"),
            ("zhenghe", "郑和数据", "独立国家/类目 · 畅销榜 + 新品榜"),
            ("feigua", "飞瓜数据", "抖音商品榜 · 网页逐条流水线"),
        ):
            b = tk.Button(pbar, text=f"{title}   {sub}",
                          command=lambda k=key: self._switch_platform(k),
                          bd=0, relief="flat", bg=C["panel2"], fg=C["sub"],
                          activebackground=C["hover"], activeforeground=C["text"],
                          font=_font(9), padx=8, pady=8, cursor="hand2",
                          highlightthickness=1, highlightbackground=C["line"])
            b.pack(side="left", padx=(0, 8))
            self.platform_buttons[key] = b
        tk.Button(pbar, text="打开登录", command=self._open_login_page,
                  bd=0, bg=C["panel"], fg=C["accent"], activebackground=C["hover"],
                  font=_font(8), cursor="hand2").pack(side="right", padx=(6, 0))
        tk.Label(pbar, textvariable=self.auth_var, bg=C["bg"], fg=C["sub"],
                 font=_font(8)).pack(side="right", padx=(10, 4))

    def _build_filter_card(self) -> None:
        """筛选卡外壳；具体筛选项由 _render_filters 在切平台时重建。"""
        # 筛选区
        fcard = tk.Frame(self.page, bg=C["line"], padx=1, pady=1)
        fcard.pack(fill="x", padx=22, pady=(6, 4))
        self.filter_card = tk.Frame(fcard, bg=C["panel"])
        self.filter_card.pack(fill="x")
        self.filter_head = tk.Frame(self.filter_card, bg=C["panel"])
        self.filter_head.pack(fill="x", padx=14, pady=(8, 2))
        self.filter_title = tk.Label(self.filter_head, text="FastMoss 筛选", bg=C["panel"],
                                     fg=C["text"], font=_font(11, "bold"))
        self.filter_title.pack(side="left")
        self.platform_hint = tk.Label(self.filter_head, text="", bg=C["panel"], fg=C["sub"],
                                      font=_font(9))
        self.platform_hint.pack(side="left", padx=12)
        self.quick_box = tk.Frame(self.filter_head, bg=C["panel"])
        self.quick_box.pack(side="right")

        self.filter_body = tk.Frame(self.filter_card, bg=C["panel"])
        self.filter_body.pack(fill="x", padx=14, pady=(0, 4))

    def _build_run_panel(self) -> None:
        """运行卡：模式、跑榜区间、开始/暂停/停止、体验工具条、进度条。"""
        # 运行区
        rcard = tk.Frame(self.page, bg=C["line"], padx=1, pady=1)
        rcard.pack(fill="x", padx=22, pady=(4, 2))
        run = tk.Frame(rcard, bg=C["panel"])
        run.pack(fill="x", padx=14, pady=8)
        mode_row = tk.Frame(run, bg=C["panel"])
        mode_row.pack(fill="x")
        self.quota_box = tk.Frame(mode_row, bg=C["panel"])
        self.quota_box.pack(side="left")
        tk.Label(self.quota_box, text="模式", bg=C["panel"], fg=C["sub"],
                 font=_font(9)).pack(side="left")
        self.mode_buttons: Dict[str, RoundChip] = {}
        for mode, title in (("auto", "额度优先"), ("web", "仅网页")):
            b = _chip(self.quota_box, title, lambda m=mode: self._set_mode(m),
                      selected=(self.mode_var.get() == mode))
            b.pack(side="left", padx=(4, 0))
            self.mode_buttons[mode] = b
        self.quota_status = tk.Label(self.quota_box, text="", bg=C["panel"], fg=C["sub"],
                                     font=_font(8))
        self.quota_status.pack(side="left", padx=(8, 4))
        self.key_btn = tk.Button(self.quota_box, text="配置密钥", command=self._config_key,
                                 bd=0, bg=C["panel"], fg=C["accent"], activebackground=C["hover"],
                                 font=_font(9), cursor="hand2")
        self.key_btn.pack(side="left", padx=(10, 0))


        range_actions = tk.Frame(run, bg=C["panel"])
        range_actions.pack(fill="x", pady=(6, 0))
        range_box = tk.Frame(range_actions, bg=C["panel"])
        self.range_box = range_box
        range_box.pack(side="left")
        tk.Label(range_box, text="跑榜", bg=C["panel"], fg=C["sub"], font=_font(9)).pack(side="left")
        self.start_spin = tk.Spinbox(range_box, from_=1, to=500, width=5, textvariable=self.start_var,
                                     bd=1, relief="solid", bg=C["panel2"], fg=C["text"],
                                     insertbackground=C["text"], font=_font(9), justify="center",
                                     state="normal", validate="none")
        self.start_spin.pack(side="left", padx=4)
        tk.Label(range_box, text="→", bg=C["panel"], fg=C["sub"], font=_font(9)).pack(side="left")
        self.end_spin = tk.Spinbox(range_box, from_=1, to=500, width=5, textvariable=self.end_var,
                                   bd=1, relief="solid", bg=C["panel2"], fg=C["text"],
                                   insertbackground=C["text"], font=_font(9), justify="center",
                                   state="normal", validate="none")
        self.end_spin.pack(side="left", padx=4)
        self.rank_scale = tk.Scale(
            range_box, from_=1, to=500, orient="horizontal", showvalue=False,
            length=190, bg=C["panel"], highlightthickness=0, troughcolor=C["panel2"],
            activebackground=C["accent"], command=self._on_scale)
        self.rank_scale.pack(side="left", padx=(10, 4))
        self.rank_scale.set(20)
        tk.Label(range_box, text="最多 500", bg=C["panel"], fg=C["sub"],
                 font=_font(8)).pack(side="left")
        tk.Frame(range_box, width=1, bg=C["line"]).pack(side="left", padx=(10, 8), fill="y", pady=3)
        self.page_mode_chk = tk.Checkbutton(
            range_box, text="按页跑", variable=self.page_mode_var, command=self._toggle_page_mode,
            bd=0, bg=C["panel"], activebackground=C["hover"], font=_font(9),
            fg=C["text"], cursor="hand2")
        self.page_mode_chk.pack(side="left")
        tk.Label(range_box, text="第", bg=C["panel"], fg=C["sub"],
                 font=_font(9)).pack(side="left", padx=(4, 0))
        self.page_start_spin = tk.Spinbox(
            range_box, from_=1, to=50, width=3, textvariable=self.page_start_var,
            bd=1, relief="solid", bg=C["panel2"], fg=C["text"],
            insertbackground=C["text"], font=_font(9), justify="center",
            validate="none")
        self.page_start_spin.pack(side="left", padx=4)
        tk.Label(range_box, text="→", bg=C["panel"], fg=C["sub"],
                 font=_font(9)).pack(side="left")
        self.page_end_spin = tk.Spinbox(
            range_box, from_=1, to=50, width=3, textvariable=self.page_end_var,
            bd=1, relief="solid", bg=C["panel2"], fg=C["text"],
            insertbackground=C["text"], font=_font(9), justify="center",
            validate="none")
        self.page_end_spin.pack(side="left", padx=4)
        tk.Label(range_box, text="页", bg=C["panel"], fg=C["sub"],
                 font=_font(8)).pack(side="left")
        self._toggle_page_mode()

        self.start_btn = tk.Button(range_actions, text="开始选品", command=self._start_pipeline,
                                   bd=0, bg=C["panel2"], fg="#ffffff", activebackground=C["accent2"],
                                   font=_font(10, "bold"), padx=18, pady=8, cursor="hand2")
        self.start_btn.pack(side="right", padx=(10, 0))
        self.select_all_btn = tk.Button(range_actions, text="全选", command=self._select_all,
                                        bd=0, bg=C["panel2"], fg=C["accent"],
                                        activebackground=C["hover"], font=_font(9),
                                        padx=12, pady=8, cursor="hand2")
        self.select_all_btn.pack(side="right", padx=4)
        self.pause_btn = tk.Button(range_actions, text="暂停", command=self._toggle_pause,
                                   bd=0, bg=C["hover"], fg=C["accent"], activebackground=C["panel2"],
                                   font=_font(9), padx=12, pady=8, cursor="hand2")
        self.pause_btn.pack(side="right", padx=4)
        self.stop_btn = tk.Button(range_actions, text="停止", command=self._stop_pipeline,
                                  bd=0, bg=C["panel2"], fg=C["err"], activebackground=C["danger_bg"],
                                  font=_font(9), padx=12, pady=8, cursor="hand2")
        self.stop_btn.pack(side="right", padx=4)

        # 体验工具条：任务预估、断点续跑、运行历史、跟品清单、平台体检、档位说明。
        ux_row = tk.Frame(run, bg=C["panel"])
        ux_row.pack(fill="x", pady=(6, 0))
        tk.Label(ux_row, textvariable=self.estimate_var, bg=C["panel"], fg=C["sub"],
                 font=_font(8)).pack(side="left")
        tk.Label(ux_row, text="  Ctrl+Enter 开始 · Ctrl+P 暂停 · Ctrl+Shift+S 停止",
                 bg=C["panel"], fg=C["sub"], font=_font(7)).pack(side="left", padx=(8, 0))
        for text, cmd in (
            ("档位说明", self._show_profile_help),
            ("平台体检", self._platform_health),
            ("跟品清单", self._show_watchlist),
            ("运行历史", self._show_run_history),
            ("继续上次", self._resume_last),
        ):
            b = tk.Button(ux_row, text=text, command=cmd, bd=0, bg=C["panel2"],
                          fg=C["sub"], activebackground=C["hover"], font=_font(8),
                          padx=8, pady=3, cursor="hand2")
            b.pack(side="right", padx=(4, 0))
            if text == "继续上次":
                self.resume_btn = b
        self._trace_estimate()

        # 进度
        prow = tk.Frame(self.page, bg=C["panel"])
        prow.pack(fill="x", padx=22, pady=(2, 2))
        self.progress = ttk.Progressbar(prow, mode="determinate", maximum=100,
                                        style="Tech.Horizontal.TProgressbar")
        self.progress.pack(side="left", fill="x", expand=True)
        tk.Label(prow, textvariable=self.progress_var, bg=C["panel"], fg=C["sub"],
                 font=_font(9), width=14).pack(side="left", padx=8)
        self.export_btn = tk.Button(prow, text="导出表格", command=self._export, bd=0,
                                    bg=C["panel"], fg=C["accent"], activebackground=C["hover"],
                                    font=_font(9), cursor="hand2")
        self.export_btn.pack(side="left", padx=4)
        self.open_btn = tk.Button(prow, text="输出目录", command=self._open_output, bd=0,
                                  bg=C["panel"], fg=C["accent"], activebackground=C["hover"],
                                  font=_font(9), cursor="hand2")
        self.open_btn.pack(side="left", padx=4)
        # 口径标注：平台/国家/榜单周期 + 最近采集时间，避免旧数据被当成新数据
        tk.Label(prow, textvariable=self.scope_var, bg=C["panel"], fg=C["sub"],
                 font=_font(8)).pack(side="right", padx=10)

    def _apply_table_style(self) -> None:
        """ttk 暗色主题：Treeview / 进度条 / 滚动条 / 输入框 / 下拉列表。

        单独一个方法是因为它纯配置、无依赖，跟列怎么排无关；
        以后换主题只改这里，不用碰表格装配。
        """
        style = ttk.Style(self)
        try:
            # Windows 默认 vista 主题会强制 Treeview 白底；clam 才能吃到暗色配置
            style.theme_use("clam")
            style.configure("Tech.Treeview", background=C["panel"], foreground=C["text"],
                            rowheight=52, fieldbackground=C["panel"], borderwidth=0,
                            font=_font(10))
            style.configure("Tech.Treeview.Heading", background=C["panel2"], foreground=C["text"],
                            font=_font(10, "bold"), relief="flat", padding=(8, 4))
            style.map("Tech.Treeview", background=[("selected", C["accent2"])],
                      foreground=[("selected", "#FFFFFF")])
            style.configure("Tech.Horizontal.TProgressbar", troughcolor=C["panel2"],
                            background=C["accent"], borderwidth=0, thickness=10)
            # 其他弹窗里的普通 Treeview 也跟随暗色，避免白底表格突然出现
            style.configure("Treeview", background=C["panel"], fieldbackground=C["panel"],
                            foreground=C["text"], borderwidth=0)
            style.configure("Treeview.Heading", background=C["panel2"],
                            foreground=C["text"], relief="flat")
            style.map("Treeview", background=[("selected", C["accent2"])],
                      foreground=[("selected", "#FFFFFF")])
            # 滚动条也走暗玻璃，避免 clam 默认浅灰条破坏整体
            for orient in ("Vertical", "Horizontal"):
                style.configure(f"{orient}.TScrollbar", background=C["panel2"],
                                troughcolor=C["bg"], bordercolor=C["bg"],
                                arrowcolor=C["sub"], relief="flat")
                style.map(f"{orient}.TScrollbar",
                          background=[("active", C["accent2"]), ("!disabled", C["panel2"])],
                          arrowcolor=[("active", C["text"])])
            # 输入框/下拉：clam 默认是浅灰白底，在深色页上像贴了张白纸，统一压成深色
            style.configure("TEntry", fieldbackground=C["panel2"], foreground=C["text"],
                            insertcolor=C["text"], bordercolor=C["line"],
                            lightcolor=C["line"], darkcolor=C["line"], borderwidth=1,
                            relief="flat", padding=(6, 4))
            style.map("TEntry", fieldbackground=[("disabled", C["bg"])],
                      foreground=[("disabled", C["sub"])])
            style.configure("TCombobox", fieldbackground=C["panel2"], background=C["panel2"],
                            foreground=C["text"], arrowcolor=C["accent"],
                            bordercolor=C["line"], lightcolor=C["line"], darkcolor=C["line"],
                            selectbackground=C["accent2"], selectforeground="#FFFFFF",
                            padding=(6, 4))
            style.map("TCombobox",
                      fieldbackground=[("readonly", C["panel2"]), ("disabled", C["bg"])],
                      foreground=[("readonly", C["text"]), ("disabled", C["sub"])],
                      background=[("active", C["hover"]), ("readonly", C["panel2"])],
                      arrowcolor=[("active", C["accent"])])
            try:
                # 下拉展开的列表是 Listbox（tcl 层面），单独给它上色，否则一拉就白一片
                self.tk.eval(f"option add *TCombobox*Listbox.background {C['panel2']}")
                self.tk.eval(f"option add *TCombobox*Listbox.foreground {C['text']}")
                self.tk.eval(f"option add *TCombobox*Listbox.selectBackground {C['accent2']}")
                self.tk.eval(f"option add *TCombobox*Listbox.selectForeground #FFFFFF")
            except Exception:
                pass
        except Exception:
            pass

    def _build_results_tree(self) -> tk.Frame:
        """结果表 + 结果闭环工具条 + 列定义与 ttk 暗色样式。

        返回底部容器 `bottom`，供日志区接着往右挂（pack 顺序不能反）。
        """
        # 结果与日志
        bottom = tk.Frame(self.page, bg=C["panel"])
        bottom.pack(fill="both", expand=True, padx=22, pady=(4, 14))
        left = tk.Frame(bottom, bg=C["line"], padx=1, pady=1)
        left.pack(side="left", fill="both", expand=True)
        table = tk.Frame(left, bg=C["panel"])
        table.pack(fill="both", expand=True)
        # 结果工具条：空结果提示 + 关键字过滤，长榜单不用一直往下翻
        table_head = tk.Frame(table, bg=C["panel"])
        table_head.pack(fill="x", padx=10, pady=(7, 5))
        tk.Label(table_head, text="结果", bg=C["panel"], fg=C["text"],
                 font=_font(10, "bold")).pack(side="left")
        self.search_var = tk.StringVar(value="")
        self.search_var.trace_add("write", lambda *_: self._schedule_refresh_tree())
        self.search_entry = tk.Entry(table_head, textvariable=self.search_var,
                                     bg=C["panel2"], fg=C["text"], relief="flat",
                                     insertbackground="#101828", font=_font(9),
                                     highlightthickness=1, highlightbackground=C["line"],
                                     highlightcolor=C["metal"], width=24)
        self.search_entry.pack(side="left", padx=(10, 6), ipady=4)
        tk.Label(table_head, text="商品名 / 店铺 / 类目 / 建议", bg=C["panel"], fg=C["sub"],
                 font=_font(8)).pack(side="left")
        self.only_actionable_var = tk.BooleanVar(value=False)
        self.only_actionable_var.trace_add("write", lambda *_: self._schedule_refresh_tree())
        self.only_actionable_chk = tk.Checkbutton(
            table_head, text="只看建议跟/小量试", variable=self.only_actionable_var,
            bd=0, bg=C["panel"], activebackground=C["hover"], fg=C["sub"],
            selectcolor=C["panel2"], font=_font(8), cursor="hand2")
        self.only_actionable_chk.pack(side="left", padx=(10, 0))
        self.result_count = tk.Label(table_head, text="0 条", bg=C["panel"], fg=C["sub"],
                                     font=_font(9))
        self.result_count.pack(side="right")
        tk.Button(table_head, text="批量操作", command=self._batch_menu,
                  bg=C["panel"], fg=C["accent"], activebackground=C["hover"], bd=0,
                  font=_font(8), cursor="hand2").pack(side="right", padx=(0, 10))
        self.load_last_btn = tk.Button(
            table_head, text="载入上次总表", command=self._load_latest,
            bg=C["panel"], fg=C["accent"], activebackground=C["hover"], bd=0,
            font=_font(8), cursor="hand2")
        self.load_last_btn.pack(side="right", padx=(0, 2))
        self.expand_btn = tk.Button(
            table_head, text="展开窗口", command=self._toggle_geometry,
            bg=C["panel"], fg=C["accent"], activebackground=C["hover"], bd=0,
            font=_font(7), cursor="hand2")
        self.expand_btn.pack(side="right", padx=8)
        # 结果闭环工具条：回填真实出单/利润 → 看台账 → 校准 AI 分。
        loop = tk.Frame(table, bg=C["panel2"])
        loop.pack(fill="x", padx=10, pady=(0, 6))
        tk.Label(loop, text="结果闭环", bg=C["panel2"], fg=C["sub"],
                 font=_font(8, "bold")).pack(side="left", padx=(6, 4), pady=4)
        for text, cmd, hint in (
            ("结果回填", self._show_outcome_dialog, "把真实销量/利润记到本机结果表"),
            ("结果台账", self._show_outcomes, "查看并导出全部真实结果"),
            ("AI校准", self._run_calibration, "用结果训练小模型，重新校准 AI 分"),
        ):
            b = tk.Button(loop, text=text, command=cmd, bd=0, bg=C["panel"],
                          fg=C["accent"], activebackground=C["hover"], font=_font(8),
                          padx=8, pady=3, cursor="hand2")
            b.pack(side="left", padx=(0, 4))
            try:
                b.bind("<Enter>", lambda _e, h=hint: self.calib_var.set(h))
                b.bind("<Leave>", lambda _e: self._refresh_calibration_label())
            except Exception:
                pass
        tk.Label(loop, textvariable=self.calib_var, bg=C["panel2"], fg=C["sub"],
                 font=_font(8)).pack(side="left", padx=(6, 0))
        self._apply_table_style()
        cols = ("rank", "title", "link", "search", "gmv", "sold", "pop", "creators", "logistics",
                "price", "shipping", "commission", "sales", "delta",
                "ai", "advice", "state", "action")
        # 结果表放一个独立的可滚动容器，列多时还能横向拖，不会被右侧裁掉。
        tree_wrap = tk.Frame(table, bg=C["panel"])
        tree_wrap.pack(fill="both", expand=True)
        tree_wrap.rowconfigure(0, weight=1)
        tree_wrap.columnconfigure(0, weight=1)
        self.tree = VirtualTable(tree_wrap, columns=cols, show="tree headings", height=10,
                                 style="Tech.Treeview", selectmode="extended")
        self.tree.heading("#0", text="主图")
        # 主图表头：40→44 缩略图 + 层级缩进 + 两侧留白，66 太窄会把图裁掉
        self.tree.column("#0", width=80, minwidth=80, anchor="center", stretch=False)
        self._col_titles = {
            "rank": "排名", "title": "商品标题", "link": "FastMoss链接", "search": "以图搜款",
            "gmv": "总GMV", "sold": "总销量", "pop": "热度",
            "creators": "达人", "logistics": "物流",
            "price": "售价", "shipping": "运费", "commission": "佣金",
            "sales": "7天销量", "delta": "增量",
            "ai": "AI分", "advice": "建议", "state": "状态", "action": "删除",
        }
        # 表头按字体实测宽度兜底：固定 48/50/48 宽装不下「排名」「达人」「AI分」，
        # 会被裁成半个字，视觉上像几个表头挤在一起。列宽 = max(业务基准, 表头像素宽 + 内边距)。
        self._head_font = _font(10, "bold")
        self._cell_font = _font(10)
        self._col_widths: Dict[str, int] = {}
        for key, width, anchor in (
            ("rank", 56, "center"),
            ("title", 200, "w"),
            ("link", 130, "center"),
            ("search", 82, "center"),
            ("gmv", 84, "e"),
            ("sold", 72, "e"),
            ("pop", 56, "center"),
            ("creators", 58, "center"),
            ("logistics", 72, "center"),
            ("price", 96, "e"),
            ("shipping", 62, "e"),
            ("commission", 64, "e"),
            ("sales", 80, "e"),
            ("delta", 58, "e"),
            ("ai", 58, "center"),
            ("advice", 60, "center"),
            ("state", 112, "center"),
            ("action", 58, "center"),
        ):
            head_w = self._head_font.measure(self._col_titles[key]) + 18
            col_w = max(width, head_w)
            self._col_widths[key] = col_w
            self.tree.heading(key, text=self._col_titles[key])
            # 不吃剩余宽度：列固定靠左，售价/AI/建议/状态不会再被标题挤到右边。
            self.tree.column(key, width=col_w, minwidth=col_w, anchor=anchor, stretch=False)
        # 默认只显示 9 列（+主图）：一帧重绘从 168ms 降到 100ms 量级，
        # 滚动和刷表的顿挫直接减半；其余列表头右键勾回来，选择会记住。
        _column_picker(self.tree, self._col_titles,
                       ("rank", "title", "link", "price", "commission",
                        "sales", "ai", "advice", "state"),
                       "selection_tree")
        self._sort_state = {"col": "", "desc": True}
        self.tree.bind("<Button-1>", self._on_tree_click)
        self._thumbs = {}
        # 缩略图最多 4 个线程，避免 500 行同时开 500 个线程 + 500 个图片请求。
        try:
            from concurrent.futures import ThreadPoolExecutor
            self._thumb_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="xy-thumb")
        except Exception:
            self._thumb_pool = None
        # 缩略图队列：工作线程只产图，主线程定时挂图（Tk 的 after/PhotoImage 不能跨线程）
        self._thumb_q: "queue.Queue" = queue.Queue()
        self._thumb_job = None
        if not hasattr(self, "_thumb_placeholder"):
            self._build_placeholder(self.tree)
        self._pump_thumbs()
        self.tree.tag_configure("A", background="#effbf5")
        self.tree.tag_configure("B", background="#f2f7ff")
        self.tree.tag_configure("C", background="#fffaf0")
        self.tree.tag_configure("D", background="#fff3f5")
        # 斑马纹叠加：建议等级底色 + 偶数行浅底，长表扫读不串行。
        for _t in ("A", "B", "C", "D"):
            self.tree.tag_configure(f"{_t}-even", background=C["panel2"])
        yscroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        xscroll = ttk.Scrollbar(tree_wrap, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        self._bind_scroll_idle(yscroll, "results")
        self.tree.bind("<Double-1>", self._open_row)
        self.tree.bind("<Button-3>", self._on_tree_menu)
        self._bind_scroll_idle(self.tree, "results")
        self.empty_label = tk.Label(
            table, text="还没有数据", bg=C["panel"], fg=C["sub"],
            font=_font(10), justify="center")
        self.empty_label.place(relx=0.5, rely=0.56, anchor="center")
        self._update_empty()
        return bottom

    def _build_log_panel(self, bottom: tk.Frame) -> None:
        """右下运行日志：只读 Text + 自己接管的滚轮。"""
        right = tk.Frame(bottom, bg=C["line"], padx=1, pady=1, width=330)
        right.pack(side="right", fill="both", padx=(8, 0))
        right.pack_propagate(False)
        logf = tk.Frame(right, bg=C["panel"])
        logf.pack(fill="both", expand=True)
        tk.Label(logf, text="运行日志", bg=C["panel"], fg=C["text"],
                 font=_font(10, "bold")).pack(anchor="w", padx=10, pady=(8, 2))
        self.log_text = tk.Text(logf, bg=C["panel"], fg=C["sub"], bd=0,
                                font=("Consolas", 9), wrap="word", height=12)
        ls = ttk.Scrollbar(logf, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(
            yscrollcommand=lambda *a: (ls.set(*a), self._sync_log_follow()),
            state="disabled")
        smooth.bind_scrollbar(self.log_text, ls)
        self.log_text.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=(0, 8))
        ls.pack(side="right", fill="y", pady=(0, 8), padx=(0, 6))
        self.log_text.tag_configure("warn", foreground="#b07300")
        self.log_text.tag_configure("error", foreground="#c23345")
        self.log_text.tag_configure("ok", foreground="#0f8a5f")
        # 只读 Text（state=disabled）不会响应滚轮，自己接管
        for seq, d in (("<MouseWheel>", 0), ("<Button-4>", -1), ("<Button-5>", 1)):
            self.log_text.bind(seq, lambda e, dd=d: self._wheel_text(self.log_text, e, dd))

    # ------------------------------------------------------------ 选品体验增强
    def _trace_estimate(self) -> None:
        for var in (self.start_var, self.end_var, self.page_start_var,
                    self.page_end_var, self.page_mode_var):
            try:
                var.trace_add("write", lambda *_: self._update_estimate())
            except Exception:
                pass
        self._update_estimate()

    def _update_estimate(self) -> None:
        try:
            page_mode = bool(self.page_mode_var.get())
            if page_mode:
                first = max(1, int(float(self.page_start_var.get() or 1)))
                last = max(first, int(float(self.page_end_var.get() or first)))
                rows = (last - first + 1) * 10
                scope = f"第 {first}–{last} 页"
            else:
                first = max(1, min(500, int(float(self.start_var.get() or 1))))
                last = max(first, min(500, int(float(self.end_var.get() or first))))
                rows = last - first + 1
                scope = f"第 {first}–{last} 名"
            per_row = 5.0 if self.current_platform == "zhenghe" else 3.2
            seconds = int(rows * per_row + 12)
            if seconds < 90:
                eta = f"约 {seconds} 秒"
            else:
                eta = f"约 {max(1, seconds // 60)} 分钟"
            detail = "详情逐条" if self.mode_var.get() == "web" or self.current_platform == "zhenghe" else "API/网页"
            self.estimate_var.set(f"任务预估：{scope} · {rows} 条 · {eta} · {detail}")
        except Exception:
            self.estimate_var.set("任务预估：按当前范围计算")

    def _refresh_unified_status(self) -> None:
        try:
            browser_txt = "浏览器开" if browser().running() else "浏览器关"
            mode = "仅网页" if self.mode_var.get() == "web" else "额度优先"
            name = selection_data.PLATFORMS.get(self.current_platform, {}).get("name", "FastMoss")
            self.unified_var.set(f"{name} · {mode} · {browser_txt} · {self.auth_var.get()}")
        except Exception:
            pass

    def _platform_home(self) -> str:
        """当前平台的首页地址：登录态探测与冷启动都从这里进站。"""
        key = str(getattr(self, "current_platform", "") or "fastmoss")
        try:
            from .selection_pipeline import FASTMOSS_BASE, FEIGUA_BASE, ZHENGHE_BASE
            return {
                "fastmoss": FASTMOSS_BASE + "/zh",
                "zhenghe": ZHENGHE_BASE + "/product/sales",
                "feigua": FEIGUA_BASE + "/home/Product",
            }.get(key, FASTMOSS_BASE + "/zh")
        except Exception as e:
            swallow.note("selection_ui:_platform_home", e)
            return "https://www.fastmoss.com/zh"

    def _probe_auth(self) -> str:
        try:
            b = browser()
            if not b.running():
                return "浏览器未开"
            st = b.call("state", {}, timeout=4, auto_start=False) or {}
            win = st.get("window") or {}
            url = str(win.get("url") or "")
            if self.current_platform == "fastmoss":
                low = url.lower()
                # SSO 登录页也在 fastmoss.com 域名下，不能当成“已登录”
                if "sso" in low or "/login" in low or "signin" in low or "passport" in low:
                    return "FastMoss 登录中"
                if win.get("guest"):
                    return "FastMoss 游客"
                if "fastmoss.com" in low:
                    return "FastMoss 已登录"
                return "FastMoss 未打开"
            text = ""
            # 页面还在加载时 body 只有骨架，「注册 / 登录」常是未替换的模板占位：
            # 这时判未登录会白走一轮 60 秒登录流程（还去点不存在的登录入口）。
            # 先等正文出来（最多约 3.6 秒），再判。
            for _ in range(3):
                try:
                    text = (b.call("text", {"selector": "body", "limit": 3000},
                                   timeout=5, auto_start=False).get("text") or "")
                except Exception:
                    text = ""
                if len(text) >= 200:
                    break
                time.sleep(1.2)
            if self.current_platform == "feigua":
                if "feigua.cn" not in url:
                    return "飞瓜 未打开"
                if "注册 / 登录" in text or "注册/登录" in text or "请先登录" in text or "开通会员" in text:
                    return "飞瓜 未登录"
                return "飞瓜 已登录"
            if "个人版" in text:
                # 登录后页头一定有「个人版」，比「注册 / 登录」字样可靠
                return "郑和 已登录" if "zhenghedata" in url else "郑和 未打开"
            if "注册 / 登录" in text or "注册/登录" in text:
                return "郑和 未登录"
            return "郑和 已登录" if "zhenghedata" in url else "郑和 未打开"
        except Exception:
            return "检测失败"

    def _refresh_auth_async(self) -> None:
        # 已有一次探测在途就跳过：多次排队并发抢内置浏览器只会徒增占用
        if getattr(self, "_auth_probing", False):
            return
        self._auth_probing = True

        def work() -> None:
            try:
                result = self._probe_auth()
            except Exception:
                result = "检测失败"

            def apply() -> None:
                self._auth_probing = False
                try:
                    self.auth_var.set("登录：" + result)
                    self._refresh_unified_status()
                except Exception:
                    pass
            try:
                self.after(0, apply)
            except Exception:
                self._auth_probing = False

        threading.Thread(target=work, name="auth-probe", daemon=True).start()

    def _open_login_page(self) -> None:
        """打开登录：自动点开平台的登录面板（二维码 / 手机号），而不是只丢一个首页。"""
        if self._login_flowing:
            self._focus_login()
            return
        platform = self.current_platform
        self._login_flowing = True
        self.status_var.set("打开登录页…")
        self.log("正在打开登录页并自动点开登录入口…")

        def work() -> None:
            info = auto_login.present_login(
                platform, log=lambda m: self._ui_post(lambda m=m: self.log(m)))
            self._ui_post(lambda: self._after_open_login(info))

        threading.Thread(target=work, name="login-open", daemon=True).start()

    def _after_open_login(self, info: Dict[str, Any]) -> None:
        self._login_flowing = False
        self._focus_login()
        stage = info.get("stage")
        if stage == "panel":
            self.log("登录面板已在前台：直接扫码或输手机号收验证码即可。", "ok")
        elif stage in ("clicked", "manual"):
            self.log("登录页已打开，请点一下登录按钮完成扫码/验证码。", "warn")
        else:
            messagebox.showwarning("登录页打开失败", str(info.get("message") or "未知错误"), parent=self)
        self.after(1200, self._refresh_auth_async)

    def _is_logged(self) -> bool:
        """快探一次登录态。探不到就放行，避免因为探测抖动卡住用户。"""
        try:
            st = self._probe_auth()
        except Exception:
            return True
        return "已登录" in st

    def _auto_login_then_run(self, cfg: Dict[str, Any]) -> None:
        """没登录：打开登录页 → 自动点开登录面板 → 等用户扫码/验证码 → 自动开跑。"""
        platform = self.current_platform
        name = str(self.meta.get("name") or platform)
        self._pending_cfg = dict(cfg)
        self._login_flowing = True
        self.status_var.set(f"等待{name}登录")
        self.log(f"检测到{name}还没登录：自动打开登录页，把登录面板摆到前台。", "warn")
        self.log("请在弹出的内置浏览器里扫码，或输入手机号收验证码；登录成功后会自动开始，不用再点。")
        self._web_log(f"等待{name}登录：正在打开登录页，登录后自动开跑（不用再点开始）。", "warn")

        def check() -> bool:
            try:
                return "已登录" in self._probe_auth()
            except Exception:
                return False

        def work() -> None:
            res = auto_login.ensure_login(
                platform, check,
                log=lambda m: self._ui_post(lambda m=m: self._log_both(m)),
                timeout=240.0,
                on_present=lambda info: self._ui_post(self._focus_login),
                on_wait=lambda sec: self._ui_post(
                    lambda sec=sec: self.status_var.set(f"等待登录 {int(sec)}s · 扫码/验证码后自动开始")),
            )
            self._ui_post(lambda: self._after_login(res))

        threading.Thread(target=work, name="login-ensure", daemon=True).start()

    def _web_log(self, text: str, level: str = "info") -> None:
        """把一行日志推到网页层的日志面板（网页是唯一界面，原生日志用户看不到）。"""
        try:
            from . import web_actions
            web_actions._forward(self, {"type": "log", "level": level, "text": str(text or "")})
        except Exception:
            pass

    def _log_both(self, text: str, level: str = "info") -> None:
        self.log(text, level)
        self._web_log(text, level)

    def _focus_login(self) -> None:
        """把内置浏览器和本窗口都提到最前，让登录面板就在眼前。"""
        try:
            browser().show()
        except Exception:
            pass
        try:
            self.lift()
            self.attributes("-topmost", True)
            self.after(1500, lambda: self.attributes("-topmost", False))
        except Exception:
            pass

    def _raise_main_window(self) -> None:
        """仅把主窗口提到最前（不拉浏览器）：用于非登录类错误提醒。"""
        try:
            self.lift()
            self.attributes("-topmost", True)
            self.after(1500, lambda: self.attributes("-topmost", False))
        except Exception:
            pass

    def _after_login(self, res: Dict[str, Any]) -> None:
        self._login_flowing = False
        cfg = self._pending_cfg or {}
        self._pending_cfg = None
        self.after(600, self._refresh_auth_async)
        if res.get("logged"):
            self.log("登录检测通过，自动开始采集。", "ok")
            self.status_var.set("就绪")
            if cfg:
                self._launch_pipeline(cfg)
            return
        self.status_var.set("未登录 · 已暂停")
        if not cfg:
            return
        # 网页界面上弹不出原生对话框（主窗是隐藏的），等登录超时就按"先采公开榜单"继续，
        # 只在页面日志里说清楚少了什么，用户想补登录随时点开始即可。
        self._log_both("没等到登录：先用公开榜单行继续跑，详情/主图可能缺；登录好后再点开始可补全。", "warn")
        self._launch_pipeline(cfg)

    # ------------------------------------------------------------ 蜂群鼠标
    def _ui_post(self, fn) -> None:
        """后台线程把要做的事投到主线程队列。"""
        try:
            self._ui_q.put(fn)
        except Exception:
            pass
        # 一有活就把心跳恢复成快档（下面空转时会自动退避到 480ms）
        self._ui_q_idle = 0

    def _drain_ui_q(self) -> None:
        did = 0
        try:
            for _ in range(40):
                fn = self._ui_q.get_nowait()
                did += 1
                try:
                    fn()
                except Exception:
                    pass
        except queue.Empty:
            pass
        except Exception:
            pass
        finally:
            if getattr(self, "_ui_q_alive", False):
                # 空闲退避：空转一次翻一倍，封顶 480ms；有活立刻回 60ms。省唤醒、省电、省 CPU
                n = 0 if did else min(3, getattr(self, "_ui_q_idle", 0) + 1)
                self._ui_q_idle = n
                gap = min(480, 60 * (2 ** n))
                try:
                    self.after(gap, self._drain_ui_q)
                except Exception:
                    pass

    def _platform_health(self) -> None:
        auth = self._probe_auth()
        running = False
        try:
            running = browser().running()
        except Exception:
            pass
        key = fastmoss_api.status()
        try:
            import importlib.util
            playwright_ok = importlib.util.find_spec("playwright") is not None
        except Exception:
            playwright_ok = False
        lines = [
            f"平台：{self.meta.get('name')}",
            f"内置浏览器：{'已运行' if running else '未运行（首次开始会自动打开）'}",
            f"登录态：{auth}",
            f"FastMoss 接口：{'已配置 ' + str(key.get('masked') or '') if key.get('configured') else '未配置（网页模式不消耗额度）'}",
            f"Playwright：{'可用' if playwright_ok else '缺失（网页流水线可能无法启动）'}",
            f"持续更新库：{selection_store.DB_PATH}",
        ]
        ok = running and auth not in ("检测失败", "浏览器未开") and playwright_ok
        if not ok:
            lines.append("\n建议：先点“打开登录”完成平台登录，再跑流水线；接口密钥只在额度模式需要。")
        messagebox.showinfo("平台体检", "\n".join(lines), parent=self)

    def _show_profile_help(self) -> None:
        try:
            cfg = load_config()
            active = str(cfg.get("active_profile") or "A")
            profile = (cfg.get("model_profiles") or {}).get(active) or {}
            model = str(profile.get("model") or cfg.get("model") or "未配置")
            base = str(profile.get("base_url") or "")
        except Exception as exc:
            active, model, base = "未知", f"读取失败：{exc}", ""
        messagebox.showinfo(
            "模型档位说明",
            f"当前档位：{active}\n模型：{model}\n"
            + (f"接口：{base}\n" if base else "")
            + "\nA 档：本机优先，响应快、适合日常选品打分。\n"
              "B 档：备用端点，A 档不可用时切换。\n"
              "云端：长文本分析/复杂判断，速度慢但上下文更强。\n"
              "选品流水线的 AI 分只做规则打分，不会因档位不同而改变数据口径。",
            parent=self)

    def _show_onboarding_once(self) -> None:
        try:
            flag = selection_store.DB_PATH.parent / "onboarded.flag"
            if flag.exists():
                return
            flag.parent.mkdir(parents=True, exist_ok=True)
            flag.write_text(str(int(time.time())), encoding="utf-8")
        except Exception:
            pass
        messagebox.showinfo(
            "第一次用半自动选品",
            "三步跑起来：\n"
              "1. 选平台、国家/地区、榜单和类目；FastMoss 可先保持“仅网页”，不消耗额度。\n"
              "2. 选名次范围（例如 1–20）或勾“按页跑”，右侧会显示任务预估和预计耗时。\n"
              "3. 点“开始选品”。中途停止会自动留下断点，下次点“继续上次”从下一条接着跑。\n"
              "4. 出单后回到结果表，选商品点“结果回填”，累计 20 条后点“AI校准”。\n\n"
              "结果表支持 Ctrl/Shift 多选、右键诊断/趋势/看大图/结果回填/加跟品清单。",
            parent=self)

    def _show_run_history(self) -> None:
        rows = selection_store.list_runs(limit=40)
        win = tk.Toplevel(self)
        win.title("运行历史 · 最近 40 次")
        win.geometry("820x460")
        win.configure(bg=C["bg"])
        head = tk.Frame(win, bg=C["bg"])
        head.pack(fill="x", padx=14, pady=(10, 4))
        tk.Label(head, text="每次流水线都记一条；异常/停止会保留断点，可点“继续上次”。",
                 bg=C["bg"], fg=C["sub"], font=_font(9)).pack(side="left")
        tk.Button(head, text="清理历史", command=lambda: self._clear_run_history(win),
                  bd=0, bg=C["panel2"], fg=C["err"], activebackground=C["hover"],
                  font=_font(9), padx=10, pady=3, cursor="hand2").pack(side="right")
        wrap = tk.Frame(win, bg=C["panel"])
        wrap.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        cols = ("time", "status", "platform", "scope", "done", "new", "msg")
        tree = ttk.Treeview(wrap, columns=cols, show="headings", height=12)
        for key, title, width in (
            ("time", "开始时间", 130), ("status", "状态", 80), ("platform", "平台", 80),
            ("scope", "范围", 150), ("done", "进度", 70), ("new", "新增/更新", 90),
            ("msg", "说明", 240),
        ):
            tree.heading(key, text=title)
            tree.column(key, width=width, anchor="w", stretch=(key == "msg"))
        ys = ttk.Scrollbar(wrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=ys.set)
        tree.pack(side="left", fill="both", expand=True)
        ys.pack(side="right", fill="y")
        status_cn = {"running": "运行中", "done": "完成", "failed": "失败",
                     "stopped": "已停止", "cancelled": "已停止"}
        for r in rows:
            p = r.get("params") or {}
            scope = (f"第 {p.get('start_page')}–{p.get('end_page')} 页"
                     if p.get("start_page") else f"第 {p.get('start_rank')}–{p.get('end_rank')} 名")
            tree.insert("", "end", values=(
                str(r.get("started_at") or "")[5:16],
                status_cn.get(str(r.get("status")), str(r.get("status") or "")),
                selection_data.PLATFORMS.get(str(r.get("platform")), {}).get("name", str(r.get("platform") or "")),
                scope, f"{r.get('done')}/{r.get('total')}",
                f"{r.get('new_count')} / {r.get('update_count')}",
                str(r.get("message") or "")[:80],
            ))
        if not rows:
            tree.insert("", "end", values=("还没有运行记录", "", "", "", "", "", ""))

    def _clear_run_history(self, win: Any = None) -> None:
        """清空本机运行历史与断点；商品库/跟品/回填结果保留。"""
        if not messagebox.askyesno(
                "清理运行历史",
                "将删除本机全部运行记录和断点，商品库、跟品清单、回填结果会保留。\n确认清理？",
                parent=self):
            return
        try:
            n = selection_store.clear_runs()
        except Exception as exc:
            messagebox.showerror("清理失败", str(exc), parent=self)
            return
        try:
            if win is not None:
                win.destroy()
        except Exception:
            pass
        messagebox.showinfo("已清理", f"已删除 {n} 条运行历史。", parent=self)
        self._show_run_history()

    def _show_watchlist(self) -> None:
        rows = selection_store.list_watch(limit=300)
        win = tk.Toplevel(self)
        win.title("跟品清单 · 持续观察")
        win.geometry("920x520")
        win.configure(bg=C["bg"])
        head = tk.Frame(win, bg=C["bg"])
        head.pack(fill="x", padx=14, pady=(10, 4))
        tk.Label(head, text=f"已加入 {len(rows)} 个商品；清单保存在本机，换版本不丢。",
                 bg=C["bg"], fg=C["sub"], font=_font(9)).pack(side="left")
        wrap = tk.Frame(win, bg=C["panel"])
        wrap.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        cols = ("title", "price", "margin", "sales", "advice", "note", "added")
        tree = ttk.Treeview(wrap, columns=cols, show="headings", height=14, selectmode="extended")
        for key, title, width in (
            ("title", "商品", 300), ("price", "售价", 80), ("margin", "估算净利率", 88),
            ("sales", "近7天销量", 90),
            ("advice", "建议", 80), ("note", "备注", 160), ("added", "加入时间", 130),
        ):
            tree.heading(key, text=title)
            tree.column(key, width=width, anchor="w", stretch=(key in ("title", "note")))
        ys = ttk.Scrollbar(wrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=ys.set)
        tree.pack(side="left", fill="both", expand=True)
        ys.pack(side="right", fill="y")
        data = {}
        _drain_job = {"id": None}
        def _cancel_watch():
            if _drain_job["id"] is not None:
                try:
                    win.after_cancel(_drain_job["id"])
                except Exception:
                    pass
                _drain_job["id"] = None
        def _drain_watch(start: int, batch: int = 60) -> None:
            end = min(len(rows), start + batch)
            for r in rows[start:end]:
                iid = tree.insert("", "end", values=(
                    str(r.get("title") or "")[:80],
                    self._fmt(r.get("售价下限")), self._margin_text(r.get("估算净利率")),
                    self._fmt(r.get("近7天销量")),
                    str(r.get("跟品建议") or ""), str(r.get("note") or ""),
                    str(r.get("added_at") or "")[:16],
                ))
                data[iid] = r
            if end < len(rows):
                # 与主表同理：批间必须 after(0)，给了间隔反而每批都重绘一屏。
                _drain_job["id"] = win.after(0, lambda: _drain_watch(end, batch))
            else:
                _drain_job["id"] = None
        win.bind("<Destroy>", lambda _e: _cancel_watch())
        _drain_watch(0)

        def export() -> None:
            if not data:
                return
            snapshot = list(data.values())

            def work() -> None:
                path = selection_data.OUTPUT_DIR / f"跟品清单_{time.strftime('%Y%m%d_%H%M%S')}.csv"
                path.parent.mkdir(parents=True, exist_ok=True)
                import csv
                keys = ("标题", "售价下限", "估算净利率", "近7天销量", "跟品建议", "商品链接", "备注")
                try:
                    with path.open("w", newline="", encoding="utf-8-sig") as f:
                        w = csv.DictWriter(f, fieldnames=keys)
                        w.writeheader()
                        for r in snapshot:
                            w.writerow({k: selection_data.csv_cell(r.get(k, "")) for k in keys})
                    def done() -> None:
                        if win.winfo_exists():
                            messagebox.showinfo("已导出", str(path), parent=win)
                    win.after(0, done)
                except Exception as exc:
                    def fail() -> None:
                        if win.winfo_exists():
                            messagebox.showerror("导出失败", str(exc), parent=win)
                    win.after(0, fail)
            threading.Thread(target=work, daemon=True, name="export-watch").start()

        def remove() -> None:
            sel = tree.selection()
            if not sel:
                return
            items = []
            for iid in sel:
                r = data.get(iid) or {}
                items.append((str(r.get("platform") or ""), str(r.get("product_key") or "")))

            def work() -> None:
                try:
                    selection_store.remove_watches(items)
                    def done() -> None:
                        if not win.winfo_exists():
                            return
                        for iid in sel:
                            if tree.exists(iid):
                                tree.delete(iid)
                            data.pop(iid, None)
                    win.after(0, done)
                except Exception as exc:
                    def fail() -> None:
                        if win.winfo_exists():
                            messagebox.showwarning("移出失败", str(exc), parent=win)
                    win.after(0, fail)
            threading.Thread(target=work, daemon=True, name="remove-watch").start()

        foot = tk.Frame(win, bg=C["bg"])
        foot.pack(fill="x", padx=14, pady=(0, 12))
        tk.Button(foot, text="导出 CSV", command=export, bg=C["panel2"], fg="#FFFFFF",
                  bd=0, font=_font(9), padx=14, pady=6).pack(side="left")
        tk.Button(foot, text="移出清单", command=remove, bg=C["panel"], fg=C["err"],
                  bd=1, relief="solid", font=_font(9), padx=14, pady=6).pack(side="left", padx=8)

    def _resume_path(self):
        return selection_store.DB_PATH.parent / "resume.json"

    def _save_resume(self, last_rank: int, done: int, total: int, force: bool = False) -> None:
        cfg = getattr(self, "_resume_cfg", None) or self.run_meta
        if not cfg or not self._active_run_id:
            return
        # 断点落盘限频：至少间隔 2s 或满 20 条才写一次，避免每条都同步写文件；
        # force 用于运行结束/停止时强制落终态。
        now_r = time.time()
        if not force:
            if (now_r - getattr(self, "_resume_last_ts", 0.0) < 2.0
                    and done - getattr(self, "_resume_last_done", -1) < 20):
                return
        self._resume_last_ts = now_r
        self._resume_last_done = done
        try:
            path = self._resume_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"cfg": cfg, "last_rank": int(last_rank or 0),
                       "done": int(done or 0), "total": int(total or 0),
                       "run_id": self._active_run_id, "saved_at": time.strftime("%Y-%m-%d %H:%M:%S")}
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass

    def _clear_resume(self) -> None:
        try:
            self._resume_path().unlink(missing_ok=True)
        except Exception:
            pass

    def _resume_last(self) -> None:
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("正在跑", "流水线还在运行，等它停止后再续跑。", parent=self)
            return
        try:
            data = json.loads(self._resume_path().read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if not data:
            messagebox.showinfo("没有断点", "还没有可续跑的断点；先跑一次并在中途停止。", parent=self)
            return
        cfg = data.get("cfg") or {}
        last_rank = int(data.get("last_rank") or 0)
        done = int(data.get("done") or 0)
        if not messagebox.askyesno(
                "继续上次",
                f"上次跑到第 {last_rank or '?'} 名，已完成 {done} 条。\n"
                "将从下一条继续，已采数据不会重复导出。继续吗？", parent=self):
            return
        try:
            self._apply_cfg(cfg)
            if cfg.get("start_page"):
                start_page = int(cfg.get("start_page") or 1) + max(0, done // 10)
                self.page_start_var.set(str(max(1, min(50, start_page))))
                self.page_end_var.set(str(cfg.get("end_page") or start_page))
                self.page_mode_var.set(True)
            else:
                self.start_var.set(str(min(500, max(1, last_rank + 1))))
                self.end_var.set(str(cfg.get("end_rank") or 500))
                self.page_mode_var.set(False)
            self._toggle_page_mode()
            self._update_estimate()
            self._start_pipeline()
        except Exception as exc:
            messagebox.showerror("续跑失败", str(exc), parent=self)

    def _apply_cfg(self, cfg: Dict[str, Any]) -> None:
        platform = str(cfg.get("platform") or "fastmoss")
        if platform not in selection_data.PLATFORMS:
            platform = "fastmoss"
        self._switch_platform(platform)
        for var, key in ((self.rank_var, "rank_type"), (self.country_var, "country"),
                         (self.category_var, "category1"), (self.subcategory_var, "category2"),
                         (self.subsubcategory_var, "category3"), (self.shop_type_var, "shop_type"),
                         (self.sub_rank_var, "sub_rank"),
                         (self.date_start_var, "date_start"), (self.date_end_var, "date_end")):
            val = str(cfg.get(key) or "")
            if val:
                var.set(val)
        self.mode_var.set(str(cfg.get("mode") or "web"))
        self._set_mode(self.mode_var.get())

    def _switch_platform(self, platform: str) -> None:
        changed = getattr(self, "current_platform", "") != platform
        self.current_platform = platform
        self.meta = selection_data.PLATFORMS[platform]
        if changed:
            self.rank_var.set(self.meta.get("rank_types", ["销量榜"])[0])
            self.period_var.set("日榜")
            self.country_var.set(self.meta.get("default_country") or self.meta["countries"][0][0])
            self.category_var.set("全部")
            self.subcategory_var.set("全部")
            self.subsubcategory_var.set("全部")
            self.shop_type_var.set("全部")
            self.sub_rank_var.set("全部")
        # 网页是唯一界面后，原生筛选控件（platform_buttons/filter_title/quick_box）
        # 在网页模式下不存在。以前直接 configure 会抛 AttributeError，外层吞掉后
        # current_platform 与 meta 脱节：网页选了郑和，后台仍去开 FastMoss。
        if not hasattr(self, "platform_buttons") or not hasattr(self, "quick_box"):
            self.log(f"已切换到 {self.meta['name']}（网页筛选）。")
            return
        for key, btn in self.platform_buttons.items():
            active = key == platform
            btn.configure(bg=C["accent2"] if active else C["panel2"],
                          fg="#FFFFFF" if active else C["sub"],
                          activebackground=C["accent2"] if active else "#EEF4FF")
        self.filter_title.configure(text=f"{self.meta['name']} 筛选")
        self.platform_hint.configure(text=self.meta.get("subtitle", ""))

        for w in self.quick_box.winfo_children():
            w.destroy()
        if platform == "fastmoss":
            quick = ("品类大盘", "商品搜索")
        elif platform == "feigua":
            quick = ("飞瓜官网",)
        else:
            quick = ("郑和官网",)
        base_map = {"fastmoss": "https://www.fastmoss.com",
                    "zhenghe": "https://zhenghedata.com",
                    "feigua": selection_data.FEIGUA_BASE}
        tk.Label(self.quick_box, text="快捷入口：", bg=C["panel"], fg=C["sub"],
                 font=_font(8)).pack(side="left")
        for name in quick:
            path = self.meta.get("rank_paths", {}).get(name) or "/"
            url = base_map[platform] + path
            tk.Button(self.quick_box, text=name, command=lambda u=url: self._open_url(u), bd=0,
                      bg=C["panel"], fg=C["accent"], activebackground=C["hover"],
                      font=_font(8), cursor="hand2").pack(side="left", padx=2)

        self._render_filters()
        self._refresh_quota()
        self._update_estimate()
        self._refresh_unified_status()
        if hasattr(self, "auth_var"):
            self.after(300, self._refresh_auth_async)
        if hasattr(self, "calib_var"):
            self._refresh_calibration_label()
        self.log(f"已切换到 {self.meta['name']}：榜单、国家、一级类目已换成该平台自己的按钮组。")
        if platform == "feigua":
            self.log("飞瓜抖音选品：榜单与成交渠道需在内置浏览器页面内点选；未登录时只采榜单行，详情/主图会跳过。", "warn")

    def _render_filters(self) -> None:
        for w in self.filter_body.winfo_children():
            w.destroy()
        ranks = self.meta.get("rank_types", [])
        self.rank_btns = _section(self.filter_body, "榜单", ranks, self.rank_var,
                                  self._pick_rank, columns=4, key="rank")
        sub_ranks = self.meta.get("sub_ranks") or []
        if sub_ranks:
            self.sub_rank_btns = _section(self.filter_body, "子榜单", sub_ranks,
                                          self.sub_rank_var, self._pick_sub_rank,
                                          columns=4, key="sub_rank")
            if self.current_platform == "feigua":
                tk.Label(self.filter_body,
                         text="成交渠道（直播/视频/商品卡）路由待会员态复测，当前按全量渠道采集。",
                         bg=C["panel"], fg=C["warn"], font=_font(8)).pack(anchor="w", padx=14)
        else:
            self.sub_rank_btns = {}
        if self.meta.get("rank_periods"):
            self.period_btns = _section(self.filter_body, "周期", self.meta["rank_periods"],
                                        self.period_var, self._pick_period, columns=4, key="period")
        else:
            self.period_btns = {}
        self.country_btns = _section(self.filter_body, "国家/地区",
                                     [x[0] for x in self.meta["countries"]],
                                     self.country_var, self._pick_country,
                                     columns=10, key="country")
        self.category_btns = _section(self.filter_body, "商品分类", self.meta["categories"],
                                      self.category_var, self._pick_category,
                                      columns=8, key="category")
        # 类目行旁挂「以图搜款」：点后用商品库第一条有主图的商品去 1688 图搜。
        search_box = tk.Frame(self.filter_body, bg=C["panel"])
        search_box.pack(fill="x", padx=14, pady=(2, 2))
        tk.Button(search_box, text="🖼 以图搜款", command=self._image_search_latest,
                  bd=0, bg=C["panel2"], fg=C["accent"], activebackground=C["hover"],
                  font=_font(9), padx=10, pady=4, cursor="hand2").pack(side="left")
        tk.Label(search_box, text="从本机商品库取最近一张主图，到 1688 图搜同款",
                 bg=C["panel"], fg=C["sub"], font=_font(8)).pack(side="left", padx=10)
        self.subcat_holder = tk.Frame(self.filter_body, bg=C["panel"])
        self.subcat_holder.pack(fill="x")
        self.subsubcat_holder = tk.Frame(self.filter_body, bg=C["panel"])
        self.subsubcat_holder.pack(fill="x")
        self._render_subcategories()
        if self.current_platform == "fastmoss":
            self.shop_btns = _section(self.filter_body, "店铺类型",
                                      self.meta.get("shop_types", ["全部"]),
                                      self.shop_type_var, self._pick_shop_type,
                                      columns=8, key="shop_type")
        else:
            self.shop_btns = {}
        if self.current_platform == "fastmoss":
            ad_box = tk.Frame(self.filter_body, bg=C["panel"])
            ad_box.pack(fill="x", padx=14, pady=(2, 4))
            tk.Checkbutton(
                ad_box, text="同时采投流分析（详情页多开一次投流页签，速度略慢）",
                variable=self.collect_ads_var, bg=C["panel"], fg=C["sub"],
                activebackground=C["hover"], activeforeground=C["text"],
                selectcolor=C["panel2"], bd=0, font=_font(9), cursor="hand2"
            ).pack(side="left")
            self.collect_ads_chk = ad_box.winfo_children()[-1]
        self._sync_chip_states()

    def _render_subcategories(self) -> None:
        if not hasattr(self, "subcat_holder"):
            return
        for w in self.subcat_holder.winfo_children():
            w.destroy()
        if hasattr(self, "subsubcat_holder"):
            for w in self.subsubcat_holder.winfo_children():
                w.destroy()
        self.subcat_btns = {}
        self.subsubcat_btns = {}
        self.subsubcategory_var.set("全部")
        subs = category_tree.children(self.current_platform, self.category_var.get())
        if not subs:
            return
        options = ["全部"] + subs
        self.subcategory_var.set("全部")
        self.subcat_btns = _section(self.subcat_holder, "二级类目", options,
                                    self.subcategory_var, self._pick_subcategory,
                                    columns=8, key="subcategory")
        self._render_subsubcategories()

    def _render_subsubcategories(self) -> None:
        if not hasattr(self, "subsubcat_holder"):
            return
        for w in self.subsubcat_holder.winfo_children():
            w.destroy()
        self.subsubcat_btns = {}
        level2 = self.subcategory_var.get()
        if level2 in ("", "全部"):
            return
        level3 = category_tree.children(self.current_platform,
                                        self.category_var.get(), level2)
        if not level3:
            return
        options = ["全部"] + level3
        self.subsubcategory_var.set("全部")
        self.subsubcat_btns = _section(self.subsubcat_holder, "三级类目", options,
                                       self.subsubcategory_var, self._pick_subsubcategory,
                                       columns=8, key="subsubcategory")

    def _pick_shop_type(self, value: str) -> None:
        self.shop_type_var.set(value)
        self._sync_chip_states()

    def _pick_sub_rank(self, value: str) -> None:
        self.sub_rank_var.set(value)
        self._sync_chip_states()

    def _sync_chip_states(self) -> None:
        groups = (
            (self.rank_btns, self.rank_var),
            (self.period_btns, self.period_var),
            (self.country_btns, self.country_var),
            (self.category_btns, self.category_var),
            (getattr(self, "subcat_btns", {}), self.subcategory_var),
            (getattr(self, "subsubcat_btns", {}), self.subsubcategory_var),
            (getattr(self, "shop_btns", {}), self.shop_type_var),
            (getattr(self, "sub_rank_btns", {}), self.sub_rank_var),
        )
        for btns, var in groups:
            for text, b in btns.items():
                b.configure(bg=C["accent2"] if text == var.get() else C["panel2"],
                            fg="#FFFFFF" if text == var.get() else C["sub"])

    def _pick_rank(self, value: str) -> None:
        self.rank_var.set(value)
        self._sync_chip_states()

    def _pick_period(self, value: str) -> None:
        self.period_var.set(value)
        self._sync_chip_states()

    def _pick_country(self, value: str) -> None:
        self.country_var.set(value)
        self._sync_chip_states()

    def _pick_category(self, value: str) -> None:
        self.category_var.set(value)
        self._sync_chip_states()
        self._render_subcategories()

    def _pick_subcategory(self, value: str) -> None:
        self.subcategory_var.set(value)
        self._sync_chip_states()
        self._render_subsubcategories()

    def _pick_subsubcategory(self, value: str) -> None:
        self.subsubcategory_var.set(value)
        self._sync_chip_states()

    def _set_mode(self, mode: str) -> None:
        if mode not in ("auto", "web"):
            mode = "auto"
        self.mode_var.set(mode)
        for key, btn in self.mode_buttons.items():
            active = key == mode
            btn.configure(bg=C["accent2"] if active else C["panel2"],
                          fg="#FFFFFF" if active else C["sub"])
        st = fastmoss_api.status()
        if mode == "web":
            self.quota_status.configure(text="仅网页 · 不消耗额度", fg=C["ok"])
        elif st.get("configured"):
            self.quota_status.configure(
                text="已配置 " + str(st.get("masked") or "") + " · 失败自动网页", fg=C["ok"])
        else:
            self.quota_status.configure(text="网页模式 · 不消耗额度", fg=C["ok"])

    def _refresh_quota(self) -> None:
        show = self.current_platform == "fastmoss"
        self.quota_box.pack_forget()
        if show:
            self.quota_box.pack(side="left")
            self._set_mode(self.mode_var.get())

    def _config_key(self) -> None:
        key = simpledialog.askstring(
            "FastMoss 接口密钥",
            "粘贴 FastMoss OpenAPI 的 client_secret。\n只保存在本机 runtime/fastmoss_api.json（Windows DPAPI 加密），不会写日志。",
            show="*", parent=self)
        if not key:
            return
        try:
            fastmoss_api.save_key(key.strip())
            self._refresh_quota()
            messagebox.showinfo("已保存", "FastMoss 接口密钥已保存到本机。", parent=self)
        except Exception as exc:
            app_log.error("保存 FastMoss 密钥", exc)
            messagebox.showerror("保存失败", str(exc), parent=self)

    def _toggle_page_mode(self) -> None:
        page_on = bool(self.page_mode_var.get())
        locked = bool(getattr(self, "_filters_locked", False))
        rank_state = "disabled" if (page_on or locked) else "normal"
        page_state = "normal" if (page_on and not locked) else "disabled"
        for widget in (self.start_spin, self.end_spin, self.rank_scale):
            widget.configure(state=rank_state)
        for widget in (self.page_start_spin, self.page_end_spin):
            widget.configure(state=page_state)

    def _set_filter_locked(self, locked: bool) -> None:
        self._filters_locked = locked
        state = "disabled" if locked else "normal"
        groups = [self.platform_buttons, self.rank_btns, self.period_btns,
                  self.country_btns, self.category_btns, self.mode_buttons]
        # 二级/三级类目、店铺类型以前漏锁，运行中还能改 UI，和已启动的 cfg 不一致。
        for name in ("subcat_btns", "subsubcat_btns", "shop_btns", "sub_rank_btns"):
            groups.append(getattr(self, name, {}) or {})
        for group in groups:
            for btn in group.values():
                try:
                    btn.configure(state=state)
                except Exception:
                    pass
        widgets = [self.start_spin, self.end_spin, self.page_start_spin, self.page_end_spin,
                   self.page_mode_chk, self.rank_scale, self.key_btn,
                   getattr(self, "collect_ads_chk", None)]
        for widget in widgets:
            if widget is None:
                continue
            try:
                widget.configure(state=state)
            except Exception:
                pass
        if not locked:
            self._toggle_page_mode()

    # ------------------------------------------------------------ 运行控制
    def _on_scale(self, value: str) -> None:
        try:
            self.end_var.set(str(int(float(value))))
        except Exception:
            pass

    def _validate(self) -> Optional[Dict[str, Any]]:
        page_start_text = self.page_start_var.get().strip()
        page_end_text = self.page_end_var.get().strip()
        page_start = page_end = 0
        page_mode = bool(self.page_mode_var.get())
        if page_mode:
            if not page_start_text:
                messagebox.showwarning("页码不对", "按页跑至少要填起始页，例如 2。", parent=self)
                return None
            try:
                page_start = int(float(page_start_text))
                page_end = int(float(page_end_text)) if page_end_text else 50
            except Exception:
                messagebox.showwarning("页码不对", "页码请填数字。", parent=self)
                return None
            if not (1 <= page_start <= 50 and 1 <= page_end <= 50):
                messagebox.showwarning("页码不对", "页码请填 1–50 的数字。", parent=self)
                return None
            if page_end < page_start:
                messagebox.showwarning("页码不对", "结束页必须大于或等于起始页。", parent=self)
                return None
            start, end = 1, 500
            self.log(f"按页跑：第 {page_start}–{page_end} 页；直接从这一页开始，不翻前面，本次只走网页。")
        else:
            try:
                start = max(1, min(500, int(float(self.start_var.get()))))
                end = max(1, min(500, int(float(self.end_var.get()))))
            except Exception:
                messagebox.showwarning("名次不对", "起点和终点请填 1–500 的数字。", parent=self)
                return None
            if end < start:
                messagebox.showwarning("名次不对", "终点必须大于或等于起点。", parent=self)
                return None
        if self.current_platform == "zhenghe":
            text = ""
            try:
                b = browser()
                # 只读已打开的浏览器；用户还没点开始，不能因为预检查把浏览器拉起来。
                if b.running():
                    r = b.call("text", {"selector": "body", "limit": 3000},
                               timeout=20, auto_start=False)
                    text = r.get("text") or ""
            except Exception:
                text = ""
            if "注册 / 登录" in text or "注册/登录" in text:
                if not messagebox.askyesno(
                        "郑和未登录",
                        "当前郑和账号未登录。\n\n榜单行仍能采到销量/销售额/佣金/达人，"
                        "但点标题进详情会被登录墙拦住。\n\n继续跑榜单行数据吗？",
                        parent=self):
                    return None
        if not page_mode and self.mode_var.get() == "auto" and self.current_platform == "fastmoss" and not fastmoss_api.status().get("configured"):
            self.log("未配置 FastMoss 接口密钥：本次直接走网页流水线，不消耗额度。", "warn")
        return {
            "platform": self.current_platform,
            "rank_type": self.rank_var.get(),
            "period": self.period_var.get() if self.current_platform == "zhenghe" else "",
            "country": self.country_var.get(),
            "category": next((v for v in (self.subsubcategory_var.get(),
                                          self.subcategory_var.get())
                              if v not in ("", "全部")),
                             self.category_var.get()),
            "category1": self.category_var.get(),
            "category2": self.subcategory_var.get(),
            "category3": self.subsubcategory_var.get(),
            "shop_type": self.shop_type_var.get() if self.current_platform == "fastmoss" else "全部",
            "sub_rank": self.sub_rank_var.get() if self.current_platform == "feigua" else "全部",
            "start_rank": start,
            "end_rank": end,
            "start_page": page_start,
            "end_page": page_end,
            "use_api": bool(not page_mode
                            and self.mode_var.get() == "auto"
                            and self.current_platform == "fastmoss"
                            and fastmoss_api.status().get("configured")),
            "mode": self.mode_var.get(),
            "date_start": self.date_start_var.get().strip(),
            "date_end": self.date_end_var.get().strip(),
            "collect_ads": bool(self.collect_ads_var.get()),
            "interval": 0.9,
        }

    def _start_pipeline(self) -> None:
        # 网页是唯一界面：这里的提示一律写到页面日志，不再弹 messagebox 卡住主线程。
        if self.worker and self.worker.is_alive():
            self._log_both("流水线还在跑：先等它跑完或点停止，不用重复点开始。", "warn")
            return
        if self._login_flowing:
            self._log_both("登录面板已打开：登录后会自动开始；也可以在设置里改用已登录的账号。", "warn")
            return
        if self._auth_probing:
            self._log_both("正在探测登录态，稍等片刻，不用重复点开始。", "warn")
            return
        cfg = self._validate()
        if not cfg:
            return
        self._begin_run(cfg)

    def _begin_run(self, cfg: Dict[str, Any]) -> None:
        """登录态先行：探测/拉起浏览器是同步远程 IO，放后台线程跑，主线程不冻结；
        拿到结论后回主线程决定直接开跑还是摆登录面板。"""
        self._auth_probing = True
        self.status_var.set("准备中")

        def _probe() -> None:
            t0 = time.time()
            state = ""
            try:
                state = self._probe_auth()
            except Exception as exc:
                app_log.error("selection.auth", exc)
            logged = "已登录" in state
            # 「浏览器未开」不是「没登录」：上次点停止会把浏览器一起关掉，
            # 这时直接拉起浏览器（登录态在 cookie 里）再探一次，能省掉整段登录等待。
            if not logged and ("未开" in state or "未打开" in state):
                try:
                    t1 = time.time()
                    r = browser().ensure(timeout=25)
                    if (r or {}).get("ok"):
                        state = self._probe_auth()
                        logged = "已登录" in state
                    # 冷启动时浏览器停在空白页/首页，「未打开某个站」不等于没登录。
                    # 先把「当前平台」的站点首页打开再探一次，cookie 还在就直接开跑。
                    if not logged and "未登录" not in state:
                        home = self._platform_home()
                        try:
                            t_home = time.time()
                            browser().open(home, wait=12)
                            app_log.info("selection.auth-home",
                                         "%s 首页已打开（%.1fs）" % (home, time.time() - t_home))
                        except Exception as exc:
                            app_log.warn("selection.auth-home", exc, "打开 %s 失败" % home)
                        state = self._probe_auth()
                        logged = "已登录" in state
                    app_log.info("selection.auth", "拉起浏览器后复探：%s（%.1fs）→ %s"
                                 % (state or "-", time.time() - t1,
                                    "直接开跑" if logged else "先走登录"))
                except Exception as exc:
                    app_log.error("selection.auth-boot", exc)
            app_log.info("selection.auth", "登录态探测：%s（%.1fs）→ %s"
                         % (state or "探测失败", time.time() - t0,
                            "直接开跑" if logged else "先走登录"))
            self._ui_post(lambda l=logged: self._after_auth_probe(cfg, l))

        def _safe_probe() -> None:
            try:
                _probe()
            except Exception as exc:
                app_log.error("selection.auth-probe", exc)
                self._ui_post(lambda: self._after_auth_probe(cfg, False))

        threading.Thread(target=_safe_probe, name="auth-probe", daemon=True).start()

    def _after_auth_probe(self, cfg: Dict[str, Any], logged: bool) -> None:
        """探测结论回主线程：已登录直接开跑，未登录摆登录面板（内部已是后台等待）。"""
        self._auth_probing = False
        if logged:
            self._launch_pipeline(cfg)
            return
        self._auto_login_then_run(cfg)

    def _launch_pipeline(self, cfg: Dict[str, Any]) -> None:
        # 采集侧开关（空跑 / 总时长 / 详情等待 / 续采）从 config.json 的 selection 段带进来；
        # 页面上填的同名参数优先，保证"页面能临时覆盖配置"。
        try:
            full = getattr(self, "cfg", None) or load_config()
            extra = (full or {}).get("selection")
            if isinstance(extra, dict):
                merged = dict(extra)
                merged.update(cfg)
                cfg = merged
        except Exception as e:
            app_log.record("warn", "selection.launch", e, "读取 selection 段失败，按页面参数跑")
        self.run_meta = dict(cfg)
        self._resume_cfg = dict(cfg)
        self._run_error = False
        self._run_done = 0
        self._run_total = 0
        self._last_rank = int(cfg.get("start_rank") or 0)
        self._last_record_done = -1
        self._last_progress_ts = 0.0
        self._last_persisted_done = -1
        self._clear_resume()
        self._clear_results()
        self._set_filter_locked(True)
        self.stop_event.clear()
        self.pause_event.clear()
        self._last_event_ts = time.monotonic()
        self._watchdog_fired = False
        self.pause_btn.configure(text="暂停")
        self.start_btn.configure(state="disabled", bg=C["line"])
        self.status_var.set("运行中")
        if cfg.get("start_page"):
            total_hint = max(1, (cfg["end_page"] - cfg["start_page"] + 1) * 10)
            scope = f"第 {cfg['start_page']}–{cfg['end_page']} 页"
        else:
            total_hint = max(1, cfg["end_rank"] - cfg["start_rank"] + 1)
            scope = f"榜 {cfg['start_rank']}–{cfg['end_rank']}"
        self.progress.configure(maximum=total_hint, value=0)
        self.progress_var.set(f"0 / {total_hint}")
        self.scope_var.set(f"口径：{self.meta['name']} · {cfg['country']} · "
                            f"{cfg.get('rank_type') or ''} · {cfg.get('period') or ''}")
        self.log(f"开始：{self.meta['name']} · {cfg['rank_type']} · {cfg['country']} · "
                 f"{cfg['category']} · {scope}")
        # 流水线构造期会同步取汇率/费率/店铺画像（联网）；以前在主线程做，
        # 网络一慢就堵死 Tk 事件循环，界面冻在「页面加载中」。这里把构造与启动
        # 整体丢到后台线程，主线程只更新按钮/状态后立即返回。
        def _build_and_start() -> None:
            try:
                pipeline = SelectionPipeline(cfg, self.events.put, self.stop_event, self.pause_event)
            except Exception as exc:
                self._ui_post(lambda: self._on_launch_failed(exc))
                return
            self._active_run_id = pipeline.run_id
            self._run_total = total_hint
            try:
                selection_store.record_run_start(pipeline.run_id, cfg.get("platform") or self.current_platform,
                                                 cfg, total_hint)
            except Exception as exc:
                self.log(f"运行历史写入失败（不影响本次采集）：{exc}", "warn")
            self.worker = threading.Thread(target=pipeline.run, name="pipeline-run", daemon=True)
            self.worker.start()
            self._ui_post(lambda: self._cursor_fan_widgets(
                ("progress", "tree", "log_text"), purpose="开始采集"))
            self._ui_post(lambda: self.after(80, self._poll))

        threading.Thread(target=_build_and_start, name="pipeline-launch", daemon=True).start()

    def _on_launch_failed(self, exc: Exception) -> None:
        """流水线构造失败（初始化/国家校验/联网口径异常）：恢复可操作状态并把错误说人话。"""
        self._set_filter_locked(False)
        self.start_btn.configure(state="normal", bg=C["panel2"])
        self.pause_btn.configure(text="暂停", bg=C["hover"], fg=C["accent"])
        self.status_var.set("就绪")
        self._run_error = True
        self.log(f"本次未能启动采集：{exc}", "error")
        self._guide_for_error(str(exc))

    def _toggle_pause(self) -> None:
        if not (self.worker and self.worker.is_alive()):
            return
        if self.pause_event.is_set():
            self.pause_event.clear()
            self.pause_btn.configure(text="暂停", bg=C["hover"], fg=C["accent"])
            self.status_var.set("运行中")
            self.log("继续流水线。")
        else:
            self.pause_event.set()
            self.pause_btn.configure(text="继续", bg=C["panel2"], fg=C["warn"])
            self.status_var.set("已暂停（当前这一条跑完后停）")
            self.log("已请求暂停：当前这条跑完后停，不会跳条。", "warn")

    def _stop_pipeline(self) -> None:
        if not (self.worker and self.worker.is_alive()):
            return
        self.stop_event.set()
        self.pause_event.clear()
        self.status_var.set("正在停止…")
        self.log("已全部停止：流水线、翻页、详情页和浏览器一起收掉。", "warn")
        # 用户点“停止”就是全局停止：浏览器里正在加载的页面也立即关掉，
        # 否则停止后还会弹出来。工作线程会捕获关闭异常并收尾。
        try:
            from .browser import browser
            browser().close()
        except Exception:
            pass

    def _poll(self) -> None:
        more = False
        while True:
            try:
                ev = self.events.get_nowait()
            except queue.Empty:
                break
            more = True
            self._handle(ev)
        if more:
            self._last_event_ts = time.monotonic()
        elif (self.worker and self.worker.is_alive()
              and not self.pause_event.is_set() and not self._watchdog_fired):
            idle = time.monotonic() - self._last_event_ts
            if idle > 360:
                self._watchdog_fired = True
                self.stop_event.set()
                self.status_var.set("卡住超时，已请求停止")
                self.log("流水线连续 6 分钟没有新进度，已判定卡住并发停止请求；"
                         "已采数据不会丢，稍等线程收尾后可重新开始。", "error")
        if self.worker and self.worker.is_alive() or more:
            self.after(90, self._poll)

    def _guide_for_error(self, text: str) -> None:
        """按错误关键词给下一步引导，避免用户只看到一句技术报错不知道去哪修。"""
        t = str(text or "")
        if not t.strip():
            return
        guides: List[str] = []
        if "FastMoss" in t and any(k in t for k in ("Key", "密钥", "未配置")):
            guides.append("FastMoss 密钥未配置：点选品页「配置密钥」粘贴 client_secret；不填也可走网页模式。")
        if any(k in t for k in ("登录", "注册", "会员", "游客态")):
            guides.append("平台需要登录：点「打开登录」在内置浏览器登录一次，保持登录态后重跑。")
        if any(k in t for k in ("大模型", "模型未就绪", "模型端点", "OCR 引擎未就绪")):
            guides.append("模型未就绪：去设置里检查本地/云端模型端点与 Key。")
        if any(k in t for k in ("Windows 节点", "GitHub Token", "Actions")):
            guides.append("流程节点未配置：去流程自动化设置里补节点 URL 或 Token。")
        if guides:
            try:
                messagebox.showwarning("运行失败 · 下一步", "\n".join("• " + g for g in guides), parent=self)
            except Exception:
                pass

    def _persist_progress(self, done: int, total: int) -> None:
        """进度落库丢到后台线程：库里正被采集线程写时，主线程绝不陪着等锁。

        单飞：同一时刻只有一个写线程，写入期间来的新进度只更新"待写值"，
        写线程回头取最新那一份再写一次，不排队、不堆积。
        """
        self._prog_pending = (int(done), int(total))
        if getattr(self, "_prog_flight", False):
            return
        self._prog_flight = True

        def run() -> None:
            try:
                while True:
                    d, t = getattr(self, "_prog_pending", (0, 0))
                    try:
                        selection_store.record_run_progress(self._active_run_id, d, t)
                    except Exception as exc:
                        app_log.warn("进度落库", exc)
                        return
                    if getattr(self, "_prog_pending", (0, 0)) == (d, t):
                        return
            finally:
                self._prog_flight = False

        threading.Thread(target=run, name="run-progress", daemon=True).start()

    def _handle(self, ev: Dict[str, Any]) -> None:
        kind = ev.get("type")
        if kind == "log":
            self.log(str(ev.get("text") or ""), str(ev.get("level") or "info"))
        elif kind == "row":
            row = ev.get("row") or {}
            try:
                self._last_rank = int(row.get("排名") or self._last_rank)
            except Exception:
                pass
            self._add_tree(row)
            self._save_resume(self._last_rank, self._run_done, self._run_total)
        elif kind == "progress":
            done, total = int(ev.get("done") or 0), int(ev.get("total") or 0)
            self._run_done, self._run_total = done, total
            self.progress.configure(maximum=max(1, total), value=min(done, total))
            self.progress_var.set(f"{done} / {total}")
            if ev.get("text"):
                self.status_var.set(f"运行中 · {ev['text']}")
            if done != self._last_record_done:
                self._last_record_done = done
                # 进度落库限频：至少间隔 1.5s 或满 25 条才写一次，避免每条都开连接提交；
                # 终态由 record_run_finish 兜底，断点续跑只读最近一次进度即可。
                now_p = time.time()
                if (self._last_progress_ts == 0.0
                        or now_p - self._last_progress_ts >= 1.5
                        or done - self._last_persisted_done >= 25):
                    self._last_progress_ts = now_p
                    self._last_persisted_done = done
                    self._persist_progress(done, total)
            self._save_resume(self._last_rank, done, total)
            # 每采到一条，光标就往进度条、表格、日志各飞一次（有节流，别一直抖）
            now_t = time.time()
            if now_t - getattr(self, "_cursor_pulse_ts", 0.0) > 0.9:
                self._cursor_pulse_ts = now_t
                self._cursor_fan_widgets(("progress", "tree", "log_text"),
                                         purpose="采集中")
        elif kind == "quota_fallback":
            self.status_var.set("额度不可用，已自动切网页")
            self.log("FastMoss 额度模式失败：" + str(ev.get("reason") or "")
                     + "；已自动切换到网页流水线，继续跑，不再弹窗。", "warn")
            try:
                self.quota_status.configure(text="额度不可用 · 正在走网页", fg=C["warn"])
            except Exception:
                pass
        elif kind == "error":
            self._run_error = True
            self.status_var.set("失败")
            err_text = str(ev.get("text") or "")
            self.log(err_text, "error")
            app_log.error("选品流水线错误", ev.get("exc"), err_text)
            self._guide_for_error(err_text)
            # 出错/需人工处理时把界面弹到前面，避免后台静默失败没人看到；
            # 登录类同时把内置浏览器顶上来，其它错误只提主窗。
            if any(k in err_text for k in ("登录", "注册", "会员", "游客", "登录墙")):
                self._focus_login()
            else:
                self._raise_main_window()
        elif kind == "done":
            self.rows = list(ev.get("rows") or [])
            self.last_new = int(ev.get("new") or 0)
            self.last_updated = int(ev.get("updated") or 0)
            self._finish()

    def _advance_platform_queue(self) -> None:
        """多平台连跑：本轮收尾后，切到队列里的下一个平台再开一轮。

        只在本轮正常跑完时接着跑；用户点过停止、或者这一轮报错，就清空队列，
        免得停不下来或者在报错的平台上反复重试。
        """
        rest = list(getattr(self, "_xy_plat_rest", None) or [])
        if not rest:
            return
        if self.stop_event.is_set() or self._run_error:
            self._xy_plat_rest = []
            self._log_both("多平台连跑已中止：后面的平台不再接着跑。", "warn")
            return
        plat = rest.pop(0)
        self._xy_plat_rest = rest
        try:
            from . import web_actions
            web_actions._set_platform(self, plat)
        except Exception as exc:
            app_log.error("多平台连跑-切平台", exc, plat)
        self._log_both("上一个平台跑完，接着跑：%s（还剩 %d 个）" % (plat, len(rest)), "info")
        self.after(900, self._start_pipeline)

    def _finish(self) -> None:
        self._set_filter_locked(False)
        status = "failed" if self._run_error else ("stopped" if self.stop_event.is_set() else "done")
        self._run_done = max(self._run_done, len(self.rows))
        try:
            selection_store.record_run_finish(
                self._active_run_id, status, self._run_done, self._run_total,
                self.last_new, self.last_updated,
                "失败，已保留断点" if status == "failed" else
                "已停止，可继续上次" if status == "stopped" else "完成")
        except Exception as exc:
            app_log.warn("运行结果落库", exc)
        if status == "done":
            self._clear_resume()
        else:
            self._save_resume(self._last_rank, self._run_done, self._run_total, force=True)
        self.start_btn.configure(state="normal", bg=C["panel2"])
        self.pause_btn.configure(text="暂停", bg=C["hover"], fg=C["accent"])
        self._all_rows = list(self.rows)
        self._sort_cache_key = None
        self._sort_cache_rows = None
        self._search_idx = {}
        self._refresh_tree()
        self._refresh_unified_status()
        # 收尾把完整结果整体回灌一次：逐条推送在切页/重绘时会漏几行，
        # 结束时以库为准对齐一次，页面上不会出现"跑了 10 条只看到 7 条"。
        try:
            from . import web_shell
            web_shell.refresh_hydrate(self)
        except Exception as exc:
            app_log.warn("结果回灌", exc)
        # 多平台连跑：这一轮收尾了，队列里还有下一个就切平台接着跑。
        try:
            self._advance_platform_queue()
        except Exception as exc:
            app_log.error("多平台连跑", exc)
        if self.rows:
            self._auto_export()
            self.status_var.set(
                f"完成 · {len(self.rows)} 条 · 新增 {self.last_new} / 更新 {self.last_updated}")
            try:
                latest = max(str(r.get("采集时间") or r.get("最近采集时间") or "") for r in self.rows)
                latest = latest[:16].replace("T", " ")
            except Exception:
                latest = ""
            base = self.scope_var.get()
            self.scope_var.set(f"{base} · 最近采集 {latest or '—'}")
            self.log(f"完成：{len(self.rows)} 条；新增 {self.last_new}，更新 {self.last_updated}；"
                     "持续更新总表与观测历史已写入输出目录。", "ok")
        else:
            self.status_var.set("结束 · 没有采到数据")
            self.log("结束：没有采到数据。", "warn")
        if status == "stopped":
            self.status_var.set(f"已停止 · 已采 {len(self.rows)} 条 · 可点「继续上次」")
            self.log(f"已停止：已采 {len(self.rows)} 条；断点已保存，点「继续上次」从下一条接着跑。", "warn")
        elif status == "failed":
            self.status_var.set(f"失败 · 已采 {len(self.rows)} 条 · 断点已保留")

        # 采集一结束就刷新大屏：热销榜、区域销售额、品类结构跟着这轮数据一起更新
        self._home_dirty = True
        try:
            if getattr(self, "home", None) and self.home.winfo_exists() \
                    and self.home.winfo_ismapped():
                self._draw_home_now()
        except Exception as exc:
            app_log.warn("刷新大屏", exc)
        # 收工：光标先在大屏上走一圈确认数据，再缩回一个点
        self._cursor_fan_widgets(("tree", "log_text", "start_btn"), purpose="采集完成")
        self._cursor_idle_soon(5000)
        # 当前若开着选品静态稿，把本轮结果回灌到网页
        self._sync_web_hydrate()

    def _auto_export(self, on_done=None) -> None:
        snapshot = list(self.rows)
        if not snapshot:
            if on_done:
                self.after(0, on_done)
            return
        meta = self.run_meta or {
            "platform": self.current_platform,
            "rank_type": self.rank_var.get(),
            "country": self.country_var.get(),
        }
        platform = str(meta.get("platform") or self.current_platform)
        rank_type = str(meta.get("rank_type") or self.rank_var.get())
        country = str(meta.get("country") or self.country_var.get())
        category = str(meta.get("category") or self.category_var.get())

        def work() -> None:
            try:
                info = selection_data.export(snapshot, platform, rank_type, country)
                latest = selection_store.export_latest(
                    platform, country=country, rank_type=rank_type, category=category)
                info["latest_csv"] = latest.get("csv", "")
                info["latest_count"] = latest.get("count", "0")

                def apply() -> None:
                    self.export_info = info
                    self.log("本次导出：" + info.get("csv", ""))
                    self.log("持续更新总表：" + info.get("latest_csv", "")
                             + "（" + info.get("latest_count", "0") + " 个商品）")
                    if on_done:
                        on_done()

                self.after(0, apply)
            except Exception as exc:
                app_log.error("选品结果导出", exc)
                self.after(0, lambda e=exc: self.log(f"导出失败：{e}", "error"))

        threading.Thread(target=work, daemon=True, name="auto-export").start()

    def _load_latest(self) -> None:
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("正在跑", "流水线运行时不要载入旧总表，避免把本次结果冲掉。", parent=self)
            return
        platform = self.current_platform
        country = self.country_var.get().strip()
        rank_type = self.rank_var.get().strip()
        self.status_var.set("正在载入上次总表…")

        def _work() -> None:
            refreshed: List[Dict[str, Any]] = []
            try:
                rows = selection_store.latest_rows(platform, country=country, rank_type=rank_type)
                if not rows:
                    rows = selection_store.latest_rows(platform, limit=500)
                if not rows:
                    self.after(0, lambda: self._load_latest_done(None,
                                "没有找到可载入的持续更新总表；先跑一次选品。", "warn"))
                    return
                for row in rows:
                    item = selection_data.normalize_row(dict(row), platform)
                    item = selection_data.validate_row(item)
                    item.update(selection_data.ai_judge(item))
                    refreshed.append(item)
                self.after(0, lambda: self._load_latest_done(refreshed, None, None))
            except Exception as exc:
                self.after(0, lambda e=exc: self._load_latest_done(None, f"载入上次总表失败：{e}", "error"))
                app_log.error("载入上次总表", exc)

        threading.Thread(target=_work, name="load-latest", daemon=True).start()

    def _load_latest_done(self, rows: Optional[List[Dict[str, Any]]],
                          msg: Optional[str], level: Optional[str]) -> None:
        if msg is not None:
            self.log(msg, level or "info")
            self.status_var.set("载入未完成")
            return
        if not rows:
            return
        platform = self.current_platform
        country = self.country_var.get().strip()
        rank_type = self.rank_var.get().strip()
        self.rows = rows
        self._all_rows = list(rows)
        self._sort_cache_key = None
        self._sort_cache_rows = None
        self._search_idx = {}
        self.run_meta = {"platform": platform, "country": country,
                         "rank_type": rank_type, "category": ""}
        self._refresh_tree()
        self.status_var.set(f"已载入上次总表 · {len(rows)} 条")
        self._sync_web_hydrate()
        self.log(f"已载入 {selection_data.PLATFORMS[platform]['name']} 上次总表："
                 f"{len(rows)} 条；可以排序、搜索或导出，不会重跑。", "ok")

    # ------------------------------------------------------------ 结果
    def _clear_results(self) -> None:
        self.rows = []
        self._all_rows = []
        self._sort_cache_key = None
        self._sort_cache_rows = None
        self._fit_cache = {}
        self._search_idx = {}
        self.export_info = {}
        self.last_new = 0
        self.last_updated = 0
        self._row_data.clear()
        self._thumb_generation = getattr(self, "_thumb_generation", 0) + 1
        self._thumb_req = {}
        self._sort_state = {"col": "", "desc": True}
        try:
            if getattr(self, "search_var", None) is not None:
                self.search_var.set("")
            # 一次删干净：逐行 delete 是 O(n²)，千行表要卡几百毫秒
            kids = self.tree.get_children()
            if kids:
                self.tree.delete(*kids)
        except Exception:
            pass
        self._thumbs.clear()
        self._update_empty()

    def _row_search_text(self, row: Dict[str, Any]) -> str:
        """行级可搜索文本（小写）：按行对象缓存，避免每行重复多字段 join+lower。"""
        idx = getattr(self, "_search_idx", None)
        if idx is None:
            idx = self._search_idx = {}
        key = id(row)
        text = idx.get(key)
        if text is None:
            text = " ".join(str(row.get(k) or "") for k in (
                "标题", "店铺", "店铺名", "类目", "一级类目", "排名", "关联达人",
                "跟品建议", "跟品理由", "销量口径", "筛选口径", "风险提示")).lower()
            if len(idx) > 2000:
                idx.clear()
            idx[key] = text
        return text

    def _matches(self, row: Dict[str, Any]) -> bool:
        try:
            q = self.search_var.get().strip().lower()
        except Exception:
            q = ""
        try:
            only_actionable = bool(self.only_actionable_var.get())
        except Exception:
            only_actionable = False
        if only_actionable and str(row.get("跟品建议") or "") not in ("建议跟", "小量试"):
            return False
        if not q:
            return True
        return q in self._row_search_text(row)

    def _col_px(self, key: str) -> int:
        """列内可用的文字像素宽：列宽减去单元格左右内边距。"""
        try:
            w = int(self._col_widths.get(key) or self.tree.column(key, "width"))
        except Exception:
            w = 0
        return max(24, w - 12)

    def _fit_text(self, text: Any, px: int, font=None) -> str:
        """按像素宽截断并补省略号：Tk 不会自己折行，超宽会被硬切在半个字上。"""
        s = "" if text is None else str(text)
        if not s:
            return ""
        font = font or getattr(self, "_cell_font", None)
        if font is None:
            return s
        # 截断结果按「文本+像素宽+字体」缓存；同一行重复插入/刷新不必反复二分 measure。
        cache = getattr(self, "_fit_cache", None)
        if cache is None:
            cache = self._fit_cache = {}
        fkey = id(font)
        ck = (s, int(px), fkey)
        hit = cache.get(ck)
        if hit is not None:
            return hit
        try:
            if font.measure(s) <= px:
                out = s
            else:
                ell = "…"
                ell_w = font.measure(ell)
                lo, hi = 0, len(s)
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if font.measure(s[:mid]) + ell_w <= px:
                        lo = mid
                    else:
                        hi = mid - 1
                out = (s[:lo].rstrip() + ell) if lo else ell
        except Exception:
            out = s
        if len(cache) > 512:
            cache.clear()
        cache[ck] = out
        return out

    def _fit_px(self, text: Any, key: str) -> str:
        return self._fit_text(text, self._col_px(key))

    def _insert_values(self, row: Dict[str, Any]) -> None:
        rank = str(row.get("排名") or "")
        # 数值列一律先过 num() 再格式化：曾出现佣金是 "12%" 字串直接 float() 抛
        # ValueError，被 _refresh_tree 的宽 catch 吞掉，整张表变 0 行还没提示。
        price = selection_data.num(row.get("售价下限"))
        price_max = selection_data.num(row.get("售价上限"))
        if price_max and price_max != price:
            price_text = f"{row.get('币种','')}{price:g}-{price_max:g}"
        elif price:
            price_text = f"{row.get('币种','')}{price:g}"
        else:
            price_text = ""
        state = str(row.get("更新状态") or "新增")
        # 状态列要同时装「更新状态 + 待办标记」，用行内短标记不带空格，避免挤成省略号
        if not row.get("商品简介") and not row.get("SKU数"):
            state += "·待补"
        elif row.get("缺失字段"):
            state += "·缺字段"
        if row.get("数据校验"):
            state += "·待核"
        ai_text = f"{row.get('AI分', '')} {row.get('AI等级', '')}".strip()
        advice = str(row.get("跟品建议") or "")
        commission = selection_data.num(row.get("佣金比例"))
        commission_text = f"{commission:g}%" if commission else "—"
        sales_text = self._fmt(row.get("近7天销量"))
        scope = str(row.get("销量口径") or "")
        if sales_text:
            if scope == "3天榜单":
                sales_text += " · 3天"
            elif scope == "榜单口径":
                sales_text += " · 榜期"
            elif scope == "详情近7天" or scope == "API近7天":
                sales_text += " · 7天"
        # 总 GMV：优先总GMV，回退总销售额；大金额折万，列宽内看得清。
        gmv_n = selection_data.num(row.get("总GMV") or row.get("总销售额"))
        if gmv_n >= 1_000_000:
            gmv_text = f"{gmv_n / 10000:.0f}万"
        elif gmv_n >= 10000:
            gmv_text = f"{gmv_n / 10000:.1f}万"
        elif gmv_n:
            gmv_text = f"{gmv_n:,.0f}"
        else:
            gmv_text = "—"
        sold_text = self._fmt(row.get("总销量")) or "—"
        pop_text = str(row.get("人气指标") or "").strip() or "—"
        creators_text = self._fmt(row.get("关联达人")) or "—"
        logistics_text = str(row.get("物流类型") or "").strip() or "—"
        ship_n = selection_data.num(row.get("运费"))
        if ship_n:
            shipping_text = f"{row.get('币种','')}{ship_n:g}"
        else:
            shipping_text = str(row.get("运费") or "").strip() or "—"
        row_link = str(row.get("商品链接") or row.get("TikTok链接") or "").strip()
        link_show = "打开" if row_link else "—"
        has_img = bool(str(row.get("主图") or "").strip())
        values = (
            rank,
            self._fit_px(row.get("标题"), "title"),
            link_show,
            "1688搜款" if has_img else "无图",
            gmv_text,
            sold_text,
            self._fit_px(pop_text, "pop"),
            self._fit_px(creators_text, "creators"),
            self._fit_px(logistics_text, "logistics"),
            self._fit_px(price_text, "price"),
            self._fit_px(shipping_text, "shipping"),
            commission_text,
            self._fit_px(sales_text, "sales"),
            self._delta(row.get("近7天销量增量")),
            ai_text,
            self._fit_px(advice, "advice"),
            self._fit_px(state, "state"),
            "删除",
        )
        advice_tag = {"建议跟": "A", "小量试": "B", "观察": "C",
                      "先补详情": "C", "放弃": "D"}.get(advice, str(row.get("AI等级") or "C"))
        row_tag = advice_tag
        if len(self._row_data) % 2 == 1:
            row_tag = f"{advice_tag}-even"
        iid = self.tree.insert("", "end", values=values, tags=(row_tag,))
        self._row_data[iid] = row
        # 主图不在灌行时排队：整表几百上千行全取要连挂几十轮、每轮整屏重绘一次，
        # 正是滚动卡顿的来源。有主图的行交给 _request_tree_thumbs 只取可视窗口；
        # 没采到主图的先占一格，免得整列空白以为是加载失败。
        if not str(row.get("主图") or "").strip() and getattr(self, "_thumb_placeholder", None) is not None:
            try:
                self.tree.item(iid, image=self._thumb_placeholder)
            except Exception:
                pass
        return iid

    def _load_thumb(self, url: str, iid: str, gen: int = 0) -> None:
        """工作线程取缓存/下载缩图，成品塞进队列；PhotoImage 归主线程建（Tk 非线程安全）。"""
        im = None
        try:
            # 走统一缩略图缓存：同图命中内存/磁盘，不重复下载解码
            im = imagefetch.get_thumb(url, size=44)
        except Exception:
            im = None
        try:
            q = getattr(self, "_thumb_q", None)
            if q is not None:
                q.put((iid, gen, im))
            if im is not None:
                self._thumb_idle = 0
        except Exception:
            pass
        return

    def _pump_thumbs(self) -> None:
        """主线程把队列里的缩略图挂到行上；单帧限量，避免几百行同时建图卡界面。

        每帧挂 40 张而不是 12 张：给表格挂一张图不额外花钱，贵的是这之后
        整块表格重绘一屏（9 列 × 13 行约 60~100ms）。所以"每帧 12 张"等于
        用 25 帧才挂完 300 张、白付 25 次重绘；提到 40 张只要 8 帧，实测总
        耗时从 3078ms 降到 990ms，单帧峰值反而没变。
        """
        # 滚动中先不挂图：挂一次就是整屏重绘 60~100ms，会跟用户的滚动抢帧
        if self._scroll_busy():
            try:
                self._thumb_job = self.after(90, self._pump_thumbs)
            except Exception:
                self._thumb_job = None
            return
        q = getattr(self, "_thumb_q", None)
        did = 0
        if q is not None:
            for _ in range(40):
                try:
                    iid, gen, im = q.get_nowait()
                except queue.Empty:
                    break
                did += 1
                try:
                    # 刷新/清空后旧代的图直接丢弃，避免把上一次的结果挂到新行
                    if gen != getattr(self, "_thumb_generation", 0):
                        continue
                    if not self.tree.exists(iid):
                        continue
                    if im is None:
                        if getattr(self, "_thumb_placeholder", None) is not None:
                            self.tree.item(iid, image=self._thumb_placeholder)
                        continue
                    if ImageTk is None:
                        continue
                    photo = ImageTk.PhotoImage(im, master=self.tree)
                    self._thumbs[iid] = photo
                    # 缩略图缓存限量，超出按插入顺序淘汰最旧位图，避免长列表占满内存。
                    if len(self._thumbs) > 240:
                        for old in list(self._thumbs.keys())[:60]:
                            if old in self._thumbs:
                                del self._thumbs[old]
                    self.tree.item(iid, image=photo)
                except Exception:
                    continue
        # 空闲退避：没图可挂就把心跳拉长到 480ms，有图立刻回 80ms
        n = 0 if did else min(3, getattr(self, "_thumb_idle", 0) + 1)
        self._thumb_idle = n
        try:
            self._thumb_job = self.after(min(480, 80 * (2 ** n)), self._pump_thumbs)
        except Exception:
            self._thumb_job = None

    # ------------------------------------------------------------ 大表：滚动暂停 + 可视窗口取图
    def _bind_scroll_idle(self, tree, kind: str) -> None:
        """滚轮一动就记个时间戳，手停下来再补缩略图；不拦事件，默认滚动行为不变。

        Tk 表格一次重绘 60~100ms（9 列 × 13 行、行高 52），滚动期间再往里挂图
        就是跟用户抢帧：一次挂图 = 一次整屏重绘，滚动手感直接掉一档。
        """
        def touch(_e=None):
            self._scroll_hot_at = time.monotonic()
            self._scroll_kind = kind
            if getattr(self, "_scroll_settle_job", None) is None:
                try:
                    self._scroll_settle_job = self.after(240, self._scroll_settled)
                except Exception:
                    self._scroll_settle_job = None

        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>",
                    "<ButtonPress-1>", "<B1-Motion>",
                    "<Up>", "<Down>", "<Prior>", "<Next>", "<Home>", "<End>"):
            try:
                tree.bind(seq, touch, add="+")
            except Exception:
                pass

    def _scroll_busy(self) -> bool:
        """近 0.2 秒内动过滚动/拖动，就算"正在滚"。"""
        return (time.monotonic() - getattr(self, "_scroll_hot_at", 0.0)) < 0.20

    def _scroll_settled(self) -> None:
        """手停了：给当前这一屏补图，再收掉自己的定时器。"""
        self._scroll_settle_job = None
        if self._scroll_busy():
            try:
                self._scroll_settle_job = self.after(120, self._scroll_settled)
            except Exception:
                self._scroll_settle_job = None
            return
        if getattr(self, "_scroll_kind", "") == "products":
            self._request_prod_thumbs()
        else:
            self._request_tree_thumbs()

    def _tree_window_iids(self, tree, pad: int = 6) -> List[str]:
        """当前可视窗口内的行 id（上下各留 pad 行），只给看得见的行取图。"""
        try:
            kids = tree.get_children()
        except Exception:
            return []
        n = len(kids)
        if not n:
            return []
        try:
            first, last = tree.yview()
        except Exception:
            first, last = 0.0, 1.0
        if last - first >= 0.999:      # 行数比一屏还少，整表都看得见
            return list(kids)
        start = max(0, int(first * n) - pad)
        end = min(n, int(round(last * n)) + pad + 1)
        return list(kids[start:end])

    def _request_prod_thumbs(self) -> None:
        """商品库：只把可视窗口里还没取过的行排进下载队列。"""
        tree = getattr(self, "products_tree", None)
        if tree is None:
            return
        gen = getattr(self, "_prod_thumb_gen", 0)
        seen = getattr(self, "_prod_thumb_req", None)
        if seen is None:
            seen = self._prod_thumb_req = {}
        budget = 60
        for iid in self._tree_window_iids(tree):
            if budget <= 0:
                break
            if iid in seen or iid in getattr(self, "_prod_thumbs", {}):
                continue
            row = getattr(self, "_products_rows", {}).get(iid) or {}
            url = str(row.get("主图") or "").strip()
            if not (url.lower().startswith("http") or (url and os.path.isfile(url))):
                continue
            seen[iid] = 1
            budget -= 1
            pool = getattr(self, "_thumb_pool", None)
            if pool is not None:
                pool.submit(self._load_prod_thumb, url, iid, gen)
            else:
                threading.Thread(target=self._load_prod_thumb,
                                 args=(url, iid, gen), name="prod-thumb", daemon=True).start()
        if len(seen) > 4000:           # 长边滚动别把这张表撑爆
            self._prod_thumb_req = {}
        if budget < 60 and getattr(self, "_prod_thumb_job", None) is not None:
            # 有活干了，把空闲退避的心跳拉回快档
            self._prod_thumb_idle = 0

    def _request_tree_thumbs(self) -> None:
        """结果表：只把可视窗口里还没取过的行排进下载队列。"""
        tree = getattr(self, "tree", None)
        if tree is None:
            return
        gen = getattr(self, "_thumb_generation", 0)
        seen = getattr(self, "_thumb_req", None)
        if seen is None:
            seen = self._thumb_req = {}
        budget = 60
        for iid in self._tree_window_iids(tree):
            if budget <= 0:
                break
            if iid in seen or iid in getattr(self, "_thumbs", {}):
                continue
            row = getattr(self, "_row_data", {}).get(iid) or {}
            url = str(row.get("主图") or "").strip()
            if not (url.lower().startswith("http") or (url and os.path.isfile(url))):
                continue
            seen[iid] = 1
            budget -= 1
            pool = getattr(self, "_thumb_pool", None)
            if pool is not None:
                pool.submit(self._load_thumb, url, iid, gen)
            else:
                threading.Thread(target=self._load_thumb,
                                 args=(url, iid, gen), name="thumb", daemon=True).start()
        if len(seen) > 4000:
            self._thumb_req = {}
        if budget < 60:
            self._thumb_idle = 0

    def _add_tree(self, row: Dict[str, Any]) -> None:
        self._all_rows.append(row)
        if self._matches(row):
            iid = self._insert_values(row)
            # 自动跟随最新一行，但最多每 0.3 秒拉一次滚动，避免每条都触发重排
            now = time.monotonic()
            if iid and now - self._tree_last_see > 0.3:
                try:
                    self.tree.see(iid)
                except Exception:
                    pass
                self._tree_last_see = now
                # 跑选品时新行是一条条往下堆的，see() 一滚就得给新的一屏补图
                self._request_tree_thumbs()
        # 结果计数不必每一行都重算，10 条或 0.25 秒更新一次
        now = time.monotonic()
        if len(self._all_rows) % 10 == 0 or now - self._tree_last_status > 0.25:
            self._update_empty()
            self._tree_last_status = now

    def _schedule_refresh_tree(self) -> None:
        """搜索输入合并 160ms，连续打字不再每个字符重建整棵树。"""
        if self._search_job:
            try:
                self.after_cancel(self._search_job)
            except Exception:
                pass
        self._search_job = self.after(160, self._refresh_tree)

    def _refresh_tree(self) -> None:
        if not getattr(self, "tree", None):
            return
        self._search_job = None
        # 先取消上一批尚未灌完的行队列，避免新旧两个 drain 回调并发往同一棵表插行。
        _old = getattr(self, "_tree_drain_job", None)
        if _old:
            try:
                self.after_cancel(_old)
            except Exception:
                pass
            self._tree_drain_job = None
        self._thumb_generation = getattr(self, "_thumb_generation", 0) + 1
        try:
            children = self.tree.get_children()
            if children:
                self.tree.delete(*children)
            self._thumbs.clear()
            self._thumb_req = {}
            self._row_data.clear()
            pending = [row for row in self._rows_for_display() if self._matches(row)]
            self._drain_tree_rows(pending, 0)
        except Exception as e:
            # 这里就是"佣金填 12% → _insert_values 抛错 → 整表 0 行、无提示"那个点。
            # 表刷新失败必须说出来，否则用户会以为"没数据"。
            swallow.note("selection_ui._refresh_tree", e, level=swallow.MANUAL)
            self._update_empty()
            try:
                self.log(f"表格刷新失败：{type(e).__name__}: {e}（数据没丢，改好后点刷新即可）", "error")
                self.status_var.set("表格刷新失败，详见日志")
            except Exception as e2:
                swallow.note("selection_ui._refresh_tree.notify", e2, level=swallow.RETRY)

    def _drain_tree_rows(self, pending: List[Dict[str, Any]], start: int,
                         batch: int = 0) -> None:
        """分批把选品行灌进表格；每批之间让出主线程，避免一次性插入上千行卡顿。

        同 _drain_prod_rows：Canvas 表插入很便宜，贵的是一帧重绘，批数越少越快。
        批大小按机器自适应：4 核以下 200、8 核以上 600，不再一律 400。
        """
        if not batch:
            cores = os.cpu_count() or 4
            batch = 200 if cores <= 4 else (600 if cores >= 8 else 400)
        tree = getattr(self, "tree", None)
        if tree is None:
            return
        try:
            if not tree.winfo_exists():
                return
        except Exception:
            return
        end = min(len(pending), start + batch)
        for row in pending[start:end]:
            self._insert_values(row)
        if end < len(pending):
            # 同 _drain_prod_rows：这里也必须 after(0)。表格单次重绘 130~220ms，
            # 给 8ms 间隔等于每批都逼一次整屏重绘，几千行会从不到 1 秒变成七八秒。
            self._tree_drain_job = self.after(
                0, lambda: self._drain_tree_rows(pending, end, batch))
            return
        self._tree_drain_job = None
        self._update_sort_arrows()
        self._update_empty()
        # 灌完先给看得见的一屏取图，剩下的滚到哪补到哪
        self._request_tree_thumbs()

    def _on_tree_click(self, event) -> None:
        try:
            region = self.tree.identify_region(event.x, event.y)
            if region != "heading":
                self._on_tree_action_click(event)
                return
            col_id = self.tree.identify_column(event.x)
            if not col_id or col_id == "#0":
                return
            key = _col_key_at(self.tree, col_id)
            if key and key not in ("link", "search", "action"):
                self._toggle_sort(key)
        except Exception:
            pass

    def _on_tree_action_click(self, event) -> None:
        """单击 链接 / 以图搜款 / 删除 三列：直接走动作，不触发排序。"""
        try:
            iid = self.tree.identify_row(event.y)
            col = self.tree.identify_column(event.x)
            if not iid or col in ("#0", ""):
                return
            key = _col_key_at(self.tree, col)
            if not key:
                return
            row = self._row_data.get(iid)
            if not row:
                return
            if key == "link":
                self._open_row_link(row)
            elif key == "search":
                self._image_search_1688_row(row)
            elif key == "action":
                self._delete_rows_from_tree([iid], confirm=True)
        except Exception:
            pass

    def _open_row_link(self, row: Dict[str, Any]) -> None:
        link = str(row.get("商品链接") or row.get("TikTok链接") or "").strip()
        if not link:
            messagebox.showinfo("没有链接", "这条商品没有可打开的 FastMoss / 商品链接。", parent=self)
            return
        self._open_url(link)
        self.log(f"已打开商品链接：{link[:80]}", "ok")

    def _image_search_1688_row(self, row: Dict[str, Any]) -> None:
        """结果表：拿主图去 1688 以图搜款。"""
        img = str(row.get("主图") or "").strip()
        if not img:
            messagebox.showinfo("没有主图", "这条商品没有主图，无法以图搜款；登录后重跑可补全。", parent=self)
            return
        self._open_1688_by_image(img)

    def _image_search_latest(self) -> None:
        """类目行「以图搜款」：后台取本机商品库最近一条有主图的商品去 1688 图搜。"""
        def work() -> None:
            row: Dict[str, Any] = {}
            try:
                for p in self.PRODUCT_PLATFORMS:
                    for r in selection_store.latest_rows(p, limit=30):
                        if str(r.get("主图") or "").strip():
                            row = r
                            break
                    if row:
                        break
            except Exception as exc:
                app_log.error("图搜取主图", exc)

            def apply() -> None:
                if not row:
                    messagebox.showinfo("没有主图", "本机商品库还没有带主图的商品；先跑一轮选品再以图搜款。", parent=self)
                    return
                self._image_search_1688_row(row)
            self.after(0, apply)

        threading.Thread(target=work, name="img-search-latest", daemon=True).start()

    def _delete_rows_from_tree(self, iids: List[str], confirm: bool = True) -> None:
        rows = [self._row_data.get(i) for i in iids]
        rows = [r for r in rows if r]
        if not rows:
            messagebox.showinfo("先选商品", "先勾选或点选要删的商品行。", parent=self)
            return
        if confirm:
            if not messagebox.askyesno("删除商品",
                                       f"确定从本机商品库删除选中的 {len(rows)} 条商品？\n"
                                       "（含观测历史，删除后不可恢复）", parent=self):
                return
        items = [(str(r.get("_platform_key") or self._row_platform(r) or ""),
                  str(r.get("_key") or "")) for r in rows]
        try:
            n = selection_store.delete_products(items)
            self.log(f"已从商品库删除 {n} 个商品。", "ok")
        except Exception as exc:
            messagebox.showwarning("删除失败", str(exc), parent=self)
            return
        # 局部刷新当前结果表，不整页重载
        self._refresh_tree()

    def _toggle_sort(self, key: str) -> None:
        state = getattr(self, "_sort_state", {"col": "", "desc": True})
        if state.get("col") == key:
            desc = not bool(state.get("desc"))
        else:
            # 名次/标题默认正序，销量/佣金/AI 默认从高到低。
            desc = key not in ("rank", "title", "state", "advice")
        self._sort_state = {"col": key, "desc": desc}
        self._refresh_tree()

    def _rows_for_display(self) -> List[Dict[str, Any]]:
        rows = list(self._all_rows)
        state = getattr(self, "_sort_state", {}) or {}
        key = str(state.get("col") or "")
        # 排序结果缓存：排序键/方向/行数未变时复用上次顺序，避免点列头或搜索抖动时
        # 对全量行重复分组、取值、sort。数据更新后 _all_rows 行数/指纹变化即自动失效。
        cache_key = (key, bool(state.get("desc")), len(rows))
        if (getattr(self, "_sort_cache_key", None) == cache_key
                and getattr(self, "_sort_cache_rows", None) is not None):
            return self._sort_cache_rows
        if not key:
            self._sort_cache_key = cache_key
            self._sort_cache_rows = rows
            return rows
        desc = bool(state.get("desc"))
        numeric = key in ("rank", "price", "gmv", "sold", "pop", "creators",
                          "shipping", "commission", "sales", "delta", "ai")
        if key in ("link", "search", "action"):
            return rows
        advice_order = {"建议跟": 0, "小量试": 1, "观察": 2, "先补详情": 3, "放弃": 4}
        field = {
            "rank": "排名", "title": "标题",
            "gmv": "总GMV", "sold": "总销量", "pop": "人气指标",
            "creators": "关联达人", "logistics": "物流类型",
            "price": "售价下限", "shipping": "运费", "commission": "佣金比例",
            "sales": "近7天销量", "delta": "近7天销量增量",
            "ai": "AI分", "advice": "跟品建议", "state": "更新状态",
        }.get(key, "排名")

        blanks: List[Dict[str, Any]] = []
        valid: List[tuple] = []
        for row in rows:
            raw = row.get(field)
            if raw in ("", None, "--", "-"):
                blanks.append(row)
                continue
            if key == "advice":
                val = advice_order.get(str(raw), 9)
            elif numeric:
                val = selection_data.num(raw)
            else:
                val = str(raw).lower()
            valid.append((val, row))
        valid.sort(key=lambda x: x[0], reverse=desc)
        ordered = [r for _, r in valid] + blanks
        self._sort_cache_key = cache_key
        self._sort_cache_rows = ordered
        return ordered

    def _update_sort_arrows(self) -> None:
        state = getattr(self, "_sort_state", {}) or {}
        active = str(state.get("col") or "")
        desc = bool(state.get("desc"))
        for key, base in getattr(self, "_col_titles", {}).items():
            suffix = ""
            if key == active:
                suffix = " ▼" if desc else " ▲"
            self.tree.heading(key, text=base + suffix)

    def _update_empty(self) -> None:
        try:
            visible = len(self._row_data)
            total = len(self._all_rows)
            filtering = bool((getattr(self, "search_var", None) and self.search_var.get().strip())
                             or (getattr(self, "only_actionable_var", None) and self.only_actionable_var.get()))
            if visible:
                self.empty_label.place_forget()
            else:
                if total and filtering:
                    self.empty_label.configure(text="没有匹配的商品\n换个关键字，或取消“只看建议跟/小量试”")
                elif total == 0:
                    self.empty_label.configure(text="还没有数据\n点上方“开始选品”后，结果会一条条出现")
                else:
                    self.empty_label.configure(text="没有可显示的结果")
                self.empty_label.place(relx=0.5, rely=0.56, anchor="center")
            if total:
                if filtering:
                    self.result_count.configure(text=f"显示 {visible} / 共 {total} 条")
                else:
                    self.result_count.configure(text=f"共 {total} 条")
            else:
                self.result_count.configure(text="0 条")
        except Exception:
            pass

    @staticmethod
    def _fmt(v: Any) -> str:
        try:
            n = float(v)
            if n >= 10000:
                return f"{n/10000:.1f}万"
            return f"{int(n)}"
        except Exception:
            return str(v or "")

    @staticmethod
    def _margin_text(v: Any) -> str:
        """估算净利率：空值/不可估显示 —，小数按百分比展示。"""
        if v in ("", None, "--", "-"):
            return "—"
        try:
            return f"{float(v) * 100:.1f}%"
        except Exception:
            return "—"

    @staticmethod
    def _delta(v: Any) -> str:
        try:
            n = int(float(v))
        except Exception:
            return ""
        if n > 0:
            return f"+{n}"
        return str(n)

    def _open_row(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        row = self._row_data.get(sel[0]) or {}
        self._open_product_detail(row)

    # ------------------------------------------------------------ 多选 / 诊断 / 趋势 / 大图
    def _selected_rows(self) -> List[Dict[str, Any]]:
        rows = []
        for iid in self.tree.selection():
            row = self._row_data.get(iid)
            if row:
                rows.append(row)
        return rows

    def _select_all(self) -> None:
        """选中结果表里当前可见的全部行，配合批量操作使用。"""
        try:
            children = self.tree.get_children()
            if children:
                self.tree.selection_set(children)
        except Exception:
            pass

    def _row_platform(self, row: Dict[str, Any]) -> str:
        text = str(row.get("平台") or "").lower()
        if "fastmoss" in text or text == "fastmoss":
            return "fastmoss"
        if "郑和" in text or "zhenghe" in text:
            return "zhenghe"
        if "飞瓜" in text or "feigua" in text:
            return "feigua"
        return self.current_platform

    def _on_tree_menu(self, event) -> None:
        try:
            iid = self.tree.identify_row(event.y)
            if iid and iid not in self.tree.selection():
                self.tree.selection_set(iid)
            if iid:
                self.tree.focus(iid)
            menu = tk.Menu(self, tearoff=0)
            menu.add_command(label="商品详情", command=self._open_row)
            menu.add_command(label="看大图", command=self._show_large_image)
            menu.add_command(label="复制主图", command=self._copy_main_image)
            menu.add_command(label="行内诊断", command=self._diagnose_selected)
            menu.add_command(label="跨轮趋势", command=self._show_trend)
            menu.add_separator()
            menu.add_command(label="结果回填", command=self._show_outcome_dialog)
            menu.add_command(label="结果台账", command=self._show_outcomes)
            menu.add_separator()
            menu.add_command(label="加入跟品清单", command=self._batch_add_watch)
            menu.add_command(label="复制链接", command=self._batch_copy_links)
            menu.add_command(label="导出选中", command=self._batch_export_selected)
            menu.tk_popup(event.x_root, event.y_root)
        except Exception:
            pass

    def _batch_menu(self) -> None:
        if not self._selected_rows():
            messagebox.showinfo("先选商品", "在结果表里按住 Ctrl/Shift 多选商品，再点批量操作。", parent=self)
            return
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="导出选中", command=self._batch_export_selected)
        menu.add_command(label="复制商品链接", command=self._batch_copy_links)
        menu.add_command(label="加入跟品清单", command=self._batch_add_watch)
        menu.add_separator()
        menu.add_command(label="结果回填", command=self._show_outcome_dialog)
        menu.add_command(label="结果台账", command=self._show_outcomes)
        menu.add_separator()
        menu.add_command(label="行内诊断", command=self._diagnose_selected)
        menu.add_command(label="跨轮趋势", command=self._show_trend)
        menu.tk_popup(self.winfo_pointerx(), self.winfo_pointery())

    def _diagnose_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        messages = []
        for row in rows[:8]:
            parts = []
            for field, label in (("售价下限", "售价"), ("近7天销量", "近7天销量"),
                                 ("佣金比例", "佣金"), ("商品链接", "商品链接"),
                                 ("主图", "主图")):
                if str(row.get(field) or "").strip() in ("", "0", "0.0"):
                    parts.append(f"缺{label}")
            if not str(row.get("商品简介") or "").strip():
                parts.append("未取到简介")
            if str(row.get("采集方式") or "") == "榜单行":
                parts.append("只采榜单行")
            if str(row.get("风险提示") or "").strip():
                parts.append(str(row.get("风险提示"))[:80])
            if not parts:
                parts.append("字段齐全，可直接进详情复核")
            messages.append(f"第 {row.get('排名') or '?'} 名 · {str(row.get('标题') or '')[:30]}\n"
                            + "；".join(parts))
        text = "\n\n".join(messages)
        if len(rows) > 8:
            text += f"\n\n……另有 {len(rows) - 8} 条，先导出后逐条看。"
        messagebox.showinfo("行内诊断", text, parent=self)

    def _show_trend(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        row = rows[0]
        platform = self._row_platform(row)
        key = selection_store.product_key(platform, row)
        history = selection_store.trend(platform, key, limit=40)
        win = tk.Toplevel(self)
        win.title("跨轮趋势 · " + str(row.get("标题") or "")[:36])
        win.geometry("760x470")
        win.configure(bg=C["bg"])
        tk.Label(win, text=f"同一商品（{key}）共 {len(history)} 次观测；数据来自本机持续更新库。",
                 bg=C["bg"], fg=C["sub"], font=_font(9), anchor="w").pack(
            fill="x", padx=14, pady=(10, 4))
        canvas = tk.Canvas(win, bg=C["panel"], height=230, highlightthickness=1,
                           highlightbackground=C["line"])
        canvas.pack(fill="x", padx=14, pady=(0, 8))
        if not history:
            canvas.create_text(380, 110, text="还没有历史观测；同一商品至少跑两次后生成趋势。",
                               fill="#6B7783", font=_font(10))
        else:
            sales = [selection_data.num(x.get("近7天销量")) for x in history]
            ranks = [selection_data.num(x.get("排名")) for x in history]
            max_sales = max(sales + [1])
            min_rank, max_rank = min(ranks + [1]), max(ranks + [1])
            w, h, pad = 700, 200, 24
            def pt(i, val, top, scale):
                x = pad + (w - pad * 2) * (i / max(1, len(history) - 1))
                y = h - pad - (h - pad * 2) * (val / scale if scale else 0)
                return x, y
            canvas.create_line(pad, h - pad, w - pad, h - pad, fill=C["line"])
            canvas.create_text(pad, 10, text=f"近7天销量（最高 {max_sales:.0f}）",
                               anchor="w", fill=C["metal"], font=_font(8))
            pts = [pt(i, sales[i], 0, max_sales) for i in range(len(sales))]
            if len(pts) > 1:
                canvas.create_line(*[c for p in pts for c in p], fill=C["metal"], width=2, smooth=True)
            for i, (x, y) in enumerate(pts):
                canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill=C["metal"], outline="")
                if i in (0, len(pts) - 1):
                    canvas.create_text(x, y - 10, text=f"{sales[i]:.0f}", fill=C["panel2"],
                                       font=_font(8), anchor="s")
            # 名次曲线
            rank_pts = []
            for i, rv in enumerate(ranks):
                x = pad + (w - pad * 2) * (i / max(1, len(history) - 1))
                y = 30 + (h - 60) * ((rv - min_rank) / max(1, max_rank - min_rank))
                rank_pts.append((x, y))
            if len(rank_pts) > 1:
                canvas.create_line(*[c for p in rank_pts for c in p], fill="#9A6414", width=1, dash=(3, 3))
            canvas.create_text(w - pad, 10, text="名次（越小越靠前）", anchor="e",
                               fill="#9A6414", font=_font(8))
        text = tk.Text(win, bg=C["panel"], fg=C["sub"], font=("Consolas", 9), height=10,
                       relief="flat", highlightthickness=1, highlightbackground=C["line"])
        text.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        for x in history:
            text.insert("end", f"{str(x.get('observed_at') or '')[:16]}  "
                               f"排名 {x.get('排名') or '-'}  "
                               f"近7天销量 {self._fmt(x.get('近7天销量'))}  "
                               f"售价 {self._fmt(x.get('售价下限'))}  "
                               f"状态 {x.get('更新状态') or '-'}\n")
        text.configure(state="disabled")

    def _show_large_image(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        row = rows[0]
        path = str(row.get("主图") or "").strip()
        if not path:
            messagebox.showinfo("没有主图", "这条商品没有采到主图；登录后重跑可补全。", parent=self)
            return
        win = tk.Toplevel(self)
        win.title("商品大图 · " + str(row.get("标题") or "")[:40])
        win.geometry("760x680")
        win.configure(bg=C["panel"])
        label = tk.Label(win, text="加载中…", bg=C["panel"], fg=C["text"], font=_font(10))
        label.pack(fill="both", expand=True, padx=12, pady=12)

        def work() -> None:
            try:
                from PIL import Image, ImageTk
                import io
                if path.lower().startswith("http"):
                    # 统一走 imagefetch：curl 优先、magic 校验、6 秒超时、8MB 上限，
                    # 不再各处各写一份 urlopen（超时/UA/Referer 不一致）。
                    data = imagefetch.fetch_bytes(path, timeout=6, max_bytes=8 * 1024 * 1024)
                    if not data:
                        raise RuntimeError("图片下载失败或不是有效图片")
                    im = Image.open(io.BytesIO(data)).convert("RGB")
                else:
                    im = Image.open(path).convert("RGB")
                max_w, max_h = 720, 600
                im.thumbnail((max_w, max_h))
                photo = ImageTk.PhotoImage(im)
                def apply() -> None:
                    if not win.winfo_exists():
                        return
                    win._large_photo = photo  # type: ignore[attr-defined]
                    label.configure(image=photo, text="")
                win.after(0, apply)
            except Exception as exc:
                def fail() -> None:
                    if not win.winfo_exists():
                        return
                    label.configure(text=f"大图加载失败：{exc}")
                win.after(0, fail)
        threading.Thread(target=work, name="big-image", daemon=True).start()

    def _batch_add_watch(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        if self._batch_busy:
            self.log("正在处理上一批，请稍候。", "warn")
            return
        self._batch_busy = True
        snapshot = list(rows)

        def work() -> None:
            ok = 0
            for row in snapshot:
                try:
                    selection_store.add_watch(self._row_platform(row), row)
                    ok += 1
                except Exception:
                    pass

            def done() -> None:
                self._batch_busy = False
                self.log(f"已加入跟品清单 {ok} 个商品；点运行区“跟品清单”查看。", "ok")
                messagebox.showinfo("跟品清单", f"已加入 {ok} 个商品。", parent=self)

            self.after(0, done)

        threading.Thread(target=work, daemon=True, name="batch-watch").start()

    def _copy_main_image(self) -> None:
        """把选中商品的主图复制到系统剪贴板，便于直接到 1688 以图搜款。"""
        rows = self._selected_rows()
        if not rows:
            return
        row = rows[0]
        path = str(row.get("主图") or "").strip()
        if not path:
            messagebox.showinfo("没有主图", "这条商品没有采到主图；登录后重跑可补全。", parent=self)
            return
        self.log("正在复制主图…", "sub")

        def work() -> None:
            try:
                import io
                from PIL import Image
                if path.lower().startswith("http"):
                    data = imagefetch.fetch_bytes(path, timeout=6, max_bytes=8 * 1024 * 1024)
                    if not data:
                        raise RuntimeError("主图下载失败或不是有效图片")
                    im = Image.open(io.BytesIO(data)).convert("RGB")
                else:
                    im = Image.open(path).convert("RGB")
                self._set_image_clipboard(im)
                self.after(0, lambda: self.log("主图已复制到剪贴板，可直接去 1688 以图搜款。", "ok"))
            except Exception as exc:
                self.after(0, lambda: messagebox.showwarning("复制主图失败", str(exc), parent=self))

        threading.Thread(target=work, daemon=True, name="copy-main-image").start()

    @staticmethod
    def _set_image_clipboard(im) -> None:
        """用 CF_DIB 把 PIL 图片写入 Windows 系统剪贴板。"""
        import io
        import win32clipboard
        im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, "BMP")
        dib = buf.getvalue()[14:]  # 去掉 BMP 文件头，保留 DIB 位图信息+像素
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32clipboard.CF_DIB, dib)
        finally:
            win32clipboard.CloseClipboard()

    def _batch_copy_links(self) -> None:
        rows = self._selected_rows()
        links = []
        for row in rows:
            link = str(row.get("TikTok链接") or row.get("商品链接") or "").strip()
            if link:
                links.append(link)
        if not links:
            messagebox.showinfo("没有链接", "选中的商品没有可复制的链接。", parent=self)
            return
        try:
            self.clipboard_clear()
            self.clipboard_append("\n".join(links))
            self.log(f"已复制 {len(links)} 条商品链接。", "ok")
        except Exception as exc:
            messagebox.showwarning("复制失败", str(exc), parent=self)

    def _refresh_calibration_label(self) -> None:
        if not hasattr(self, "calib_var"):
            return
        try:
            stat = selection_store.outcome_stats(self.current_platform)
            info = selection_calibration.model_info(self.current_platform)
            if info.get("exists"):
                self.calib_var.set(
                    "结果 {} 条 · 已校准 {} 条 · AUC {:.2f}".format(
                        stat.get("n", 0), int(info.get("n") or 0),
                        float(info.get("auc") or 0.0)))
            else:
                left = max(0, selection_calibration.MIN_SAMPLES - int(stat.get("n", 0)))
                if left:
                    self.calib_var.set(
                        f"结果 {stat.get('n', 0)} 条 · 还差 {left} 条可校准")
                else:
                    self.calib_var.set(
                        f"结果 {stat.get('n', 0)} 条 · 样本够，可点 AI校准")
        except Exception:
            self.calib_var.set("结果台账待初始化")

    def _show_outcome_dialog(self) -> None:
        rows = self._selected_rows()
        if not rows:
            messagebox.showinfo("先选商品", "在结果表里选一个商品，再回填它的真实结果。", parent=self)
            return
        row = rows[0]
        platform = self._row_platform(row)
        key = selection_store.product_key(platform, row)
        existing = selection_store.get_outcome(platform, key) or {}

        win = tk.Toplevel(self)
        win.title("结果回填 · " + str(row.get("标题") or "未命名商品")[:36])
        win.geometry("620x520")
        win.minsize(560, 480)
        win.configure(bg=C["bg"])
        try:
            win.transient(self)
            win.grab_set()
        except Exception:
            pass

        head = tk.Frame(win, bg=C["panel"], highlightthickness=1,
                        highlightbackground=C["line"])
        head.pack(fill="x", padx=16, pady=(14, 8))
        tk.Label(head, text=str(row.get("标题") or "未命名商品"), bg=C["panel"],
                 fg=C["text"], font=_font(12, "bold"), anchor="w", justify="left",
                 wraplength=560).pack(fill="x", padx=14, pady=(10, 2))
        tk.Label(head, text=f"平台 {platform} · 商品ID {row.get('商品ID') or '-'} · "
                            "结果只存本机，用于校准 AI 分",
                 bg=C["panel"], fg=C["sub"], font=_font(8), anchor="w").pack(
            fill="x", padx=14, pady=(0, 10))

        form = tk.Frame(win, bg=C["panel"], highlightthickness=1,
                        highlightbackground=C["line"])
        form.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        form.columnconfigure(1, weight=1)

        def val_text(v: Any) -> str:
            if v in (None, "", "None"):
                return ""
            try:
                return f"{float(v):g}"
            except Exception:
                return str(v)

        advice = str(row.get("跟品建议") or "")
        default_label = existing.get("label") or (
            "值得跟" if advice in ("建议跟", "小量试") else
            "放弃" if advice == "放弃" else "一般")
        label_var = tk.StringVar(value=str(default_label))
        sales7_var = tk.StringVar(value=val_text(existing.get("sales7") or row.get("近7天销量")))
        sales14_var = tk.StringVar(value=val_text(existing.get("sales14")))
        sales30_var = tk.StringVar(value=val_text(existing.get("sales30")))
        gmv30_var = tk.StringVar(value=val_text(existing.get("gmv30")))
        profit_var = tk.StringVar(value=val_text(existing.get("profit")))
        return_var = tk.StringVar(value=val_text(existing.get("return_rate")))
        note_var = tk.StringVar(value=str(existing.get("note") or ""))

        def add_row(r: int, label: str, widget: tk.Widget, hint: str = "") -> None:
            tk.Label(form, text=label, bg=C["panel"], fg=C["sub"],
                     font=_font(9), anchor="e").grid(row=r, column=0, sticky="e",
                                                     padx=(14, 8), pady=6)
            widget.grid(row=r, column=1, sticky="ew", padx=(0, 8), pady=6)
            if hint:
                tk.Label(form, text=hint, bg=C["panel"], fg=C["sub"],
                         font=_font(7), anchor="w").grid(row=r, column=2, sticky="w",
                                                         padx=(0, 12), pady=6)

        combo = ttk.Combobox(form, textvariable=label_var, state="readonly",
                             values=("值得跟", "一般", "亏损", "放弃"))
        add_row(0, "结果标签", combo, "值得跟=成功样本")
        for r, (label, var, hint) in enumerate((
            ("7天销量", sales7_var, "可留空"),
            ("14天销量", sales14_var, "可留空"),
            ("30天销量", sales30_var, "真实出单更准"),
            ("30天GMV", gmv30_var, "RM"),
            ("实际利润", profit_var, "RM，可填负数"),
            ("退货率", return_var, "%"),
        ), 1):
            e = tk.Entry(form, textvariable=var, bg=C["panel2"], fg=C["text"],
                         relief="flat", font=_font(9), insertbackground="#101828",
                         highlightthickness=1, highlightbackground=C["line"],
                         highlightcolor=C["metal"])
            add_row(r, label, e, hint)
        note = tk.Entry(form, textvariable=note_var, bg=C["panel2"], fg=C["text"],
                        relief="flat", font=_font(9), insertbackground="#101828",
                        highlightthickness=1, highlightbackground=C["line"],
                        highlightcolor=C["metal"])
        add_row(7, "备注", note, "例如：出单 12 件 / 亏在运费")

        tk.Label(win, text="至少回填 20 条、成功/失败各 6 条，AI校准才生效；"
                           "样本越多，模型权重越高，最高只占 40%。",
                 bg=C["bg"], fg=C["sub"], font=_font(8), anchor="w",
                 justify="left", wraplength=580).pack(fill="x", padx=18, pady=(0, 4))

        foot = tk.Frame(win, bg=C["bg"])
        foot.pack(fill="x", padx=16, pady=(0, 12))
        tk.Button(foot, text="取消", command=win.destroy, bd=0, bg=C["panel"],
                  fg=C["sub"], activebackground=C["hover"], font=_font(9),
                  padx=16, pady=7, cursor="hand2").pack(side="right")
        save_btn = tk.Button(foot, text="保存结果", bd=0, bg=C["panel2"], fg="#FFFFFF",
                             activebackground=C["accent2"], font=_font(9, "bold"),
                             padx=18, pady=7, cursor="hand2")
        save_btn.pack(side="right", padx=(0, 8))

        def save() -> None:
            try:
                s7 = int(float(sales7_var.get().strip() or 0))
                s14 = int(float(sales14_var.get().strip() or 0))
                s30 = int(float(sales30_var.get().strip() or 0))
                g30 = float(gmv30_var.get().strip() or 0)
                ret = float(return_var.get().strip() or 0)
                profit_text = profit_var.get().strip()
                profit_val = float(profit_text) if profit_text else None
            except Exception:
                messagebox.showwarning("数字不对", "销量/GMV/利润/退货率请填数字；没有就留空。", parent=win)
                return
            label = label_var.get().strip() or "一般"
            success = selection_calibration.label_success(label, profit_val)
            metrics = {
                "sales7": max(0, s7), "sales14": max(0, s14),
                "sales30": max(0, s30), "gmv30": max(0.0, g30),
                "profit": float(profit_val or 0.0), "return_rate": max(0.0, ret),
            }
            feature_json = json.dumps(selection_calibration.feature_vector(row),
                                      ensure_ascii=False)
            rule_score = selection_data.num(row.get("规则分") or row.get("AI分"))
            try:
                selection_store.save_outcome(
                    platform, row, label, success, metrics, note_var.get().strip(),
                    rule_score, feature_json)
            except Exception as exc:
                messagebox.showerror("保存失败", str(exc), parent=win)
                return
            row["结果标签"] = label
            row["实际利润"] = metrics["profit"]
            self._refresh_calibration_label()
            self.log(f"已回填结果：{label} · {str(row.get('标题') or '')[:24]}", "ok")
            win.destroy()

        save_btn.configure(command=save)

    def _show_outcomes(self) -> None:
        win = tk.Toplevel(self)
        win.title("真实结果台账")
        win.geometry("1040x560")
        win.minsize(860, 440)
        win.configure(bg=C["bg"])
        tk.Label(win, text="这里只存你回填过的真实销量/利润；AI校准按当前平台读取。",
                 bg=C["bg"], fg=C["sub"], font=_font(9), anchor="w").pack(
            fill="x", padx=16, pady=(12, 6))
        wrap = tk.Frame(win, bg=C["panel"], highlightthickness=1,
                        highlightbackground=C["line"])
        wrap.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        cols = ("time", "platform", "title", "label", "success", "sales30", "profit", "note")
        tree = ttk.Treeview(wrap, columns=cols, show="headings", height=14)
        titles = {"time": "记录时间", "platform": "平台", "title": "商品",
                  "label": "结果", "success": "成功", "sales30": "30天销量",
                  "profit": "利润", "note": "备注"}
        widths = {"time": 132, "platform": 68, "title": 300, "label": 62,
                  "success": 54, "sales30": 76, "profit": 76, "note": 180}
        for c in cols:
            tree.heading(c, text=titles[c])
            tree.column(c, width=widths[c], anchor="w" if c in ("title", "note") else "center")
        ys = ttk.Scrollbar(wrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=ys.set)
        tree.pack(side="left", fill="both", expand=True)
        ys.pack(side="right", fill="y")
        id_map: Dict[str, int] = {}
        _reload_job = {"id": None}

        def _cancel_reload():
            if _reload_job["id"] is not None:
                try:
                    win.after_cancel(_reload_job["id"])
                except Exception:
                    pass
                _reload_job["id"] = None
        win.bind("<Destroy>", lambda _e: _cancel_reload())

        def reload() -> None:
            for iid in tree.get_children():
                tree.delete(iid)
            id_map.clear()
            if _reload_job["id"] is not None:
                try:
                    win.after_cancel(_reload_job["id"])
                except Exception:
                    pass

            def fetch() -> None:
                rows = selection_store.list_outcomes("", limit=2000)
                win.after(0, lambda: _drain(rows, 0))

            def _drain(rows: list, start: int, batch: int = 60) -> None:
                if not win.winfo_exists():
                    return
                end = min(len(rows), start + batch)
                for r in rows[start:end]:
                    iid = tree.insert("", "end", values=(
                        str(r.get("updated_at") or "")[:16],
                        selection_data.PLATFORMS.get(str(r.get("platform")), {}).get("name", str(r.get("platform") or "")),
                        str(r.get("title") or "")[:60],
                        str(r.get("label") or ""),
                        "是" if int(r.get("success") or 0) else "否",
                        r.get("sales30") or 0,
                        r.get("profit") or 0,
                        str(r.get("note") or "")[:40],
                    ))
                    id_map[iid] = int(r.get("id") or 0)
                if end < len(rows):
                    _reload_job["id"] = win.after(0, lambda: _drain(rows, end, batch))
                else:
                    _reload_job["id"] = None
            threading.Thread(target=fetch, daemon=True, name="reload-outcomes").start()
        reload()

        foot = tk.Frame(win, bg=C["bg"])
        foot.pack(fill="x", padx=16, pady=(0, 12))
        tk.Button(foot, text="关闭", command=win.destroy, bd=0, bg=C["panel"],
                  fg=C["sub"], activebackground=C["hover"], font=_font(9),
                  padx=16, pady=7, cursor="hand2").pack(side="right")

        def export() -> None:
            def work() -> None:
                try:
                    path = selection_store.export_outcomes("")
                    def done() -> None:
                        if win.winfo_exists():
                            messagebox.showinfo("已导出", path, parent=win)
                    win.after(0, done)
                except Exception as exc:
                    def fail() -> None:
                        if win.winfo_exists():
                            messagebox.showerror("导出失败", str(exc), parent=win)
                    win.after(0, fail)
            threading.Thread(target=work, daemon=True, name="export-outcomes").start()

        def remove() -> None:
            sel = tree.selection()
            if not sel:
                return
            if not messagebox.askyesno("删除结果", "删除选中的真实结果？校准模型不会自动重训。",
                                       parent=win):
                return
            ids = [id_map.get(iid) for iid in sel if id_map.get(iid)]

            def work() -> None:
                try:
                    selection_store.delete_outcomes(ids)
                    def done() -> None:
                        if win.winfo_exists():
                            reload()
                            self._refresh_calibration_label()
                    win.after(0, done)
                except Exception as exc:
                    def fail() -> None:
                        if win.winfo_exists():
                            messagebox.showwarning("删除失败", str(exc), parent=win)
                    win.after(0, fail)
            threading.Thread(target=work, daemon=True, name="delete-outcomes").start()

        tk.Button(foot, text="导出 CSV", command=export, bd=0, bg=C["panel2"],
                  fg="#FFFFFF", activebackground=C["accent2"], font=_font(9),
                  padx=16, pady=7, cursor="hand2").pack(side="right", padx=(0, 8))
        tk.Button(foot, text="删除选中", command=remove, bd=0, bg=C["danger_bg"],
                  fg=C["err"], activebackground=C["panel2"], font=_font(9),
                  padx=14, pady=7, cursor="hand2").pack(side="right", padx=(0, 8))

    def _run_calibration(self) -> None:
        if getattr(self, "_calib_busy", False):
            self.log("校准模型正在训练中，请稍候。", "warn")
            return
        self._calib_busy = True
        self.log("正在训练校准模型…", "sub")

        def work() -> None:
            try:
                report = selection_calibration.train(self.current_platform)
            except selection_calibration.CalibrationError as exc:
                self.after(0, lambda: self._calib_done(None, str(exc), "warn"))
                return
            except Exception as exc:
                self.after(0, lambda: self._calib_done(None, str(exc), "error"))
                return
            self.after(0, lambda: self._calib_done(report, None, None))

        threading.Thread(target=work, name="calibration-train", daemon=True).start()

    def _calib_done(self, report, msg: Optional[str], level: Optional[str]) -> None:
        self._calib_busy = False
        if msg is not None:
            kind = level or "error"
            if kind == "warn":
                messagebox.showwarning("还不能校准", msg, parent=self)
            else:
                messagebox.showerror("校准失败", msg, parent=self)
            return
        # 用新模型重算当前结果表；历史数据不重训，只重算显示分。
        def _rejudge() -> None:
            try:
                for row in self._all_rows:
                    row.update(selection_data.ai_judge(row))
                self.after(0, self._refresh_tree)
            except Exception:
                pass
        threading.Thread(target=_rejudge, name="rejudge", daemon=True).start()
        self._refresh_calibration_label()
        top = "、".join(f"{x['name']} {x['weight']:+.2f}" for x in report.get("top_features", []))
        lines = [
            f"样本：{report['n']} 条（成功 {report['pos']} / 失败 {report['neg']}）",
            f"AUC：{report['auc']:.2f} · 准确率：{report['accuracy']:.2f}",
            f"混合权重：规则 {report['rule_weight']:.0%} + 结果模型 {report['model_weight']:.0%}",
            f"主要特征：{top or '无'}",
            f"模型文件：{report['model_path']}",
            "",
            "样本越多，结果模型权重越高（最高 40%）；20 条只是起步，不要用它替代人工核价。",
        ]
        self.log(f"AI校准完成：{report['n']} 条结果，AUC {report['auc']:.2f}", "ok")
        messagebox.showinfo("AI校准完成", "\n".join(lines), parent=self)

    def _batch_export_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        if self._batch_busy:
            self.log("正在处理上一批，请稍候。", "warn")
            return
        self._batch_busy = True
        snapshot = list(rows)

        def work() -> None:
            try:
                import csv
                path = selection_data.OUTPUT_DIR / f"选品_选中_{time.strftime('%Y%m%d_%H%M%S')}.csv"
                path.parent.mkdir(parents=True, exist_ok=True)
                keys = []
                for row in snapshot:
                    for k in row.keys():
                        if k not in keys:
                            keys.append(k)
                with path.open("w", newline="", encoding="utf-8-sig") as f:
                    w = csv.DictWriter(f, fieldnames=keys)
                    w.writeheader()
                    for row in snapshot:
                        w.writerow({k: selection_data.csv_cell(row.get(k, "")) for k in keys})

                def done() -> None:
                    self._batch_busy = False
                    self.log(f"已导出选中 {len(snapshot)} 条：" + str(path), "ok")
                    messagebox.showinfo("已导出", str(path), parent=self)

                self.after(0, done)
            except Exception as exc:
                def fail() -> None:
                    self._batch_busy = False
                    messagebox.showerror("导出失败", str(exc), parent=self)
                self.after(0, fail)

        threading.Thread(target=work, daemon=True, name="export-selected").start()

    # ------------------------------------------------------------ 商品详情
    def _open_product_detail(self, row: Dict[str, Any]) -> None:
        """双击商品打开完整详情：人气、成交渠道、投流、增长、SKU、简介、TK 入口。"""
        if not row:
            return
        from tkinter import ttk as _ttk

        win = tk.Toplevel(self)
        win.title("商品详情 · " + str(row.get("标题") or "未命名商品")[:40])
        win.geometry("1000x800")
        win.minsize(900, 700)
        win.configure(bg=C["bg"])
        try:
            win.transient(self)
            win.lift()
        except Exception:
            pass

        def money(v: Any) -> str:
            n = selection_data.num(v)
            if not n:
                return "—"
            return f"RM {n:,.2f}" if n < 100000 else f"RM {n:,.0f}"

        def integer(v: Any) -> str:
            n = selection_data.num(v)
            return "—" if not n else f"{int(n):,}"

        def text(v: Any, default: str = "—") -> str:
            s = str(v or "").strip()
            return s if s else default

        def launch_text(v: Any) -> str:
            s = str(v or "").strip()
            if not s:
                return "—"
            m = re.search(r"\d{4}-\d{2}-\d{2}", s)
            return m.group(0) if m else s

        def card(master, title: str, accent: str = C["panel2"]) -> tk.Frame:
            f = tk.Frame(master, bg=C["panel"], highlightthickness=1,
                         highlightbackground=C["line"], bd=0)
            f.pack(fill="x", pady=(0, 10))
            tk.Frame(f, bg=accent, height=3).pack(fill="x")
            tk.Label(f, text=title, bg=C["panel"], fg=accent,
                     font=_font(9, "bold"), anchor="w").pack(fill="x", padx=14, pady=(9, 2))
            return f

        head = tk.Frame(win, bg=C["panel"], highlightthickness=1,
                        highlightbackground=C["line"])
        head.pack(fill="x", padx=16, pady=(14, 8))
        thumb_box = tk.Frame(head, bg=C["panel2"], width=190, height=190)
        thumb_box.pack(side="left", padx=14, pady=14)
        thumb_box.pack_propagate(False)
        thumb = tk.Label(thumb_box, text="主图\n加载中", bg=C["panel2"], fg=C["sub"],
                         font=_font(9), justify="center")
        thumb.pack(fill="both", expand=True)

        right = tk.Frame(head, bg=C["panel"])
        right.pack(side="left", fill="both", expand=True, padx=(2, 14), pady=12)
        tk.Label(right, text=text(row.get("标题"), "（标题未识别）"), bg=C["panel"],
                 fg=C["text"], font=_font(14, "bold"), anchor="w", justify="left",
                 wraplength=700).pack(fill="x")
        meta = (f"{text(row.get('店铺'))} · {text(row.get('类目'))} · "
                f"{text(row.get('国家/地区'))} · {text(row.get('榜单'))}")
        tk.Label(right, text=meta, bg=C["panel"], fg=C["sub"], font=_font(9),
                 anchor="w", justify="left", wraplength=700).pack(fill="x", pady=(5, 8))
        price_line = tk.Frame(right, bg=C["panel"])
        price_line.pack(fill="x", pady=(0, 8))
        tk.Label(price_line, text=money(row.get("售价下限")), bg=C["panel"],
                 fg=C["err"], font=_font(18, "bold")).pack(side="left")
        if selection_data.num(row.get("售价上限")) > selection_data.num(row.get("售价下限")):
            tk.Label(price_line, text="– " + money(row.get("售价上限")), bg=C["panel"],
                     fg=C["err"], font=_font(12, "bold")).pack(side="left", padx=5)
        tk.Label(price_line, text=f"排名 {integer(row.get('排名'))}", bg=C["hover"],
                 fg=C["accent"], font=_font(8, "bold"), padx=8, pady=3).pack(side="left", padx=12)

        btns = tk.Frame(right, bg=C["panel"])
        btns.pack(fill="x", pady=(2, 0))
        tk_url = str(row.get("TikTok链接") or row.get("商品链接") or "")

        def open_tk() -> None:
            if tk_url:
                self._open_url(tk_url)
            else:
                messagebox.showinfo("没有链接", "这条商品没有可打开的 TikTok / 商品链接。", parent=win)

        tk.Button(btns, text="打开 TikTok 商品主页", command=open_tk,
                  bg=C["panel2"], fg="#FFFFFF", activebackground=C["accent2"],
                  activeforeground="#FFFFFF", bd=0, font=_font(9), padx=12, pady=6,
                  cursor="hand2").pack(side="left", padx=(0, 8))
        tk.Button(btns, text="投流分析", command=lambda: self._open_ad_analysis(row, win),
                  bg=C["hover"], fg=C["accent"], activebackground=C["hover"],
                  activeforeground=C["accent"], bd=0, font=_font(9), padx=12, pady=6,
                  cursor="hand2").pack(side="left", padx=(0, 8))
        tk.Button(btns, text="抓评论", command=lambda: self._detail_fetch_comments(row, win),
                  bg=C["panel2"], fg=C["ok"], activebackground=C["panel2"],
                  activeforeground=C["ok"], bd=0, font=_font(9), padx=12, pady=6,
                  cursor="hand2").pack(side="left")

        # 主图异步加载，不阻塞窗口
        def load_img() -> None:
            path = str(row.get("主图") or "").strip()
            if not path:
                return
            try:
                from PIL import Image, ImageTk
                import io
                if path.lower().startswith("http"):
                    data = imagefetch.fetch_bytes(path, timeout=6, max_bytes=8 * 1024 * 1024)
                    if not data:
                        raise RuntimeError("图片下载失败或不是有效图片")
                    im = Image.open(io.BytesIO(data)).convert("RGB")
                else:
                    im = Image.open(path).convert("RGB")
                im.thumbnail((178, 178))
                photo = ImageTk.PhotoImage(im)
                win._detail_photo = photo  # type: ignore[attr-defined]
                win.after(0, lambda: thumb.configure(image=photo, text=""))
            except Exception:
                win.after(0, lambda: thumb.configure(text="主图\n暂不可用"))

        if str(row.get("主图") or "").strip():
            threading.Thread(target=load_img, name="main-image", daemon=True).start()

        body = tk.Frame(win, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        left = tk.Frame(body, bg=C["bg"])
        left.pack(side="left", fill="both", expand=True, padx=(0, 8))
        right_col = tk.Frame(body, bg=C["bg"], width=360)
        right_col.pack(side="right", fill="y")
        right_col.pack_propagate(False)

        # 人气 / 销量 / GMV
        kf = card(left, "核心指标 · 详情页实际值", C["metal"])
        grid = tk.Frame(kf, bg=C["panel"])
        grid.pack(fill="x", padx=10, pady=(0, 10))
        # 估算利润：历史库无此字段时显示 —，不臆造。
        _margin_v = row.get("估算净利率")
        _margin_txt = (f"{selection_data.num(_margin_v) * 100:.1f}%"
                       if _margin_v not in ("", None) else "—")
        _profit_v = row.get("估算单件净利")
        _profit_txt = money(_profit_v) if _profit_v not in ("", None) else "—"
        items = (
            ("人气指标", text(row.get("人气指标")), "详情页返回的热度/人气"),
            ("总销量", integer(row.get("总销量")), "累计"),
            ("总 GMV", money(row.get("总GMV") or row.get("总销售额")), "累计成交"),
            ("近 7 天销量", integer(row.get("近7天销量")), "榜单/详情 7 天口径"),
            ("近 7 天销售额", money(row.get("近7天销售额")), "7 天成交"),
            ("带货达人", integer(row.get("关联达人")), "关联达人数"),
            ("带货视频", integer(row.get("视频数")), "视频数量"),
            ("评论数", integer(row.get("评论数")), "商品评论"),
            ("SKU", integer(row.get("SKU数")), "规格数量"),
            ("评分", text(row.get("评分")), "商品评分"),
            ("上架时间", launch_text(row.get("上架时间")), "详情页上架日期"),
            ("佣金率", text(row.get("佣金比例")), "达人佣金"),
            ("估算净利率", _margin_txt, "成本率假设·非真实采购价"),
            ("估算单件净利", _profit_txt, "MYR/单·估算"),
        )
        for i, (label, value, note) in enumerate(items):
            cell = tk.Frame(grid, bg=C["panel2"], highlightthickness=1,
                            highlightbackground=C["line"])
            cell.grid(row=i // 3, column=i % 3, sticky="nsew", padx=4, pady=4)
            grid.grid_columnconfigure(i % 3, weight=1)
            tk.Label(cell, text=label, bg=C["panel2"], fg=C["sub"], font=_font(8),
                     anchor="w").pack(fill="x", padx=10, pady=(8, 0))
            tk.Label(cell, text=value, bg=C["panel2"], fg=C["text"],
                     font=_font(13, "bold"), anchor="w").pack(fill="x", padx=10)
            tk.Label(cell, text=note, bg=C["panel2"], fg=C["sub"], font=_font(7),
                     anchor="w").pack(fill="x", padx=10, pady=(0, 7))

        # 成交渠道
        ch = card(left, "成交渠道占比 · 商品卡 / 店铺自营 / 达人分销", C["panel2"])
        shares = (
            ("商品卡", selection_data.num(row.get("商品卡占比")), C["metal"]),
            ("店铺自营", selection_data.num(row.get("店铺自营占比")), C["panel2"]),
            ("达人分销", selection_data.num(row.get("达人分销占比")), "#9A6414"),
        )
        total_share = sum(v for _, v, _ in shares)
        if str(row.get("成交占比可信")) == "0" or total_share <= 0:
            tk.Label(ch, text="FastMoss 当前返回的是占位图/未返回，未采信；不编造比例。",
                     bg=C["panel"], fg=C["warn"], font=_font(9), anchor="w",
                     wraplength=520, justify="left").pack(fill="x", padx=14, pady=(0, 12))
        else:
            for name, val, color in shares:
                rowf = tk.Frame(ch, bg=C["panel"])
                rowf.pack(fill="x", padx=14, pady=4)
                tk.Label(rowf, text=name, bg=C["panel"], fg=C["sub"], font=_font(9),
                         width=8, anchor="w").pack(side="left")
                track = tk.Frame(rowf, bg=C["panel2"], height=10)
                track.pack(side="left", fill="x", expand=True, padx=8)
                fill = tk.Frame(track, bg=color, height=10)
                fill.place(relx=0, rely=0, relwidth=max(0.0, min(1.0, val / 100.0)),
                           relheight=1)
                tk.Label(rowf, text=f"{val:.1f}%", bg=C["panel"], fg=C["text"],
                         font=_font(9, "bold"), width=7, anchor="e").pack(side="right")
            tk.Label(ch, text="说明：占比只按详情页真实返回值展示；可信标记为 0 时不采信。",
                     bg=C["panel"], fg=C["sub"], font=_font(8), anchor="w").pack(
                fill="x", padx=14, pady=(2, 10))

        # 投流
        ad = card(left, "投流分析", "#0891B2")
        ad_items = (
            ("广告流量占比", (f"{selection_data.num(row.get('广告流量占比')):.1f}%"
                             if selection_data.num(row.get("广告流量占比")) else "—")),
            ("广告消耗", text(row.get("广告消耗"))),
            ("广告 ROI", text(row.get("广告ROI"))),
            ("广告曝光", text(row.get("广告曝光"))),
        )
        adrow = tk.Frame(ad, bg=C["panel"])
        adrow.pack(fill="x", padx=12, pady=(0, 8))
        for label, value in ad_items:
            box = tk.Frame(adrow, bg=C["panel2"])
            box.pack(side="left", fill="x", expand=True, padx=3)
            tk.Label(box, text=label, bg=C["panel2"], fg=C["sub"], font=_font(8)).pack(pady=(6, 0))
            tk.Label(box, text=value, bg=C["panel2"], fg=C["text"],
                     font=_font(11, "bold")).pack(pady=(0, 6))
        tk.Label(ad, text="勾选「同时采投流分析」后，流水线会额外打开投流页签；没有返回就留空。",
                 bg=C["panel"], fg=C["sub"], font=_font(8), anchor="w",
                 wraplength=520, justify="left").pack(fill="x", padx=14, pady=(0, 10))

        # 增长 & 价格
        gcard = card(left, "增长与价格趋势", "#059669")
        total_sales = selection_data.num(row.get("总销量"))
        s7 = selection_data.num(row.get("近7天销量"))
        if total_sales and s7:
            ratio = s7 / total_sales
            if ratio >= 0.15:
                growth = f"增长很快：近 7 天销量占总销量 {ratio:.1%}，处于放量期。"
            elif ratio >= 0.03:
                growth = f"稳定增长：近 7 天销量占总销量 {ratio:.1%}，节奏正常。"
            else:
                growth = f"增长偏慢：近 7 天销量只占总销量 {ratio:.1%}，更像长尾款。"
        else:
            growth = "数据不足：缺少 7 天销量或总销量，不能判断稳定性（不编造）。"
        delta = selection_data.num(row.get("总销量增量"))
        if delta:
            growth += f" 最近一次采集总销量增量 {int(delta):+,}。"
        tk.Label(gcard, text=growth, bg=C["panel"], fg=C["sub"], font=_font(9),
                 anchor="w", justify="left", wraplength=530).pack(fill="x", padx=14, pady=(0, 6))
        pmin, pmax = selection_data.num(row.get("售价下限")), selection_data.num(row.get("售价上限"))
        prev = selection_data.num(row.get("上次售价下限"))
        change = selection_data.num(row.get("售价变化"))
        if prev and pmin:
            trend = f"上次 {money(prev)} → 本次 {money(pmin)}，变化 {change:+.2f}。"
        elif pmin:
            trend = "这是首次采集，暂无历史价；同一商品第二次采集后自动生成价格趋势。"
        else:
            trend = "没有返回价格，无法判断趋势。"
        tk.Label(gcard, text="价格趋势：" + trend, bg=C["panel"], fg=C["sub"],
                 font=_font(9), anchor="w", justify="left", wraplength=530).pack(
            fill="x", padx=14, pady=(0, 10))

        # 右侧：简介 / 评论 / 风险
        intro = card(right_col, "商品简介 / SKU", "#0F766E")
        tk.Label(intro, text=text(row.get("商品简介"), "详情页没有返回商品简介。"),
                 bg=C["panel"], fg=C["sub"], font=_font(9), anchor="w",
                 justify="left", wraplength=320).pack(fill="x", padx=12, pady=(0, 4))
        tk.Label(intro, text=f"SKU 数量：{integer(row.get('SKU数'))}　库存：{text(row.get('库存'))}",
                 bg=C["panel"], fg=C["sub"], font=_font(8), anchor="w").pack(
            fill="x", padx=12, pady=(0, 10))

        cm = card(right_col, "TikTok 评论", "#E11D48")
        good_lbl = tk.Label(cm, text="好评：" + text(row.get("好评摘要"), "未采集"),
                            bg=C["panel"], fg=C["ok"], font=_font(9), anchor="w",
                            justify="left", wraplength=320)
        good_lbl.pack(fill="x", padx=12)
        bad_lbl = tk.Label(cm, text="差评：" + text(row.get("差评摘要"), "未采集"),
                           bg=C["panel"], fg=C["err"], font=_font(9), anchor="w",
                           justify="left", wraplength=320)
        bad_lbl.pack(fill="x", padx=12, pady=(4, 6))
        note_lbl = tk.Label(cm, text="点上方「抓评论」打开 TikTok 商品主页；无评论就写“无”。",
                            bg=C["panel"], fg=C["sub"], font=_font(8), anchor="w",
                            justify="left", wraplength=320)
        note_lbl.pack(fill="x", padx=12, pady=(0, 8))
        win._comment_labels = (good_lbl, bad_lbl, note_lbl)  # type: ignore[attr-defined]

        risk = card(right_col, "数据可信度 / 风险", "#9A6414")
        risk_text = text(row.get("风险提示"), "无风险提示")
        tk.Label(risk, text=risk_text, bg=C["panel"], fg=C["sub"], font=_font(9),
                 anchor="w", justify="left", wraplength=320).pack(fill="x", padx=12)
        tk.Label(risk, text=f"采集方式：{text(row.get('采集方式'))}　可信度：{text(row.get('数据可信度'))}",
                 bg=C["panel"], fg=C["sub"], font=_font(8), anchor="w").pack(
            fill="x", padx=12, pady=(4, 8))

        foot = tk.Frame(win, bg=C["bg"])
        foot.pack(fill="x", padx=16, pady=(0, 12))
        tk.Button(foot, text="关闭", command=win.destroy, bg=C["panel"], fg=C["sub"],
                  activebackground=C["hover"], bd=1, relief="solid", font=_font(9),
                  padx=18, pady=7, cursor="hand2").pack(side="right")
        return win

    def _open_ad_analysis(self, row: Dict[str, Any], parent) -> None:
        url = str(row.get("商品链接") or "")
        if url:
            self._open_url(url)
            messagebox.showinfo(
                "投流分析",
                "已打开 FastMoss 商品详情。若页面有「投流分析」页签，可在这里查看；\n"
                "下次跑流水线前勾选「同时采投流分析」，采集端会自动把数据写入详情。",
                parent=parent)
        else:
            messagebox.showinfo("没有商品链接", "这条数据没有可打开的商品链接。", parent=parent)

    def _detail_fetch_comments(self, row: Dict[str, Any], win) -> None:
        url = str(row.get("TikTok链接") or row.get("商品链接") or "")
        labels = getattr(win, "_comment_labels", None)
        if not url or not labels:
            messagebox.showinfo("没有链接", "这条商品没有可打开的 TikTok / 商品链接。", parent=win)
            return
        good_lbl, bad_lbl, note_lbl = labels
        note_lbl.configure(text="正在打开 TikTok 商品主页并尝试读取评论…", fg=C["warn"])

        def work() -> None:
            try:
                st = browser().new_tab(url, activate=True)
                time.sleep(2.5)
                text = (browser().text(limit=24000).get("text") or "")
                lines = [x.strip() for x in text.splitlines() if x.strip()]
                if any(k in text for k in ("暂无评论", "还没有评论", "No reviews", "0 条评论")):
                    good, bad = "无（页面显示没有评论）", "无（页面显示没有评论）"
                else:
                    good = "；".join([x for x in lines if ("好评" in x or "positive" in x.lower())][:3])
                    bad = "；".join([x for x in lines if ("差评" in x or "negative" in x.lower())][:3])
                    if not good and not bad:
                        good = "未读到结构化好评（可能未登录或被页面拦截）"
                        bad = "未读到结构化差评（可能未登录或被页面拦截）"
                def apply() -> None:
                    good_lbl.configure(text="好评：" + (good or "未采集"))
                    bad_lbl.configure(text="差评：" + (bad or "未采集"))
                    note_lbl.configure(text="已尝试读取；以 TikTok 页面实际内容为准。", fg=C["sub"])
                win.after(0, apply)
            except Exception as exc:
                def fail() -> None:
                    note_lbl.configure(text=f"抓评论失败：{exc}", fg=C["err"])
                win.after(0, fail)

        threading.Thread(target=work, name="comment-fetch", daemon=True).start()

    def _open_url(self, url: str) -> None:
        """打开外链：后台线程起内置浏览器（首启 2~4 秒不再冻界面），失败退系统浏览器。"""
        url = str(url or "").strip()
        if not url:
            messagebox.showinfo("没有链接", "这条商品没有可打开的链接。", parent=self)
            return
        # 只放行 http/https/本地文件；拦截 javascript:/data: 等非导航协议，避免脏数据误开。
        low = url.lower()
        if not (low.startswith("http://") or low.startswith("https://")
                or low.startswith("file://") or os.path.isfile(url)):
            self.log(f"链接协议不可打开，已拦截：{url[:60]}", "warn")
            return

        def work():
            err = None
            try:
                r = browser().open(url, wait=18)
                if r.get("ok"):
                    self.after(0, lambda: self.log("已用内置浏览器打开链接。", "ok"))
                    return
                err = str(r.get("error") or "内置浏览器没起来")
            except Exception as exc:
                err = str(exc)
            try:
                import webbrowser
                webbrowser.open(url)
                self.after(0, lambda: self.log("内置浏览器不可用，已用系统浏览器打开。", "warn"))
            except Exception as exc2:
                app_log.error("外链打开", exc2, url)
                e2 = str(exc2)
                self.after(0, lambda: self.log(f"打开网页失败：{e2}（内置：{err}）", "warn"))

        threading.Thread(target=work, daemon=True, name="open-url").start()

    def _open_1688(self) -> None:
        """右上角 1688 入口：用系统浏览器打开 1688 官网（保留采购站登录态）。"""
        try:
            import webbrowser
            webbrowser.open("https://www.1688.com/")
        except Exception as exc:
            self.log(f"打开 1688 失败：{exc}", "warn")

    def _export(self) -> None:
        if not self.rows:
            messagebox.showinfo("没有数据", "先跑一段流水线再导出。", parent=self)
            return
        meta = self.run_meta or {"platform": self.current_platform}
        platform = str(meta.get("platform") or self.current_platform)

        def work() -> None:
            try:
                history = selection_store.export_history(platform)
            except Exception as exc:
                history = None
                app_log.warn("观测历史导出", exc)

            def apply() -> None:
                if history is not None:
                    self.export_info["history_csv"] = history
                    self.log("观测历史：" + history)
                messagebox.showinfo(
                    "已导出",
                    "本次：\n" + self.export_info.get("csv", "") +
                    "\n\n持续更新总表：\n" + self.export_info.get("latest_csv", "") +
                    "\n\n观测历史：\n" + self.export_info.get("history_csv", "（未生成）"),
                    parent=self)

            self.after(0, apply)

        self._auto_export(on_done=lambda: threading.Thread(
            target=work, daemon=True, name="export-history").start())

    def _open_output(self) -> None:
        path = selection_data.OUTPUT_DIR
        path.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(path))
        except Exception:
            subprocess.Popen(["explorer", str(path)])

    # ------------------------------------------------------------ 导航
    def _toggle_geometry(self) -> None:
        try:
            sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
            if self.winfo_width() < int(sw * 0.9):
                self.geometry(f"{max(1040, sw - 40)}x{max(680, sh - 80)}+20+20")
                if getattr(self, "expand_btn", None):
                    self.expand_btn.configure(text="还原窗口")
            else:
                self.geometry(self._target_geometry)
                if getattr(self, "expand_btn", None):
                    self.expand_btn.configure(text="展开窗口")
        except Exception:
            pass

    def _back_home(self) -> None:
        if self.worker and self.worker.is_alive():
            messagebox.showwarning("流水线还在跑", "先点停止或等它跑完，再回工作台。", parent=self)
            return
        self._open_web_page("home")
        self._kb_index = -1
        try:
            self._veil.lift()
        except Exception:
            pass
        # 回来时重建首页，KPI 和 FastMoss 状态都按最新数据刷新；
        # 新首页先在旧页下面画好再翻上来，中间不会露出残缺画面。
        # 画布还在就直接复用：整块 Canvas 重建是回主页那一下卡顿的主要开销。
        reuse = False
        try:
            reuse = bool(self.home is not None and self.home.winfo_exists())
        except Exception:
            reuse = False
        if reuse:
            self._metrics_cache = None
            self._metrics_ts = 0.0
            self._fm_cache = None
            self._fm_ts = 0.0
            self._home_dirty = True
        else:
            self._build_home()
        try:
            self.update_idletasks()
            self._home_dirty = True
            self._draw_home_now()
        except Exception:
            pass
        try:
            self.home.tkraise()
        except Exception:
            pass

    def _keep_geometry(self) -> None:
        """切页时窗口不许自己挪窝：几何一旦定下就钉住，只有用户手动拉伸才更新。"""
        try:
            target = str(getattr(self, "_target_geometry", "") or "")
            if target and self.geometry() != target:
                self.geometry(target)
        except Exception:
            pass

    def _remember_geometry(self) -> None:
        try:
            if str(self.state()) == "iconic":
                return  # 最小化时 geometry() 是假值，存下来下次就还原不出窗口
            self.app._workbench_geometry = self.geometry()
        except Exception:
            pass

    def _close(self) -> None:
        # 点叉即退：先 withdraw 隐藏窗口；宿主释放、浏览器关闭、流水线中止、线程池
        # 与子进程清理全部丢后台 daemon 线程，主线程不弹确认框、不 join 等待，直接销毁。
        try:
            self.withdraw()
        except Exception:
            pass
        try:
            cursor_layer.detach()
        except Exception:
            pass
        try:
            self.stop_event.set()
        except Exception:
            pass

        def _close_bg():
            try:
                if self.worker and self.worker.is_alive():
                    try:
                        self.worker.join(timeout=3)
                    except Exception:
                        pass
                try:
                    browser().close()
                except Exception:
                    pass
                # 根窗 App 侧服务停止（程序内 destroy 不会再走 App._on_close，这里兜底）
                try:
                    _app = getattr(self, "app", None)
                    if _app is not None:
                        try:
                            _app.abort.set()
                        except Exception:
                            pass
                        if getattr(_app, "debug", None):
                            try:
                                _app.debug.stop()
                            except Exception:
                                pass
                        if getattr(_app, "gateway", None):
                            try:
                                _app.gateway.stop()
                            except Exception:
                                pass
                        if getattr(_app, "ollama", None):
                            try:
                                _app.ollama.stop()
                            except Exception:
                                pass
                except Exception:
                    pass
                try:
                    from . import proc_util
                    from .config import ROOT
                    proc_util.kill_root_tree(str(ROOT), None, self_pid=os.getpid())
                except Exception:
                    pass
                try:
                    from . import web_shell
                    web_shell.shutdown(self)
                except Exception:
                    pass
                try:
                    from .frame_clock import shutdown_all
                    shutdown_all()
                except Exception:
                    pass
            except Exception:
                pass

        try:
            threading.Thread(target=_close_bg, name="wb-close-bg", daemon=True).start()
        except Exception:
            pass
        try:
            if getattr(self, "_thumb_pool", None) is not None:
                self._thumb_pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        # 集中取消残留 after 定时器，避免窗口销毁后泵/动效空转占用 CPU
        for _jattr in ("_thumb_job", "_prod_thumb_job", "_prod_drain_job",
                       "_tree_drain_job", "_dash_anim_job", "_home_draw_job",
                       "_home_preview_job", "_search_job", "_log_see_job", "_log_flush_job",
                       "_cursor_idle_job", "_redraw_job", "_rail_draw_job",
                       "_wheel_job"):
            try:
                _job = getattr(self, _jattr, None)
                if _job:
                    self.after_cancel(_job)
                    setattr(self, _jattr, None)
            except Exception:
                pass
        try:
            self._remember_geometry()
        except Exception:
            pass
        try:
            self.app.destroy()
        except Exception:
            pass
        self.destroy()

    # ------------------------------------------------------------ 网页回灌
    def _sync_web_hydrate(self) -> None:
        """内存行变化后，若当前正打开选品 / 商品库静态稿，重新回灌一次。"""
        try:
            from . import web_shell
            web_shell.refresh_hydrate(self)
        except Exception:
            pass

    # ------------------------------------------------------------ 日志
    def log(self, text: str, level: str = "info") -> None:
        if not hasattr(self, "log_text"):
            return
        try:
            if threading.current_thread() is not threading.main_thread():
                self._ui_post(lambda t=text, l=level: self._enqueue_log(t, l))
                return
            self._enqueue_log(text, level)
        except Exception:
            pass

    def _enqueue_log(self, text: str, level: str) -> None:
        self._log_buf.append((text, level))
        # 极端洪峰下攒满就立刻 flush 一批，避免缓冲无限膨胀
        if len(self._log_buf) > 200:
            self._flush_log()
            return
        if not self._log_flush_job:
            self._log_flush_job = self.after(30, self._flush_log)

    def _flush_log(self) -> None:
        self._log_flush_job = None
        if not getattr(self, "log_text", None):
            self._log_buf.clear()
            return
        batch = self._log_buf[:]
        self._log_buf.clear()
        if not batch:
            return
        try:
            self.log_text.configure(state="normal")
            stamp = time.strftime("%H:%M:%S")
            for text, level in batch:
                tag = level if level in ("warn", "error", "ok") else ()
                self.log_text.insert("end", f"[{stamp}] {text}\n", tag)
            if not getattr(self, "_log_see_job", None):
                self._log_see_job = self.after(40, self._scroll_log)
            self.log_text.configure(state="disabled")
        except Exception:
            pass

    def _sync_log_follow(self) -> None:
        """按当前是否贴底更新跟随态：上翻暂停自动滚动，回到底再恢复。"""
        try:
            self._log_follow = self.log_text.yview()[1] >= 0.98
        except Exception:
            pass

    def _scroll_log(self) -> None:
        self._log_see_job = None
        try:
            if not self._log_follow:
                # 回看期间不抢视线；行裁推迟到回到底再做，避免把用户视线顶走
                return
            self.log_text.see("end")
            lines = int(self.log_text.index("end-1c").split(".")[0])
            if lines > 1400:
                self.log_text.delete("1.0", "201.0")
        except Exception:
            pass


def open_workbench(app: tk.Misc) -> Workbench:
    return Workbench(app)



