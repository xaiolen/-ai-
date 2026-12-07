# -*- coding: utf-8 -*-
"""Canvas 自绘虚拟表格：只画可视那几行，给大表换来 60 帧的滚动。

为什么不用 ttk.Treeview：Tk 的 Treeview 任何一次变化都要重画整屏可见格，
9 列 × 13 行的成本固定 27~33ms（约 30 帧），跟总行数无关，改不动。这里把表格
摊到 Canvas 上：每行是「1 个底色块 + 1 张缩略图 + N 段文字」，滚动时只改可见
那十几行的内容，其余一律不动，单帧目标 3~6ms。

对外尽量按 ttk.Treeview 的用法实现（insert / item / delete / selection / heading /
column / displaycolumns / tag_configure / identify_* / bind / yview / xview），
现有 selection_ui 的调用可以原样搬过来。
"""
from __future__ import annotations

import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import smooth_scroll as smooth

__all__ = ["VirtualTable"]


def _as_list(seq) -> List[str]:
    if seq is None:
        return []
    if isinstance(seq, str):
        return seq.split()
    return [str(x) for x in seq]


class VirtualTable(tk.Frame):
    """虚拟滚动表格（Canvas 自绘），API 贴近 ttk.Treeview 的子集。"""

    def __init__(self, master=None, columns: Sequence[str] = (), show: str = "tree headings",
                 height: int = 16, selectmode: str = "extended", style: str = "Tech.Treeview",
                 rowheight: int = 52, headheight: int = 36, font=None,
                 select_bg: str = "#2E6E7E", grid_color: str = "#173744", **kw):
        super().__init__(master, bg=kw.pop("bg", "#0A1A24"), highlightthickness=0, bd=0)
        self._cols: List[str] = [str(c) for c in columns]
        self._col_idx: Dict[str, int] = {k: i for i, k in enumerate(self._cols)}
        self._shown: List[str] = list(self._cols)
        self._widths: Dict[str, int] = {k: 90 for k in self._cols}
        self._widths["#0"] = 80
        self._anchors: Dict[str, str] = {k: "center" for k in self._cols}
        self._anchors["#0"] = "center"
        self._heads: Dict[str, str] = {k: k for k in self._cols}
        self._heads["#0"] = ""
        self._order: List[str] = []
        self._rows: Dict[str, Dict[str, Any]] = {}
        self._tags: Dict[str, Dict[str, str]] = {}
        self._sel: List[str] = []
        self._sel_set = set()
        self._focus = ""
        self._seq = 0
        self._rowh = int(rowheight)
        self._headh = int(headheight)
        self._sel_bg = select_bg
        self._grid_color = grid_color
        self._style_name = style
        self._yscrollcommand = None
        self._xscrollcommand = None
        self._binds: Dict[str, List[Any]] = {}
        self._evt_area = "body"
        self._text_cache: Dict[Tuple[str, int, int], str] = {}
        self._draw_ms = 0.0
        self._draws = 0
        self._dirty = True
        self._slots: List[Dict[str, Any]] = []
        self._head_items: List[int] = []
        self._rebuild_job = None
        self._head_job = None

        bg = self._style_lookup("background", kw.get("bg", "#0A1A24"))
        fg = self._style_lookup("foreground", "#EAF6FA")
        panel2 = self._style_lookup("fieldbackground", "#0E2029")
        try:
            bg = str(bg) or "#0A1A24"
        except Exception:
            bg = "#0A1A24"
        self._bg = bg
        self._fg = str(fg or "#EAF6FA")
        self._head_bg = str(panel2 or "#0E2029")

        self._font = self._make_font(font)
        try:
            self._head_font = tkfont.Font(font=self._font)
            self._head_font.configure(weight="bold")
        except Exception:
            self._head_font = self._font

        self._head = tk.Canvas(self, height=self._headh, bg=self._head_bg,
                               highlightthickness=0, bd=0)
        self._head.pack(side="top", fill="x")
        self._body = tk.Canvas(self, bg=self._bg, highlightthickness=0, bd=0,
                               yscrollincrement=self._rowh, xscrollincrement=24)
        self._body.pack(side="top", fill="both", expand=True)

        self._head.bind("<Configure>", lambda _e: self._redraw_head())
        self._body.bind("<Configure>", lambda _e: self._on_resize())
        for widget, area in ((self._head, "head"), (self._body, "body")):
            widget.bind("<Button-1>", lambda e, a=area: self._on_press1(e, a))
            widget.bind("<B1-Motion>", lambda e, a=area: self._dispatch("<B1-Motion>", e, a))
            widget.bind("<Double-1>", lambda e, a=area: self._dispatch("<Double-1>", e, a))
            widget.bind("<Button-3>", lambda e, a=area: self._dispatch("<Button-3>", e, a))
            widget.bind("<Delete>", lambda e, a=area: self._dispatch("<Delete>", e, a))
            widget.bind("<MouseWheel>", lambda e, a=area: self._on_wheel(e))
            widget.bind("<Button-4>", lambda e, a=area: self._on_wheel(e, up=True))
            widget.bind("<Button-5>", lambda e, a=area: self._on_wheel(e, up=False))
            for key in ("<Up>", "<Down>", "<Prior>", "<Next>", "<Home>", "<End>"):
                widget.bind(key, lambda e, k=key: self._on_key(e, k))
        self._body.bind("<FocusIn>", lambda _e: None)
        self._head.configure(cursor="hand2")

    # ------------------------------------------------------------------ 样式
    def _style_lookup(self, option: str, default: str) -> str:
        try:
            return ttk.Style(self).lookup(self._style_name, option) or default
        except Exception:
            return default

    def _make_font(self, font):
        if font is not None:
            try:
                return tkfont.Font(font=font) if not isinstance(font, tkfont.Font) else font
            except Exception:
                pass
        try:
            f = ttk.Style(self).lookup(self._style_name, "font")
            if f:
                return tkfont.Font(font=f)
        except Exception:
            pass
        try:
            return tkfont.Font(family="Microsoft YaHei UI", size=10)
        except Exception:
            return tkfont.nametofont("TkDefaultFont")

    def set_font(self, font) -> None:
        """换字体（表里换了字号时调用），会清掉截断缓存并重排。"""
        self._font = self._make_font(font)
        self._text_cache.clear()
        self._reflow()

    # ------------------------------------------------------- Treeview 兼容取
    def __getitem__(self, key):
        return self.cget(key)

    def cget(self, key):
        if key == "columns":
            return tuple(self._cols)
        if key == "displaycolumns":
            return list(self._shown)
        if key in ("height", "rowheight"):
            return int(self._body.winfo_height() // self._rowh) if key == "height" else self._rowh
        if key == "selectmode":
            return "extended"
        return super().cget(key)

    def configure(self, cnf=None, **kw):
        if "displaycolumns" in kw:
            keys = _as_list(kw.pop("displaycolumns"))
            if keys:
                shown = [k for k in self._cols if k in keys] or list(self._cols)
                if shown != self._shown:
                    self._shown = shown
                    self._reflow()
        if "columns" in kw:
            cols = _as_list(kw.pop("columns"))
            if cols:
                self._cols = cols
                self._col_idx = {k: i for i, k in enumerate(self._cols)}
                for k in cols:
                    self._widths.setdefault(k, 90)
                    self._anchors.setdefault(k, "center")
                    self._heads.setdefault(k, k)
                self._shown = [k for k in self._shown if k in cols] or list(cols)
        if "yscrollcommand" in kw:
            self._yscrollcommand = kw.pop("yscrollcommand")
        if "xscrollcommand" in kw:
            self._xscrollcommand = kw.pop("xscrollcommand")
        for drop in ("style", "show", "selectmode", "padding"):
            kw.pop(drop, None)
        if kw:
            try:
                super().configure(**kw)
            except Exception:
                pass
        return None

    config = configure

    def heading(self, key: str, text: Optional[str] = None, **kw):
        key = str(key)
        if text is not None:
            if self._heads.get(key) != text:
                self._heads[key] = str(text)
                # 排序箭头是一次性刷 18 个表头的，合并到一帧再画，别 each 一刷
                if self._head_job is None:
                    try:
                        self._head_job = self.after_idle(self._flush_head)
                    except Exception:
                        self._head_job = None
        return self._heads.get(key, "")

    def _flush_head(self) -> None:
        self._head_job = None
        self._redraw_head()

    def column(self, key: str, option: Optional[str] = None, **kw):
        key = str(key)
        if option == "width":
            return self._widths.get(key, 90)
        if option is not None:
            return None
        changed = False
        if "width" in kw:
            try:
                w = int(kw.pop("width"))
            except Exception:
                w = self._widths.get(key, 90)
            if w != self._widths.get(key):
                self._widths[key] = w
                changed = True
        if "anchor" in kw:
            anchor = str(kw.pop("anchor") or "center")
            if anchor != self._anchors.get(key):
                self._anchors[key] = anchor
                changed = True
        kw.pop("minwidth", None)
        kw.pop("stretch", None)
        if changed:
            self._reflow()
        return None

    # ------------------------------------------------------------- 行数据
    def insert(self, parent: str = "", index="end", iid: Optional[str] = None,
               values: Sequence[Any] = (), tags: Sequence[str] = (), image=None,
               text: str = "", **kw) -> str:
        if iid is None:
            self._seq += 1
            iid = "row%d" % self._seq
        row = {
            "values": tuple(values),
            "tags": tuple(_as_list(tags)),
            "image": image if image else None,
            "text": text or "",
        }
        self._rows[iid] = row
        if index in ("end", None):
            self._order.append(iid)
        else:
            try:
                self._order.insert(int(index), iid)
            except Exception:
                self._order.append(iid)
        self._invalidate()
        return iid

    def delete(self, *iids) -> None:
        flat: List[str] = []
        for x in iids:
            if x is None:
                continue
            if isinstance(x, (list, tuple, set)):
                flat.extend(str(i) for i in x)
            else:
                flat.append(str(x))
        if not flat:
            return
        gone = set(flat)
        self._order = [i for i in self._order if i not in gone]
        for i in gone:
            self._rows.pop(i, None)
        if self._sel_set & gone:
            self._sel = [i for i in self._sel if i not in gone]
            self._sel_set = set(self._sel)
            self._changed_sel()
        self._invalidate()

    def get_children(self, item: str = "") -> Tuple[str, ...]:
        return tuple(self._order)

    def exists(self, iid: str) -> bool:
        return str(iid) in self._rows

    def item(self, iid: str, option: Optional[str] = None, **kw):
        iid = str(iid)
        row = self._rows.get(iid)
        if row is None:
            return None if option or kw else {}
        if option:
            if option == "tags":
                return tuple(row["tags"])
            if option == "values":
                return tuple(row["values"])
            if option == "image":
                return row["image"] or ""
            if option == "text":
                return row["text"]
            return None
        if not kw:
            return {"values": tuple(row["values"]), "tags": tuple(row["tags"]),
                    "image": row["image"] or "", "text": row["text"]}
        dirty = False
        if "image" in kw:
            img = kw.pop("image")
            row["image"] = img if img else None
            dirty = True
        if "tags" in kw:
            row["tags"] = tuple(_as_list(kw.pop("tags")))
            dirty = True
        if "values" in kw:
            row["values"] = tuple(kw.pop("values"))
            dirty = True
        if "text" in kw:
            row["text"] = str(kw.pop("text") or "")
            dirty = True
        if dirty:
            self._invalidate()
        return None

    def tag_configure(self, name: str, **kw) -> None:
        cur = self._tags.setdefault(str(name), {})
        for k in ("background", "foreground"):
            if k in kw:
                cur[k] = str(kw[k])
        self._invalidate()

    # ------------------------------------------------------------- 选中
    def selection(self) -> Tuple[str, ...]:
        return tuple(self._sel)

    def selection_set(self, items) -> None:
        seq = _as_list(items) if not isinstance(items, str) else [items]
        self._sel = [i for i in seq if i in self._rows]
        self._sel_set = set(self._sel)
        self._changed_sel()

    def selection_remove(self, items) -> None:
        seq = _as_list(items) if not isinstance(items, str) else [items]
        drop = set(seq)
        self._sel = [i for i in self._sel if i not in drop]
        self._sel_set = set(self._sel)
        self._changed_sel()

    def _changed_sel(self) -> None:
        """选中变了：只重画可视窗口里的底色，不动文字。"""
        self._dirty = True
        self._invalidate()

    def focus(self, iid: Optional[str] = None):
        if iid is None:
            return self._focus
        self._focus = str(iid)
        return None

    def see(self, iid: str) -> None:
        iid = str(iid)
        try:
            idx = self._order.index(iid)
        except ValueError:
            return
        y0 = idx * self._rowh
        top = self._body.canvasy(0)
        vh = max(1, self._body.winfo_height())
        if y0 < top or y0 + self._rowh > top + vh:
            self._set_top(y0 - self._rowh)
            self._redraw()

    # ------------------------------------------------------------- 命中
    def identify_row(self, y: int) -> str:
        if self._evt_area == "head":
            return ""
        try:
            cy = self._body.canvasy(int(y))
        except Exception:
            return ""
        idx = int(cy // self._rowh)
        if 0 <= idx < len(self._order):
            return self._order[idx]
        return ""

    def identify_column(self, x: int) -> str:
        try:
            cx = (self._head.canvasx(int(x)) if self._evt_area == "head"
                  else self._body.canvasx(int(x)))
        except Exception:
            return ""
        acc = 0
        acc += self._widths.get("#0", 80)
        if cx < acc:
            return "#0"
        for i, key in enumerate(self._shown):
            acc += self._widths.get(key, 90)
            if cx < acc:
                return "#%d" % (i + 1)
        return ""

    def identify_region(self, x: int, y: int) -> str:
        if self._evt_area == "head":
            return "heading"
        return "cell" if self.identify_row(y) else "nothing"

    def bbox(self, iid: str):
        iid = str(iid)
        if iid not in self._rows:
            return ""
        try:
            idx = self._order.index(iid)
        except ValueError:
            return ""
        top = self._body.canvasy(0)
        y = idx * self._rowh - top
        if y < -self._rowh or y > self._body.winfo_height():
            return ""
        return (0, int(y), int(self._total_w()), self._rowh)

    # ------------------------------------------------------------- 绑定
    def bind(self, seq: str = None, func=None, add: str = "+"):
        if seq is None:
            return self._binds
        seq = str(seq)
        # Tk 里 <Button-1> 和 <ButtonPress-1> 是同一个事件，这里统一成一个键，
        # 免得外部按两种写法各绑一次、内部派发只认其中一种。
        seq = {"<ButtonPress-1>": "<Button-1>",
               "<ButtonRelease-1>": "<ButtonRelease-1>"}.get(seq, seq)
        if func is None:
            return self._binds.get(seq, [])
        self._binds.setdefault(seq, []).append(func)
        return None

    def _dispatch(self, seq: str, event, area: str = None):
        if area is not None:
            self._evt_area = area
        for fn in list(self._binds.get(seq, ())):
            try:
                fn(event)
            except Exception:
                pass

    # ------------------------------------------------------------- 事件
    def _on_press1(self, event, area: str):
        self._evt_area = area
        if area == "body":
            iid = self.identify_row(event.y)
            if iid:
                ctrl = bool(int(event.state) & 0x0004)
                shift = bool(int(event.state) & 0x0001)
                if ctrl:
                    if iid in self._sel_set:
                        self._sel = [i for i in self._sel if i != iid]
                    else:
                        self._sel.append(iid)
                elif shift and self._focus and self._focus in self._rows:
                    a = self._order.index(self._focus)
                    b = self._order.index(iid)
                    lo, hi = (a, b) if a <= b else (b, a)
                    self._sel = list(self._order[lo:hi + 1])
                else:
                    self._sel = [iid]
                self._sel_set = set(self._sel)
                self._focus = iid
                self._redraw()
        self._dispatch("<Button-1>", event, area)
        try:
            if area == "body":
                self._body.focus_set()
        except Exception:
            pass
        return None

    def _on_wheel(self, event, up: Optional[bool] = None):
        step = -3 if (up if up is not None else getattr(event, "delta", 0) > 0) else 3
        self.scroll_rows(step)
        self._dispatch("<MouseWheel>", event)
        return "break"

    def _on_key(self, event, seq: str):
        if seq == "<Up>":
            self.move_sel(-1)
        elif seq == "<Down>":
            self.move_sel(1)
        elif seq == "<Prior>":
            self.scroll_rows(-max(1, self._visible_rows()))
        elif seq == "<Next>":
            self.scroll_rows(max(1, self._visible_rows()))
        elif seq == "<Home>":
            self._set_top(0)
            self._redraw()
        elif seq == "<End>":
            self._set_top(max(0, len(self._order) * self._rowh - self._body.winfo_height()))
            self._redraw()
        self._dispatch(seq, event)
        return "break"

    def move_sel(self, delta: int) -> None:
        if not self._order:
            return
        if self._focus in self._rows:
            idx = self._order.index(self._focus) + delta
        else:
            idx = max(0, int(self._body.canvasy(0) // self._rowh)) + (0 if delta > 0 else -1)
        idx = max(0, min(len(self._order) - 1, idx))
        iid = self._order[idx]
        self._focus = iid
        self._sel = [iid]
        self._sel_set = {iid}
        self.see(iid)
        self._redraw()

    def scroll_rows(self, rows: int) -> None:
        if smooth.scroll(self._body, int(rows), on_step=self._redraw):
            return
        self._body.yview_scroll(int(rows), "units")
        self._redraw()

    def _set_top(self, y: float) -> None:
        total = max(1.0, len(self._order) * self._rowh)
        vh = max(1, self._body.winfo_height())
        y = max(0.0, min(y, max(0.0, total - vh)))
        try:
            self._body.yview_moveto(y / total)
        except Exception:
            pass

    def _visible_rows(self) -> int:
        return max(1, int(self._body.winfo_height() // self._rowh) + 1)

    # ------------------------------------------------------------- 滚动条接口
    def yview(self, *args):
        if not args:
            return self._body.yview()
        try:
            self._body.yview(*args)
        except Exception:
            pass
        self._redraw()
        return None

    def yview_moveto(self, frac: float):
        try:
            self._body.yview_moveto(frac)
        except Exception:
            pass
        self._redraw()
        return None

    def yview_scroll(self, n, what="units"):
        try:
            self._body.yview_scroll(n, what)
        except Exception:
            pass
        self._redraw()
        return None

    def xview(self, *args):
        if not args:
            return self._body.xview()
        try:
            self._body.xview(*args)
        except Exception:
            pass
        self._redraw()
        return None

    def xview_moveto(self, frac: float):
        try:
            self._body.xview_moveto(frac)
        except Exception:
            pass
        self._redraw()
        return None

    # ------------------------------------------------------------- 布局与绘制
    def _col_x(self) -> List[Tuple[str, int, int]]:
        """[(列键, 左边界, 宽)]，含 #0。"""
        out = [("#0", 0, self._widths.get("#0", 80))]
        x = out[0][2]
        for key in self._shown:
            w = self._widths.get(key, 90)
            out.append((key, x, w))
            x += w
        return out

    def _total_w(self) -> int:
        return self._col_x()[-1][1] + self._col_x()[-1][2]

    def _fit(self, text: str, px: int, font=None) -> str:
        """按像素宽截断补省略号：Canvas 不会自己裁，超宽会压到隔壁列。"""
        s = "" if text is None else str(text)
        if not s:
            return ""
        font = font or self._font
        key = (s, int(px), id(font))
        hit = self._text_cache.get(key)
        if hit is not None:
            return hit
        try:
            if font.measure(s) <= px:
                out = s
            else:
                ell = "…"
                ew = font.measure(ell)
                lo, hi = 0, len(s)
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if font.measure(s[:mid]) + ew <= px:
                        lo = mid
                    else:
                        hi = mid - 1
                out = s[:lo] + ell
        except Exception:
            out = s
        if len(self._text_cache) > 6000:
            self._text_cache.clear()
        self._text_cache[key] = out
        return out

    def _invalidate(self) -> None:
        """数据变了：下一帧重画可见行。"""
        self._dirty = True
        if self._rebuild_job is None:
            try:
                self._rebuild_job = self.after_idle(self._redraw)
            except Exception:
                self._rebuild_job = None

    def _reflow(self) -> None:
        self._rebuild_items()
        self._redraw_head()
        self._redraw()

    def _on_resize(self) -> None:
        self._rebuild_items()
        self._redraw_head()
        self._redraw()

    def _rebuild_items(self) -> None:
        """列结构/尺寸变了，把表体的图元全部重建（表头由 _redraw_head 单独负责）。"""
        try:
            self._body.delete("all")
        except Exception:
            pass
        self._slots = []
        self._head_items = []

    def _sync_region(self) -> None:
        n = len(self._order)
        w = self._total_w()
        h = max(n * self._rowh, 1)
        try:
            self._body.configure(scrollregion=(0, 0, w, h))
        except Exception:
            pass
        if self._xscrollcommand:
            try:
                xv = self._body.xview()
                self._xscrollcommand(xv[0], xv[1])
            except Exception:
                pass

    def _report_yview(self) -> None:
        if not self._yscrollcommand:
            return
        try:
            yv = self._body.yview()
            self._yscrollcommand(yv[0], yv[1])
        except Exception:
            pass

    def _redraw_head(self) -> None:
        c = self._head
        try:
            c.delete("all")
        except Exception:
            pass
        w = max(self._total_w(), c.winfo_width())
        c.configure(bg=self._head_bg)
        c.create_rectangle(0, 0, w, self._headh, fill=self._head_bg, outline="")
        for key, x, cw in self._col_x():
            title = self._heads.get(key, "")
            if key != "#0":
                anchor = "center"
                tx = x + cw / 2
            else:
                anchor = "center"
                tx = x + cw / 2
            c.create_text(tx, self._headh / 2, text=str(title), anchor=anchor,
                          fill=self._fg, font=self._head_font)
            c.create_line(x, 6, x, self._headh - 6, fill=self._grid_color)
        c.create_line(0, self._headh - 1, w, self._headh - 1, fill=self._grid_color)

    def _row_bg(self, row: Dict[str, Any], iid: str) -> str:
        if iid in self._sel_set:
            return self._sel_bg
        for tag in row.get("tags") or ():
            conf = self._tags.get(tag)
            if conf and conf.get("background"):
                return conf["background"]
        return self._bg

    def _redraw(self) -> None:
        """只更新可见窗口里的行：这是整个控件唯一的热路径。

        槽位按 idx % need 轮转：往下滚一行时只有新进来那一行要重填文字，
        其余行的图元原地不动（坐标是绝对值，画布自己会裁），一帧 1~2ms。
        """
        self._rebuild_job = None
        body = self._body
        t0 = time.perf_counter()
        self._sync_region()
        n = len(self._order)
        rh = self._rowh
        try:
            top = body.canvasy(0)
            vh = body.winfo_height()
        except Exception:
            return
        first = max(0, int(top // rh))
        need = int(vh // rh) + 3
        cols = self._col_x()
        total_w = cols[-1][1] + cols[-1][2]
        while len(self._slots) < need:
            self._slots.append({
                "row": -1, "iid": "", "bg": None, "img_ok": False,
                "rect": body.create_rectangle(0, 0, 0, 0, outline=""),
                "img": body.create_image(0, 0, anchor="center", image=""),
                "texts": [body.create_text(0, 0, anchor="w", text="") for _ in cols],
            })
        dirty = self._dirty
        self._dirty = False
        used = set()
        cmid = cols[0][2] / 2
        hidden_rect = body.itemconfigure
        for idx in range(first, min(n, first + need)):
            si = idx % need
            used.add(si)
            slot = self._slots[si]
            iid = self._order[idx]
            row = self._rows.get(iid)
            if row is None:
                continue
            y = idx * rh
            bg = self._row_bg(row, iid)
            full = dirty or slot["row"] != idx or slot["iid"] != iid
            if full:
                body.coords(slot["rect"], 0, y, total_w, y + rh)
                body.itemconfigure(slot["rect"], fill=bg, state="normal")
                img = row.get("image")
                body.coords(slot["img"], cmid, y + rh / 2)
                if slot.get("img_ok") != bool(img) or slot["row"] != idx or dirty:
                    body.itemconfigure(slot["img"], image=img or "",
                                       state="normal" if img else "hidden")
                    slot["img_ok"] = bool(img)
                values = row.get("values") or ()
                for k, (key, x, cw) in enumerate(cols[1:]):
                    ci = self._col_idx.get(key, -1)
                    raw = values[ci] if 0 <= ci < len(values) else ""
                    txt = self._fit(raw, cw - 14)
                    anchor = self._anchors.get(key, "center")
                    tx = x + (7 if anchor == "w" else (cw / 2 if anchor == "center" else cw - 7))
                    item = slot["texts"][k + 1]
                    body.coords(item, tx, y + rh / 2)
                    body.itemconfigure(item, text=txt, anchor=anchor,
                                       font=self._font, fill=self._fg, state="normal")
                slot["bg"] = bg
                slot["row"] = idx
                slot["iid"] = iid
            elif slot["bg"] != bg:
                body.itemconfigure(slot["rect"], fill=bg)
                slot["bg"] = bg
        # 滚出窗口的槽位收起来，别留着上一行的残影
        for si, slot in enumerate(self._slots):
            if si not in used and slot["row"] != -1:
                for item in [slot["rect"], slot["img"]] + slot["texts"]:
                    hidden_rect(item, state="hidden")
                slot["row"] = -1
                slot["iid"] = ""
        self._report_yview()
        self._draw_ms = (time.perf_counter() - t0) * 1000
        self._draws += 1

    # ------------------------------------------------------------- 自检
    def last_draw_ms(self) -> float:
        return self._draw_ms

    def stats(self) -> Dict[str, Any]:
        return {"rows": len(self._order), "shown": len(self._shown),
                "draws": self._draws, "last_draw_ms": round(self._draw_ms, 2)}