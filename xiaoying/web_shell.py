"""WebView2 宿主：把 docs/shell.html 嵌进首页画布。

shell.html 只承载三个业务页（半自动选品 / 商品库 / 利润测算），三页各占一个全尺寸
iframe 预载，切页只切 opacity——不换文档，所以没有"黑一下"。

- draw(ui, w, h) -> bool：接管首页返回 True；未就绪时先画深底返回 False，
  就绪回调里置 dirty 触发重画，下一帧无缝切到网页版。
- open_view(ui, key)：在 shell 内切到选品 / 商品库 / 利润测算。
- set_visible(ui, visible)：藏起 / 亮出网页窗口。
- 环境变量 XIAOYING_NO_WEB_COCKPIT=1 可退回旧 Tk 位图版。
"""
import contextlib
import os
import time
from pathlib import Path

from .web_host import WebHost

_APP_DIR = Path(__file__).resolve().parent.parent
_DOCS = _APP_DIR / "docs"
_RUNTIME = _APP_DIR / "runtime" / "webview2"
_STORAGE = _RUNTIME / "web_storage"
# 内嵌浏览器独立视图的第二 WebView2 实例：独立用户数据目录、独立调试端口（0=不开）。
# 与主壳 web_storage 分离，避免两套实例抢同一 UserData 目录 / 调试端口。
_BROWSER_STORAGE = _RUNTIME / "browser_storage"
_BROWSER_HOME = "browser_home.html"
# 业务页侧边栏宽度（五份页面 grid-template-columns:180px 1fr 一致）。
# 浏览器独立视图只铺右侧主区，左侧这条导航栏始终留在主壳上，不被第二实例盖住。
_SIDEBAR_W = 180

_OPEN_MAP = {
    "open:selection": "show_selection",
    "open:products": "show_products",
    "open:profit": "show_profit",
}

# 业务静态页 → 相对 docs 根的入口文件。
_PAGE_URL = {
    "selection": "pages/pick.html",
    "products": "pages/lib.html",
    "profit": "pages/profit.html",
    "festival": "pages/calendar.html",
    "policy": "pages/policy.html",
    "settings": "pages/settings.html",
}
# 网页内 nav 的 data-pg → 内部页 key
_PG_TO_KEY = {"pick": "selection", "lib": "products", "profit": "profit",
              "calendar": "festival", "policy": "policy", "settings": "settings"}
# shell 文档本身（宿主 entry，也是外部浏览器打开的默认页）
SHELL = "shell.html"


# 当前主壳 widget 引用：供后台线程（流水线 / 浏览器服务）在没有 ui 入参时取第二实例。
_UI = None


def current_ui():
    """当前主壳 widget；网页壳未创建时返回 None。"""
    return _UI


def current_bhost():
    """取第二实例（内嵌浏览器）WebHost；未起壳 / 未起身返回 None。"""
    st = _state(_UI)
    return (st or {}).get("bhost")


def notify(text: str) -> None:
    """非模态通知浮层：把需登录等提示挂到当前壳窗口，不挡操作、不中止流程。"""
    ui = current_ui()
    if ui is None:
        return
    _notify(ui, str(text or ""))


def _state(ui):
    if ui is None:
        return None
    return getattr(ui, "_web_shell_state", None)


def page_rel(key: str) -> str:
    """页 key → docs 下的入口文件（桌面小球拿它拼外部浏览器地址）。"""
    return _PAGE_URL.get(str(key or "selection"), _PAGE_URL["selection"])


def current_page(ui) -> str:
    """当前停在哪一页：selection / products / profit，拿不到就当半自动选品。"""
    st = _state(ui)
    return str((st or {}).get("page") or "selection")


_NOTIFY_MAX = 3  # 同屏最多并存的提示条数，超出挤掉最早一条


