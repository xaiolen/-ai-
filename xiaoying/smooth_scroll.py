# -*- coding: utf-8 -*-
"""单帧节流的平滑滚动。

为什么需要它：Tk 的画布一次滚动就是一次整块重绘，实测在本机 960×680 的画布上
一次要 15~22ms。如果每来一个滚轮事件就滚一次，那么"重绘"这一件事就已经吃掉
60 帧预算（16.7ms），手感必然是"一卡一卡"。

处理办法：滚轮事件只累加目标位移，真正的移动由一条 16ms 的节拍统一推进，
每帧只动一次、只重绘一次，并把剩余距离按比例收敛（缓动）。这样刷新手感
只跟帧率有关，跟滚轮事件多密无关；同时把背景星场动画在滚动期间暂停，
让主线程整帧都留给滚动。
"""
from __future__ import annotations

import tkinter as tk

TICK_MS = 13        # 节拍：跟着 75Hz 屏走（1000/75≈13.3），16ms 在 75Hz 上会出现 13/26 交替帧
EASE = 0.46         # 每帧吃掉剩余距离的比例，越大越跟手
IDLE_MS = 220       # 停手多久后恢复背景动画
JUMP_UNITS = 10     # 一次跨过这么多格就直接落位，不再慢慢追
DIRECT_UNITS = 6    # 一次不超过这么多格（滚轮一格、滚动条箭头一下）当帧直接落位，不走缓动


# 全局忙闲钩子：不管哪个页面在滚，背景动画都要让路。
# 以前只有主工作台那条链路传了 on_busy，设置页/利润页/选品页滚动时星场照画，
# 一次滚动 = 4ms 重绘 + 星场重绘抢同一帧，手感就是"一卡一卡"。
_BUSY_HOOKS: list = []


def add_busy_hook(fn) -> None:
    """注册一个"开始滚 / 停手"的回调，供背景动画统一让路。"""
    if callable(fn) and fn not in _BUSY_HOOKS:
        _BUSY_HOOKS.append(fn)


def _fire_hooks(busy: bool) -> None:
    for fn in tuple(_BUSY_HOOKS):
        try:
            fn(busy)
        except Exception:      # 钩子出问题不许影响滚动本身
            continue


