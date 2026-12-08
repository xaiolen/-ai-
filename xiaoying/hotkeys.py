# -*- coding: utf-8 -*-
"""全局快捷键：一张注册表 + 一次绑定 + 改完热重载。

为什么单独一个模块：应用里原来只有活动检测（activity.py）用 bind_all 摸鼠标，
没有任何业务热键；谁想加一个就在自己窗口里 bind，跨窗口就失效，也没法让用户改。
这里只做三件事：

1) 把「动作 id → 键位字符串」统一校验成 Tk 能认的序列（"Ctrl+Alt+D" → "<Control-Alt-D>"）；
2) 每个序列只绑一次，回调按当前映射查动作——用户改键只是换映射，不用解绑重绑，
   也不会出现同一个键越改越多、按一下跳两次；
3) 默认值兜底 + 配置覆盖，值写成空字符串就是「这个动作不绑键」。

绑定挂在 App 根窗口上，工作台（Toplevel）与设置弹窗都在同一个 Tk 解释器里，一样生效。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

# 动作表：(id, 名称, 说明, 默认键)
# 说明写「按下去会发生什么」，不写「设置某项」——快捷键是动作，不是开关。
ACTIONS: Tuple[Tuple[str, str, str, str], ...] = (
    ("settings", "打开设置", "模型 / 界面 / 数据 / 快捷键都在这一个窗里", "Ctrl+,"),
    ("search", "全局搜索指令", "聚焦指令搜索框，上下键选择、回车直达", "Ctrl+K"),
    ("home", "回工作台", "切到工作台首页，不丢当前筛选", "Ctrl+1"),
    ("selection", "半自动选品", "榜单采集与打分那一页", "Ctrl+2"),
    ("products", "商品库", "已入库的商品、跟品清单", "Ctrl+3"),
    ("profit", "利润测算", "选平台算净利，含成本假设", "Ctrl+4"),
    ("browser", "内置浏览器", "WebView2 窗口，登录态独立", "Ctrl+5"),
    ("cost", "回填 1688 采购价", "直接落到设置里的录入框", "Ctrl+Alt+P"),
    ("doctor", "一键体检", "只读：库 / 日志 / 数据源 / 版本 / 配置 / 磁盘", "Ctrl+Alt+D"),
    ("weekly", "生成选品周报", "近 N 天跑了什么、进了多少，落 runtime/reports", "Ctrl+Alt+W"),
    # 执行类：真会跑采集 / 停采集，默认键给到不常用的三键组合，避免顺手压到。
    ("start", "开始选品", "按当前平台参数跑一轮，结果直接入库", "Ctrl+Alt+S"),
    ("stop", "停止选品", "跑到一半也能停，下次可从断点续跑", "Ctrl+Alt+X"),
)

ACTION_IDS = tuple(a[0] for a in ACTIONS)

_MODS = {"ctrl": "Control", "control": "Control", "shift": "Shift",
         "alt": "Alt", "option": "Alt", "opt": "Alt"}
_MOD_DISPLAY = {"Control": "Ctrl", "Alt": "Alt", "Shift": "Shift"}
_MOD_ORDER = ("Control", "Alt", "Shift")

# 键名 → 规范名 / Tk keysym。字母、数字、F1..F12 由代码判断，其余走这张表。
_KEYS: Dict[str, Tuple[str, str]] = {
    "enter": ("Enter", "Return"), "return": ("Enter", "Return"),
    "esc": ("Esc", "Escape"), "escape": ("Esc", "Escape"),
    "space": ("Space", "space"), "tab": ("Tab", "Tab"),
    "backspace": ("Backspace", "BackSpace"), "delete": ("Delete", "Delete"),
    "del": ("Delete", "Delete"), "insert": ("Insert", "Insert"),
    "home": ("Home", "Home"), "end": ("End", "End"),
    "pageup": ("PageUp", "Prior"), "pgup": ("PageUp", "Prior"),
    "pagedown": ("PageDown", "Next"), "pgdn": ("PageDown", "Next"),
    "left": ("Left", "Left"), "right": ("Right", "Right"),
    "up": ("Up", "Up"), "down": ("Down", "Down"),
    ",": (",", "comma"), "comma": (",", "comma"),
    ".": (".", "period"), "period": (".", "period"),
    "/": ("/", "slash"), "slash": ("/", "slash"),
    ";": (";", "semicolon"), "semicolon": (";", "semicolon"),
    "-": ("-", "minus"), "minus": ("-", "minus"),
    "=": ("=", "equal"), "equal": ("=", "equal"),
}

_CANON_TO_TK = {canon: tkname for canon, tkname in _KEYS.values()}
_TK_TO_CANON = {tkname: canon for canon, tkname in _KEYS.values()}


def defaults() -> Dict[str, str]:
    return {aid: dft for aid, _n, _s, dft in ACTIONS}


def keys_of(cfg: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """配置里的覆盖值套在默认值上。认不出的键位直接回落默认，不让半残的配置生效。"""
    out = defaults()
    node = (cfg or {}).get("hotkeys")
    if isinstance(node, dict):
        for aid, spec in node.items():
            if aid not in out:
                continue
            parsed = parse(spec)
            if parsed is None:      # 写错格式：保留默认
                continue
            out[aid] = parsed       # "" 表示主动关掉
    return out


def _key_canon(raw: str) -> Optional[str]:
    low = str(raw or "").strip().lower()
    if len(low) == 1 and (low.isalpha() or low.isdigit()):
        return low.upper()
    if len(low) in (2, 3) and low[0] == "f" and low[1:].isdigit():
        n = int(low[1:])
        if 1 <= n <= 12:
            return "F%d" % n
        return None
    pair = _KEYS.get(low)
    return pair[0] if pair else None


def parse(spec: Any) -> Optional[str]:
    """规范化键位字符串。返回 None = 写法不合法；返回 "" = 不绑。"""
    if spec is None:
        return ""
    s = str(spec).strip().replace(" ", "")
    if not s:
        return ""
    parts = s.split("+")
    if len(parts) < 2 or not parts[-1]:
        return None
    mods: List[str] = []
    for p in parts[:-1]:
        m = _MODS.get(p.lower())
        if m is None or m in mods:
            return None
        mods.append(m)
    key = _key_canon(parts[-1])
    if key is None:
        return None
    if not mods:
        return None                      # 裸键不绑：会和输入抢字符
    order = [m for m in _MOD_ORDER if m in mods]
    return "+".join([_MOD_DISPLAY[m] for m in order] + [key])


def to_sequence(spec: Any) -> Optional[str]:
    """规范键位 → Tk 序列；给了不合法的就返回 None。"""
    canon = parse(spec)
    if not canon:
        return None
    parts = canon.split("+")
    mods, key = parts[:-1], parts[-1]
    tk_mods = {"Ctrl": "Control", "Alt": "Alt", "Shift": "Shift"}
    names = [tk_mods[m] for m in mods]
    if len(key) == 1 and key.isalpha():
        keysym = key.upper() if "Shift" in names else key.lower()
    elif len(key) == 1 and key.isdigit():
        keysym = key
    else:
        keysym = _CANON_TO_TK.get(key, key)
    return "<" + "-".join(names + [keysym]) + ">"


def event_to_spec(event: Any) -> str:
    """把一次 KeyPress 事件反成规范键位（设置页录制用）。认不出返回 ""。"""
    try:
        state = int(getattr(event, "state", 0))
        keysym = str(getattr(event, "keysym", "") or "")
    except Exception:
        return ""
    mods: List[str] = []
    if state & 0x0004:
        mods.append("Control")
    if state & 0x20000:                  # Windows 上 Mod1 就是 Alt
        mods.append("Alt")
    if state & 0x0001:
        mods.append("Shift")
    if not mods or not keysym:
        return ""
    low = keysym.lower()
    if len(keysym) == 1 and keysym.isalpha():
        key = keysym.upper()
    elif len(keysym) == 1 and keysym.isdigit():
        key = keysym
    elif low in _TK_TO_CANON:
        key = _TK_TO_CANON[low]
    else:
        key = _key_canon(keysym)
        if key is None:
            return ""
    order = [m for m in _MOD_ORDER if m in mods]
    return "+".join([_MOD_DISPLAY[m] for m in order] + [key])


# ---------------------------------------------------------------- 绑定与派发
_STATE: Dict[str, Any] = {"app": None, "map": {}, "bound": set()}


def _workbench(app):
    """只把工作台对象拿到手，不强行显示。

    为什么不当场 deiconify：网页层是另一个 Toplevel（WebView2 宿主），这时工作台
    本身是藏起来的宿主窗。硬抬它等于凭空弹一个空壳窗口出来，用户会以为软件坏了。
    真要看哪个窗，交给动作自己的 navigate/host.show() 决定。
    """
    wb = getattr(app, "_workbench", None)
    try:
        if wb is not None and wb.winfo_exists():
            return wb
    except Exception:
        wb = None
    try:
        app.act_workbench()
    except Exception as e:
        from . import swallow
        swallow.note("hotkeys.open_workbench", e, level=swallow.MANUAL)
    return getattr(app, "_workbench", None)


def _any_visible(app) -> bool:
    """界面上还有没有活着的可见窗口（Toplevel 级）。"""
    try:
        kids = app.winfo_children()
    except Exception:
        return False
    for w in kids:
        try:
            if w.winfo_exists() and w.winfo_viewable():
                return True
        except Exception:
            continue
    return False


_WB_METHOD = {"home": "_back_home", "selection": "show_selection",
              "products": "show_products", "profit": "show_profit",
              "browser": "_open_browser"}


def _log_action(app, action_id) -> None:
    """按了就留一行：出问题时能确认「键到底有没有到」，不用靠猜。"""
    names = dict((a[0], a[1]) for a in ACTIONS)
    try:
        app.log("快捷键 · " + names.get(action_id, str(action_id)), "info")
    except Exception as e:
        from . import swallow
        swallow.note("hotkeys.log_action", e)


def _running(wb) -> bool:
    """选品线程还活着没。取不到就当作没在跑，宁可多点一次也不误报。"""
    w = getattr(wb, "worker", None)
    try:
        return bool(w and w.is_alive())
    except Exception:
        return False


def _say(app, wb, msg: str, level: str = "info") -> None:
    """一句回执：日志留底 + 页面 toast，别让按键按下去像没反应。"""
    try:
        app.log(msg, level)
    except Exception as e:
        from . import swallow
        swallow.note("hotkeys.say_log", e)
    try:
        from . import web_actions
        web_actions.toast(wb, msg, level)
    except Exception as e:
        from . import swallow
        swallow.note("hotkeys.say_toast", e)


def _run_pipeline(app, action_id):
    """开始 / 停止选品：跟页面上的按钮走同一条路（web_actions），不另写一套采集。

    单独一份实现迟早和按钮不一致：按钮改了过滤参数、改了入库口径，热键还在跑老的，
    出的数就对不上。所以这里只负责「切到选品页 + 代按一次」。
    """
    wb = _workbench(app)
    if wb is None:
        return None
    from . import web_actions
    if action_id == "stop":
        if not _running(wb):
            _say(app, wb, "当前没有在跑的任务，不用停。")
            return None
        web_actions.dispatch(wb, "act:pick_stop")
        return True
    if _running(wb):
        _say(app, wb, "已经在跑了，先停再开。", "warn")
        return None
    # 先切到选品页：不切的话进度和结果全打在看不见的页面上，按了像没反应
    try:
        wb.show_selection()
    except Exception as e:
        from . import swallow
        swallow.note("hotkeys.start_nav", e, level=swallow.MANUAL)

    def fire() -> None:
        try:
            web_actions.dispatch(wb, "act:pick_start")
        except Exception as e:
            from . import swallow
            swallow.note("hotkeys.start_dispatch", e, level=swallow.MANUAL)

    try:
        wb.after(420, fire)          # 等页面切完再派发，否则 toast 会打在旧页上
    except Exception as e:
        from . import swallow
        swallow.note("hotkeys.start_after", e, level=swallow.MANUAL)
    return True


def run_action(app, action_id: str):
    """执行一个动作。Tk 按键和网页上报都走这里，行为只有一份。"""
    if app is None:
        return None
    _log_action(app, action_id)
    if action_id == "settings":
        return app.act_settings()
    if action_id == "search":
        return app.focus_search()
    if action_id in _WB_METHOD:
        wb = _workbench(app)
        if wb is None:
            return None
        out = getattr(wb, _WB_METHOD[action_id])()
        # 宿主没起来时导航是静默失败的：兜底把工作台本体抬上来，别让按键像没反应。
        if not _any_visible(app):
            try:
                wb.deiconify()
                wb.lift()
                wb.focus_force()
            except Exception as e:
                from . import swallow
                swallow.note("hotkeys.raise_workbench", e)
        return out
    if action_id == "cost":
        from .settings_ui import open_settings
        win = open_settings(app)
        try:
            win._show("data")
        except Exception as e:
            from . import swallow
            swallow.note("hotkeys.jump_cost_page", e)
        return win
    if action_id in ("start", "stop"):
        return _run_pipeline(app, action_id)
    if action_id == "doctor":
        return app.act_doctor_report()
    if action_id == "weekly":
        return app.act_weekly_report()
    return None


def spec_to_action(spec: str) -> str:
    """网页报上来的组合键 → 动作 id；没绑定就返回空串。

    网页（WebView2 里的网页层/选品页）拿不到 Tk 的按键，只能把组合键原文发过来，
    由这里按当前配置判一次。键位配置只有一份，网页不缓存。
    """
    canon = parse(spec)
    if not canon:
        return ""
    by_spec = _STATE.get("by_spec") or {}
    return str(by_spec.get(canon, ""))


def _dispatch(app, action_id):
    try:
        run_action(app, action_id)
    except Exception as e:                       # 热键不能把主循环带崩
        from . import swallow
        swallow.note("hotkeys.dispatch." + str(action_id), e, level=swallow.MANUAL)
        names = dict((a[0], a[1]) for a in ACTIONS)
        try:
            app.log(f"快捷键 {names.get(action_id, action_id)} 执行失败：{e}", "warn")
        except Exception as e2:
            swallow.note("hotkeys.dispatch.log", e2)
    return "break"


def mapping_of(cfg: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """序列 → 动作 id。同一序列被两个动作抢，先出现的赢，后者记在 conflicts 里。"""
    conf = keys_of(cfg)
    out: Dict[str, str] = {}
    for aid in ACTION_IDS:
        seq = to_sequence(conf.get(aid) or "")
        if not seq or seq in out:
            continue
        out[seq] = aid
    return out


def conflicts_of(cfg: Optional[Dict[str, Any]]) -> List[str]:
    conf = keys_of(cfg)
    seen: Dict[str, str] = {}
    dup: List[str] = []
    for aid in ACTION_IDS:
        spec = conf.get(aid) or ""
        if not spec:
            continue
        if spec in seen:
            dup.append(spec)
        else:
            seen[spec] = aid
    return dup


def install(app, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """按配置绑键；重复调用只补新序列，旧序列不重复叠加。"""
    conf = cfg if cfg is not None else getattr(app, "cfg", None)
    seq_map = mapping_of(conf)
    _STATE["app"] = app
    _STATE["map"] = seq_map
    # 网页那一路要用「组合键原文 → 动作」，顺手存一份
    keys = keys_of(conf)
    by_spec: Dict[str, str] = {}
    for aid in ACTION_IDS:
        spec = keys.get(aid) or ""
        if spec and spec not in by_spec:
            by_spec[spec] = aid
    _STATE["by_spec"] = by_spec
    bound = _STATE["bound"]
    for seq, aid in seq_map.items():
        if seq in bound:
            continue
        try:
            app.bind_all(seq, lambda _e, s=seq: _dispatch(_STATE.get("app"), _STATE["map"].get(s)), add="+")
            bound.add(seq)
        except Exception:
            continue
    return seq_map


def summary() -> str:
    seq_map = _STATE.get("map") or {}
    if not seq_map:
        return "hotkeys none"
    names = dict((a[0], a[1]) for a in ACTIONS)
    parts = [f"{seq}={names.get(aid, aid)}" for seq, aid in sorted(seq_map.items())]
    return "hotkeys " + str(len(parts)) + " | " + ", ".join(parts)