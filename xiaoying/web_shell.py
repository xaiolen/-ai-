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
from pathlib import Path

from .web_host import WebHost

_APP_DIR = Path(__file__).resolve().parent.parent
_DOCS = _APP_DIR / "docs"
_RUNTIME = _APP_DIR / "runtime" / "webview2"
_STORAGE = _RUNTIME / "web_storage"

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
}
# 网页内 nav 的 data-pg → 内部页 key
_PG_TO_KEY = {"pick": "selection", "lib": "products", "profit": "profit",
              "calendar": "festival", "policy": "policy"}
# shell 文档本身（宿主 entry，也是外部浏览器打开的默认页）
SHELL = "shell.html"


def _state(ui):
    return getattr(ui, "_web_shell_state", None)


def page_rel(key: str) -> str:
    """页 key → docs 下的入口文件（桌面小球拿它拼外部浏览器地址）。"""
    return _PAGE_URL.get(str(key or "selection"), _PAGE_URL["selection"])


def current_page(ui) -> str:
    """当前停在哪一页：selection / products / profit，拿不到就当半自动选品。"""
    st = _state(ui)
    return str((st or {}).get("page") or "selection")


def _notify(ui, text: str) -> None:
    """把引擎失败的原因写进应用日志，并在界面上挂一条非模态提示（不挡操作）。"""
    try:
        app = getattr(ui, "app", None)
        if app is not None and hasattr(app, "log"):
            app.log(text.replace("\n", " "), "warn")
    except Exception:
        pass
    try:
        import tkinter as tk
        # 同一窗口上重复报错时先清掉旧提示，避免多条浮层叠在一起挡界面。
        old = getattr(ui, "_xy_notify_win", None)
        if old is not None:
            try:
                if old.winfo_exists():
                    old.destroy()
            except Exception:
                pass
        tip = tk.Toplevel(ui)
        tip.title("小莹提示")
        tip.overrideredirect(True)
        tip.attributes("-topmost", True)
        tip.configure(bg="#141c22")
        tk.Label(tip, text=text, bg="#141c22", fg="#d9e6e6", justify="left",
                 font=("Microsoft YaHei UI", 9), padx=16, pady=12).pack()
        tip.geometry(f"+{ui.winfo_rootx() + 40}+{ui.winfo_rooty() + 90}")
        ui._xy_notify_win = tip
        tip.after(6000, lambda: _destroy_notify(ui, tip))
    except Exception:
        pass


def _destroy_notify(ui, tip) -> None:
    try:
        tip.destroy()
    except Exception:
        pass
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
          "log": str(log_path)}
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
        # 三页静态稿侧栏点击：在同一 shell 文档内切显隐，不做整文档导航
        if text.startswith("page:"):
            key = text[len("page:"):].strip()
            if key in _PAGE_URL:
                ui.after(0, lambda k=key: open_view(ui, k))
            return
        # 静态稿按钮动作：跑榜 / 导出 / 备份 / 存库 / 登录等桥接回 Python 流水线
        if text.startswith("act:"):
            try:
                from . import web_actions
                ui.after(0, lambda t=text: web_actions.dispatch(ui, t))
            except Exception:
                pass
            return
        # 网页里的组合键：焦点在 WebView2 上时 Tk 收不到按键，由网页报上来，
        # 这里按当前配置判一次再执行（键位只有 config.json 一份）。
        if text.startswith("hot:"):
            spec = text[len("hot:"):]
            app = getattr(ui, "app", None)
            if app is None:
                return
            try:
                from . import hotkeys
                aid = hotkeys.spec_to_action(spec)
                # 走宿主的日志口：这一路出问题时能一眼看出「键到了没 / 绑了没」
                from .web_host import _log as _hlog
                _hlog(f"hot {spec} -> {aid or '未绑定'}")
            except Exception as e:
                from . import swallow
                swallow.note("web_shell.hotkey", e)
                return
            if aid:
                try:
                    ui.after(0, lambda a=aid: hotkeys.run_action(app, a))
                except Exception as e:
                    from . import swallow
                    swallow.note("web_shell.hotkey_run", e, level=swallow.MANUAL)
                # 全局搜索：除聚焦指令框外，把壳层命令面板一并弹出来
                if aid == "search":
                    try:
                        host = (st or {}).get("host")
                        if host is not None and hasattr(host, "js"):
                            host.js("window.__xyOpenCommandPanel&&window.__xyOpenCommandPanel()")
                    except Exception:
                        pass
            else:
                try:
                    app.log(f"网页按键 {spec} 未绑定动作", "info")
                except Exception as e:
                    from . import swallow
                    swallow.note("web_shell.hotkey_log", e)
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
    ui._web_shell_state = st
    return st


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
    if not st or st.get("failed") or not st.get("visible"):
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
    if st.get("geo") != geo:
        try:
            host.resize(*geo)
            st["geo"] = geo
        except Exception:
            pass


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
    try:
        from . import web_actions
        web_actions.hydrate(ui, key)
    except Exception as exc:
        from . import swallow
        swallow.note("web_shell.open_view_hydrate", exc)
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