class SmoothScroller:
    """把一个或多个可滚容器（Canvas / Text / Listbox）的滚轮变成逐帧缓动。"""

    def __init__(self, root: tk.Misc, on_busy=None, on_idle=None) -> None:
        self.root = root
        self.on_busy = on_busy
        self.on_idle = on_idle
        self._job = None
        self._idle_job = None
        self._hold_job = None
        self._busy = False
        # widget -> [当前比例, 目标比例, 一个滚动单位的比例]
        self._targets = {}
        self._unit_cache = {}

    # ------------------------------------------------------------ 对外接口
    def scroll(self, widget, units, on_step=None) -> bool:
        """给容器排一次位移（单位沿用 yview_scroll 的 units）。返回是否受理。

        on_step：每帧真正移动后回调一次，虚拟表靠它把可见行搬到新位置。
        """
        units = int(units or 0)
        if not units:
            return False
        frac = self._unit_frac(widget)
        if frac <= 0:
            return False
        st = self._targets.get(widget)
        if st is None:
            try:
                first = widget.yview()
            except tk.TclError:
                return False
            st = [first[0], first[0], frac, on_step, False]
            self._targets[widget] = st
        st[2] = frac
        st[3] = on_step if on_step is not None else st[3]
        st[1] += units * frac
        # 小步（滚轮一格 / 点一下滚动条箭头）：当帧直接落位。
        # 以前这些小步也走缓动，按一下箭头要滑二三百毫秒才停——用户说的"按按钮滚动卡、黏"
        # 就是它：手感上不是慢，是"按了之后画面才慢慢挪过去"，跟系统其它软件不一致。
        if abs(units) <= DIRECT_UNITS:
            st[4] = True
        # 一次滚很大（滚轮连滚、Ctrl+滚轮翻页）：同样直接落位
        elif abs(st[1] - st[0]) > frac * JUMP_UNITS:
            st[4] = True
        self._ensure_tick()
        if st[4]:
            self._flush(widget, st)      # 小步当帧生效，不等节拍
            return True
        self._set_busy(True)
        return True

    def _flush(self, widget, st) -> None:
        """把目标位置立刻应用（小步快路径）。"""
        try:
            top, bottom = widget.yview()
        except tk.TclError:
            return
        limit = max(0.0, 1.0 - (bottom - top))
        target = min(max(st[1], 0.0), limit)
        st[1] = target
        if abs(target - st[0]) <= 1e-6:
            st[4] = False
            return
        st[0] = target
        st[4] = False
        try:
            widget.yview_moveto(target)
        except tk.TclError:
            return
        hook = st[3] if len(st) > 3 else None
        if hook is not None:
            try:
                hook()
            except tk.TclError:
                return
        # 当帧应用完了，但"忙"状态要维持一小段：先标记忙，再挂一个闲下来的定时器，
        # 否则背景动画会一直停着不恢复。
        self._set_busy(True)
        self._set_busy(False)

    def scroll_to(self, widget, frac) -> bool:
        """直接指定目标比例（拖滚动条滑块用）：仍走同一帧节拍，不逐像素重绘。"""
        try:
            value = float(frac)
        except (TypeError, ValueError):
            return False
        st = self._targets.get(widget)
        if st is None:
            try:
                top = widget.yview()[0]
            except tk.TclError:
                return False
            st = [top, top, self._unit_frac(widget), None, True]
            self._targets[widget] = st
        st[1] = max(0.0, min(1.0, value))
        st[4] = True  # 拖滑块必须 1:1 跟手，不能缓动
        self._ensure_tick()
        self._set_busy(True)
        return True

    def stop_all(self) -> None:
        """立即停掉所有缓动（切页、重建列表时用）。"""
        self._targets.clear()
        job, self._job = self._job, None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except tk.TclError:
                job = None
        if self._hold_job is not None:
            try:
                self.root.after_cancel(self._hold_job)
            except tk.TclError:
                job = None
            self._hold_job = None
        if self._busy:
            self._busy = False
            _fire_hooks(False)
        self._set_busy(False)

    def forget(self, widget) -> None:
        self._targets.pop(widget, None)

    # ------------------------------------------------------------ 单位测量
    def _unit_frac(self, widget) -> float:
        """一个滚动单位占全文的比例。按真实滚动量测量，不猜 Tk 的默认步长。"""
        try:
            key = (str(widget), widget.winfo_height())
        except tk.TclError:
            return 0.01
        got = self._unit_cache.get(key)
        if got:
            return got
        try:
            before = widget.yview()
            widget.yview_scroll(1, "units")
            after = widget.yview()
            widget.yview_scroll(-1, "units")
        except tk.TclError:
            return 0.01
        delta = after[0] - before[0]
        if delta <= 0:
            delta = 0.01
        if len(self._unit_cache) > 64:
            self._unit_cache.clear()
        self._unit_cache[key] = delta
        return delta

    # ------------------------------------------------------------ 节拍
    def _ensure_tick(self) -> None:
        if self._job is None:
            self._job = self.root.after(TICK_MS, self._tick)

    def _tick(self) -> None:
        self._job = None
        pending = 0
        for widget, st in list(self._targets.items()):
            if self._step(widget, st):
                pending += 1
        if pending:
            self._job = self.root.after(TICK_MS, self._tick)
            return
        self._targets.clear()
        self._set_busy(False)

    def _step(self, widget, st) -> bool:
        """推进一帧。返回 True 表示这一项还没到位、需要下一帧。"""
        try:
            top, bottom = widget.yview()
        except tk.TclError:
            return False
        unit = st[2] or 0.01
        limit = max(0.0, 1.0 - (bottom - top))
        target = min(max(st[1], 0.0), limit)
        st[1] = target
        cur = st[0]
        if len(st) > 4 and st[4]:
            st[4] = False
            st[0] = target
            try:
                widget.yview_moveto(target)
            except tk.TclError:
                return False
            hook = st[3] if len(st) > 3 else None
            if hook is not None:
                try:
                    hook()
                except tk.TclError:
                    return False
            return False
        # 滚动条被拖动 / 内容高度变了：以真实位置为准重新对齐
        if abs(top - cur) > unit * 1.5:
            cur = top
            st[0] = cur
        gap = target - cur
        if abs(gap) <= unit * 0.06:
            if abs(top - target) > unit * 0.06:
                try:
                    widget.yview_moveto(target)
                except tk.TclError:
                    return False
            return False
        step = gap * EASE
        floor = unit * 0.5
        if abs(step) < floor:
            step = floor if gap > 0 else -floor
        if abs(step) > abs(gap):
            step = gap
        nxt = cur + step
        st[0] = nxt
        try:
            widget.yview_moveto(nxt)
        except tk.TclError:
            return False
        hook = st[3] if len(st) > 3 else None
        if hook is not None:
            try:
                hook()
            except tk.TclError:
                return False
        return True

    # ------------------------------------------------------------ 忙闲通知
    def _set_busy(self, busy: bool) -> None:
        """忙/闲切换：只在真正变化时通知一次，闲下来先挂 220ms 再通知。

        快路径（点箭头/滚一格）只在当帧应用一次，所以"闲"必须靠这条定时器收尾，
        否则背景动画会一直停在暂停状态——那是比卡更糟的 bug。
        """
        if busy:
            if self._hold_job is not None:
                try:
                    self.root.after_cancel(self._hold_job)
                except tk.TclError:
                    self._hold_job = None
                self._hold_job = None
            if self._busy:
                return
            self._busy = True
            _fire_hooks(True)
            if self.on_busy:
                self.on_busy()
            return
        if self._hold_job is not None:
            try:
                self.root.after_cancel(self._hold_job)
            except tk.TclError:
                self._hold_job = None
        try:
            self._hold_job = self.root.after(IDLE_MS, self._release)
        except tk.TclError:
            self._hold_job = None

    def _release(self) -> None:
        self._hold_job = None
        if not self._busy:
            return
        self._busy = False
        _fire_hooks(False)
        if self.on_idle:
            self.on_idle()