def _notify(ui, text: str) -> None:
    """把引擎失败 / 未登录等原因写进应用日志，并在界面挂一条非模态 Toast。

    轻量队列：同文去重避免逐商品刷屏；纵向堆叠、逐条 6s 销毁；不挡主操作。
    """
    try:
        app = getattr(ui, "app", None)
        if app is not None and hasattr(app, "log"):
            app.log(text.replace("\n", " "), "warn")
    except Exception:
        pass
    try:
        import tkinter as tk
        queue = getattr(ui, "_xy_notify_wins", None)
        if queue is None:
            queue = []
            ui._xy_notify_wins = queue
        # 同文去重：存活队列里已有相同提示则不再重复挂。
        if any(t.get("text") == text and t.get("win") is not None and t["win"].winfo_exists()
               for t in queue):
            return
        # 超上限挤掉最早一条。
        while len(queue) >= _NOTIFY_MAX:
            old = queue.pop(0)
            try:
                w = old.get("win")
                if w is not None and w.winfo_exists():
                    w.destroy()
            except Exception:
                pass
        tip = tk.Toplevel(ui)
        tip.title("小莹提示")
        tip.overrideredirect(True)
        tip.attributes("-topmost", True)
        tip.configure(bg="#141c22")
        tk.Label(tip, text=text, bg="#141c22", fg="#d9e6e6", justify="left",
                 font=("Microsoft YaHei UI", 9), padx=16, pady=12).pack()
        x = ui.winfo_rootx() + 40
        y = ui.winfo_rooty() + 90 + len(queue) * 56
        tip.geometry(f"+{x}+{y}")
        entry = {"win": tip, "text": text}
        queue.append(entry)
        ui._xy_notify_win = tip
        tip.after(6000, lambda: _destroy_notify(ui, tip, entry))
    except Exception:
        pass


def _destroy_notify(ui, tip, entry=None) -> None:
    try:
        tip.destroy()
    except Exception:
        pass
    queue = getattr(ui, "_xy_notify_wins", None)
    if queue and entry in queue:
        queue.remove(entry)
    if getattr(ui, "_xy_notify_win", None) is tip:
        ui._xy_notify_win = None


def disabled() -> bool:
    return os.environ.get("XIAOYING_NO_WEB_COCKPIT") == "1"


def _create(ui):
    docs = _DOCS
    if not (docs / SHELL).exists():
        return None
    log_path = _APP_DIR / "runtime" / "logs" / "web_shell.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        log_path = Path(os.environ.get("TEMP", ".")) / "web_shell.log"

    st = {"host": None, "ready": False, "failed": False, "geo": None, "visible": True,
          "log": str(log_path),
          # 第二实例（内嵌浏览器独立视图）：lazy 起停，初始隐藏
          "bhost": None, "bready": False, "bvisible": False, "bgeo": None}
    os.environ["XIAOYING_WEB_HOST_LOG"] = st["log"]

    def on_ready(ok: bool, err: str) -> None:
        st["ready"] = ok
        if ok:
            st["failed"] = False
            # 就绪后立即接管：置 dirty 让 Tk 下一帧把画布让给网页
            try:
                ui._home_dirty = True
                ui.after(30, ui._draw_home_now)
            except Exception:
                pass
        else:
            st["failed"] = True
            st["error"] = err
            # 引擎起不来（缺 WebView2 运行时 / 被安全软件拦）时给一句人话，
            # 不然用户看到的只是"首页一直黑着"，完全不知道发生了什么。
            try:
                _notify(ui, "网页引擎没能启动，已自动回退到旧版绘制。\n"
                            "如长期如此，可在设置里点「补取运行资源」重新下载 WebView2。\n\n"
                            + (err or "").splitlines()[-1][:160])
            except Exception:
                pass

    def on_message(text: str) -> None:
        if text == "boot:painted":
            # 页面交出第一帧：可以揭幕了（开机全程 alpha 0，等的就是这个信号）
            try:
                fn = getattr(ui, "_reveal_apply", None)
                if callable(fn):
                    ui.after(0, fn)
            except Exception:
                pass
            return
        if text.startswith("probe:"):
            # 网页脚本自证：确认某段 JS 真的加载进了页面，排障时看这条在不在
            try:
                from .web_host import _log as _plog
                _plog(text)
            except Exception as e:
                from . import swallow
                swallow.note("web_shell.probe", e)
            return
        if text == "open:settings":
            try:
                ui.after(0, lambda: _open_settings(ui))
            except Exception:
                pass
            return
        # 命令面板直达：动作 id 直通热键动作表（与按键同一套 run_action）
        if text.startswith("action:"):
            aid = text[len("action:"):].strip()
            app = getattr(ui, "app", None)
            if app is not None:
                try:
                    from . import hotkeys
                    ui.after(0, lambda a=aid: hotkeys.run_action(app, a))
                except Exception as e:
                    from . import swallow
                    swallow.note("web_shell.action", e, level=swallow.MANUAL)
            return
        # 侧栏点击：browser 进内嵌浏览器独立视图；业务页先退回业务层再切 iframe
        if text.startswith("page:"):
            key = text[len("page:"):].strip()
            if key == "browser":
                ui.after(0, lambda: open_browser(ui))
            elif key in _PAGE_URL:
                ui.after(0, lambda k=key: (close_browser(ui), open_view(ui, k)))
            return
        # 静态稿按钮动作：跑榜 / 导出 / 备份 / 存库 / 登录等桥接回 Python 流水线
        if text.startswith("act:"):
            try:
                from . import web_actions
                ui.after(0, lambda t=text: web_actions.dispatch(ui, t))
            except Exception:
                pass
            return
        # 网页里的组合键已停用：界面不再绑定任何快捷键，hot: 消息不再触发动作。
        if text.startswith("hot:"):
            return
        fn = _OPEN_MAP.get(text)
        if not fn:
            return
        try:
            ui.after(0, lambda f=fn: getattr(ui, f)())
        except Exception:
            pass

    try:
        host = WebHost(
            ui, docs, _STORAGE,
            webview2_runtime=_RUNTIME if (_RUNTIME / "msedgewebview2.exe").exists() else None,
            ready_cb=on_ready, on_message=on_message,
            entry=SHELL)
        host.start()
        st["host"] = host
    except Exception:
        return None
    global _UI
    _UI = ui
    ui._web_shell_state = st
    return st