# 每个 Toplevel 一份缓动器：各页面（工作台 / 选品 / 设置 / 利润）共用同一条节拍，
# 不会出现"两个页面各自 16ms 定时器，加起来把主线程占满"的情况。
_REGISTRY: dict = {}


def scroller_for(widget, on_busy=None, on_idle=None) -> SmoothScroller | None:
    try:
        root = widget._root()
        key = str(root)
    except (AttributeError, tk.TclError):
        return None
    sm = _REGISTRY.get(key)
    if sm is not None and not _alive(sm.root):
        # 窗口被销毁重建过：旧缓动器挂着一条死掉的定时器链，继续用它滚动会"完全不动"
        sm.stop_all()
        _REGISTRY.pop(key, None)
        sm = None
    if sm is None:
        sm = SmoothScroller(root, on_busy=on_busy, on_idle=on_idle)
        _REGISTRY[key] = sm
    elif on_busy is not None:
        sm.on_busy = on_busy
        sm.on_idle = on_idle
    return sm


def _alive(root) -> bool:
    """Tk 控件还在不在（窗口销毁后 winfo_exists 会抛 TclError）。"""
    try:
        return bool(root.winfo_exists())
    except tk.TclError:
        return False


def scroll(widget, units, on_busy=None, on_idle=None) -> bool:
    """公用入口：给任意可滚容器排一次缓动位移。"""
    sm = scroller_for(widget, on_busy=on_busy, on_idle=on_idle)
    if sm is None:
        return False
    return sm.scroll(widget, units)


def bind_scrollbar(widget, scrollbar, on_busy=None, on_idle=None) -> bool:
    """把 ttk.Scrollbar 的 command 接到缓动节拍上。

    不接这一步的话，点滚动条上下箭头 / 点空白处翻页 走的还是容器自己的 yview，
    每点一次就整块重绘一次——这正是"按按钮上下滚动最卡"的来源。
    拖滑块（moveto）不去插值，保持 1:1 跟手，但同样收进同一节拍。
    """

    def command(*args):
        if not args:
            return
        act = args[0]
        if act == "moveto":
            try:
                scroll_to(widget, args[1], on_busy=on_busy, on_idle=on_idle)
            except (IndexError, TypeError):
                return
            return
        if act != "scroll":
            try:
                widget.yview(*args)
            except tk.TclError:
                return
            return
        try:
            count = int(float(args[1]))
        except (IndexError, TypeError, ValueError):
            return
        what = args[2] if len(args) > 2 else "units"
        sm = scroller_for(widget, on_busy=on_busy, on_idle=on_idle)
        if sm is None:
            try:
                widget.yview(*args)
            except tk.TclError:
                return
            return
        if what == "pages":
            # 一页 = 一个视口高：换算成本容器自己的"单位"数
            try:
                vis = widget.yview()[1] - widget.yview()[0]
            except tk.TclError:
                vis = 0.1
            unit = sm._unit_frac(widget) or 0.01
            count = int(round(count * max(vis, 0.02) / unit))
        if sm.scroll(widget, count):
            return
        try:
            widget.yview_scroll(count, "units")
        except tk.TclError:
            return

    try:
        scrollbar.configure(command=command)
    except tk.TclError:
        return False
    return True


def scroll_to(widget, frac, on_busy=None, on_idle=None) -> bool:
    sm = scroller_for(widget, on_busy=on_busy, on_idle=on_idle)
    if sm is None:
        return False
    return sm.scroll_to(widget, frac)