def _ensure_bhost(ui):
    """懒起第二 WebView2 实例（内嵌浏览器独立视图）。

    复用主壳 WebHost 的嵌入 SetParent、尺寸跟随、首帧闸、消息桥、空闲闸门、崩溃自愈；
    独立用户数据目录、cdp_port=0 不开调试端口，与主壳实例隔离。
    """
    st = _state(ui)
    if st is None:
        return None
    if st.get("bhost") is not None:
        return st["bhost"]

    def on_b_ready(ok: bool, err: str) -> None:
        st["bready"] = ok

    def on_b_message(text: str) -> None:
        # 第二实例主页发回业务页：退回业务层再切 iframe；其余消息只记录，不回灌主壳。
        if text == "hb":
            return
        if text.startswith("probe:shop:"):
            # 店铺旁听探针回传：解析后落库（后台线程写 shop_page_metric）。
            try:
                import json as _json
                payload = _json.loads(text[len("probe:shop:"):])
                from . import probe_collector
                probe_collector.record_shop_probe(payload)
            except Exception as e:
                swallow.note("web_shell.probe_shop", e)
            return
        if text.startswith("page:"):
            bkey = text[len("page:"):].strip()
            if bkey in _PAGE_URL:
                ui.after(0, lambda k=bkey: (close_browser(ui), open_view(ui, k)))
            return
        with contextlib.suppress(Exception):
            from .web_host import _log as _blog
            _blog("browser-host " + text[:120])

    try:
        runtime = _RUNTIME if (_RUNTIME / "msedgewebview2.exe").exists() else None
        bhost = WebHost(
            ui, _DOCS, _BROWSER_STORAGE,
            webview2_runtime=runtime,
            ready_cb=on_b_ready, on_message=on_b_message,
            entry=_BROWSER_HOME, cdp_port=0, with_toolbar=True, enable_probe=True)
        bhost.start()
        st["bhost"] = bhost
        # 起身后先藏起：等用户切到浏览器视图再 show，避免盖在业务层上
        with contextlib.suppress(Exception):
            bhost.hide()
    except Exception as exc:
        from . import swallow
        swallow.note("web_shell.bhost_ensure", exc)
        return None
    return st["bhost"]


def open_browser(ui) -> bool:
    """切到内嵌浏览器视图：主壳保持显示，第二实例只铺右侧主区（侧边栏留在左）。"""
    st = _state(ui)
    if not st or st.get("failed"):
        return False
    bh = _ensure_bhost(ui)
    if bh is None:
        return False
    # 主壳不隐藏：左侧 180px 侧边栏一直在原处，第二实例只盖红线右侧的主内容区。
    bh.show()
    cv = getattr(ui, "home", None)
    if cv is not None:
        with contextlib.suppress(Exception):
            w, h = cv.winfo_width(), cv.winfo_height()
            if w >= 80 and h >= 80:
                bw = max(80, int(w) - _SIDEBAR_W)
                bh.resize(_SIDEBAR_W, 0, bw, int(h))
                st["bgeo"] = (_SIDEBAR_W, 0, bw, int(h))
    st["bvisible"] = True
    st["page"] = "browser"
    return True


def close_browser(ui) -> bool:
    """从浏览器视图退回业务层：藏第二实例；主壳全程未藏，无需重新 show。"""
    st = _state(ui)
    if not st:
        return False
    bh = st.get("bhost")
    if bh is not None:
        with contextlib.suppress(Exception):
            bh.hide()
    st["bvisible"] = False
    if st.get("page") == "browser":
        st["page"] = "selection"
    return True


def _open_settings(ui):
    for name in ("_open_settings", "open_settings", "_show_settings", "show_settings"):
        fn = getattr(ui, name, None)
        if callable(fn):
            try:
                fn()
            except Exception:
                pass
            return


def draw(ui, w: int, h: int) -> bool:
    """首页画布接管入口。返回 True 表示首页由网页版负责。"""
    if disabled():
        return False
    st = _state(ui)
    if st is None:
        st = _create(ui)
        if st is None:
            return False
    if st["failed"]:
        return False

    host = st["host"]

    # 挂在顶层窗口 HWND（稳定，不随画布重建销毁）；画布销毁重建无需重挂
    try:
        tk_hwnd = int(ui.winfo_id())
    except Exception:
        tk_hwnd = 0
    if tk_hwnd and st.get("tk_hwnd") != tk_hwnd:
        st["tk_hwnd"] = tk_hwnd
        st["geo"] = None  # 重新挂父后强制重发一次尺寸
        host.reparent(ui)

    cv = ui.home
    # 网页就绪前，先把画布刷成同款深底兜底
    try:
        cv.delete("all")
        ui._home_hits = []
        cv.create_rectangle(0, 0, w, h, fill="#04080b", outline="", tags="web_bg")
    except Exception:
        pass

    # 尺寸命令先进队列
    geo = (0, 0, int(w), int(h))
    if st["geo"] != geo:
        host.resize(*geo)
        st["geo"] = geo
    if not st["ready"]:
        return False

    # 让网页窗口铺满画布并显示：只在"由藏到显"时发命令。
    # 每次重绘都 ShowWindow + SetWindowPos(HWND_TOP) 会强制整张网页层重新
    # 合成一遍（1920 宽实测一次 90~400ms），拖完窗口那一下的卡顿就出在这。
    if not st.get("visible"):
        _ambient(ui, False)
        host.show()
        st["visible"] = True
    return True


def sync_geometry(ui) -> None:
    """窗口正在被拖动/缩放时，只把新尺寸推给网页窗口，不做整页重绘。

    以前缩放要等 180ms 防抖结束才重画，期间网页停在旧尺寸，边缘露出一条底色，
    看着就是"跟不上的卡"。尺寸同步本身只是一次 SetWindowPos，很便宜。
    """
    st = _state(ui)
    if not st or st.get("failed"):
        return
    host = st.get("host")
    cv = getattr(ui, "home", None)
    if not host or cv is None:
        return
    try:
        if not cv.winfo_exists():
            return
        w, h = cv.winfo_width(), cv.winfo_height()
        if w < 80 or h < 80:
            return
    except Exception:
        return
    geo = (0, 0, int(w), int(h))
    if st.get("visible") and st.get("geo") != geo:
        try:
            host.resize(*geo)
            st["geo"] = geo
        except Exception:
            pass
    bh = st.get("bhost")
    if bh is not None and st.get("bvisible"):
        with contextlib.suppress(Exception):
            bw = max(80, int(w) - _SIDEBAR_W)
            bgeo = (_SIDEBAR_W, 0, bw, int(h))
            if st.get("bgeo") != bgeo:
                bh.resize(*bgeo)
                st["bgeo"] = bgeo


def open_view(ui, key: str) -> bool:
    """在 shell 文档内切换业务页（选品 / 商品库 / 利润测算）。

    走 shell.html 里的 #appview 内嵌 iframe，**不做整文档导航**：
    WebView2 换文档会把画布清空几帧，那就是用户一直说的"切页黑一下"。
    返回 True 表示已交给页面处理；False 表示宿主不可用，调用方可回退。
    """
    st = _state(ui)
    if not st or not st.get("host") or not st.get("ready"):
        return False
    host = st["host"]
    if key == "home":          # 旧调用口径：回首页 = 回半自动选品
        key = "selection"
    if key not in _PAGE_URL:
        return False
    st["page"] = key
    with contextlib.suppress(Exception):
        host.js("xyOpenView('%s')" % key)
    # 切页先出画面、再灌数据：hydrate 要查库 + 拼 JSON + 注入，
    # 同步跑会把这一下压在切页那一帧前面（实测选品页顿 94ms、利润页 67ms）。
    # 这里挪到切完 90ms 之后再跑，画面先行，数据随后补上；切走前要复核没切走。
    def _later() -> None:
        try:
            if _state(ui).get("page") != key:
                return                      # 这 90ms 里又切走了，别再灌旧页
            from . import web_actions
            t0 = time.perf_counter()
            web_actions.hydrate(ui, key)
            cost = (time.perf_counter() - t0) * 1000
            if cost > 40:
                from . import app_log
                app_log.info("切页回灌 %s 用了 %.0fms（切页本身已先行）" % (key, cost))
        except Exception as exc:
            from . import swallow
            swallow.note("web_shell.open_view_hydrate", exc)
    try:
        ui.after(90, _later)
    except Exception:
        _later()
    return True


def reload(ui) -> None:
    """整文档重载 shell：渲染进程恢复 / 用户点"刷新页面"时用。

    正常切页不走这里（切页只切 iframe 显隐），所以这把"重载会黑一下"
    只出现在异常恢复场景。
    """
    st = _state(ui)
    if not st or not st.get("host"):
        return
    host = st["host"]
    vhost = getattr(host, "vhost", "xiaoying.web")
    key = current_page(ui)
    with contextlib.suppress(Exception):
        host.navigate(f"https://{vhost}/{SHELL}")
        st["page"] = key
        host.show()
        st["visible"] = True
    try:
        from . import web_actions
        web_actions.hydrate(ui, key)
    except Exception as exc:
        from . import swallow
        swallow.note("web_shell.reload_hydrate", exc)


def crash_info(ui):
    """最近一次渲染进程崩溃的 (次数, 时间戳)；没崩过返回 (0, 0)。"""
    st = _state(ui)
    host = (st or {}).get("host")
    if host is None:
        return (0, 0.0)
    return (getattr(host, "crash_n", 0), getattr(host, "crash_at", 0.0))


def refresh_hydrate(ui) -> None:
    """内存行变化（跑完一轮 / 删除 / 重试缺图）后，对当前已打开的选品 / 商品库
    静态稿重新回灌一次；不在这两页或宿主未就绪时静默返回。"""
    st = _state(ui)
    if not st or not st.get("host"):
        return
    key = st.get("page")
    if key not in ("selection", "products"):
        return
    try:
        from . import web_actions
        if key == "products":
            # 跑完一轮/删过东西，库真的变了：先作废缓存，否则会推旧行
            web_actions._drop_lib_cache(ui)
        web_actions.hydrate(ui, key)
    except Exception:
        pass


def _ambient(ui, on: bool) -> None:
    """网页层盖满窗口时，Tk 的背景星场/极光整块被遮住，继续按 22ms 重绘只是白烧 CPU。

    它和网页抢的是同一个主线程：网页滚动时一半的力气花在画看不见的星星上，
    手感就是"滑一下、顿一下"。这里跟着网页层的可见性开关。
    """
    fn = getattr(ui, "_ambient_resume" if on else "_ambient_pause", None)
    if not callable(fn):
        return
    with contextlib.suppress(Exception):
        fn()


def set_visible(ui, visible: bool) -> None:
    st = _state(ui)
    if not st or not st.get("host"):
        return
    if st.get("visible") == visible:
        return
    st["visible"] = visible
    if visible:
        _ambient(ui, False)
    with contextlib.suppress(Exception):
        (st["host"].show if visible else st["host"].hide)()
    bh = st.get("bhost")
    if bh is not None:
        with contextlib.suppress(Exception):
            if visible and st.get("bvisible"):
                bh.show()
            else:
                bh.hide()
    if not visible:
        _ambient(ui, True)


def shutdown(ui) -> None:
    st = _state(ui)
    if st and st.get("host"):
        _ambient(ui, True)
        try:
            st["host"].stop()
        except Exception:
            pass
    bh = (st or {}).get("bhost")
    if bh is not None:
        with contextlib.suppress(Exception):
            bh.stop()
