"""业务页 WebView2 集成：把 docs/pages 下的三页（选品 / 商品库 / 利润）嵌进首页画布。

- 首页不归网页层：首页由 Tk 大屏按本机商品库真实数据绘制（大屏整屏样例值的旧
  cockpit 页已下线），所以 draw() 在“当前是首页”时直接返回 False。
- navigate_page(ui, key)：key ∈ selection / products / profit 时切网页页；
  key == "home" 时藏起网页窗口，交回 Tk 首页。
- 网页里点「业务入口」→ postMessage('open:xxx') → 这里转调 ui 的对应跳转方法。
- 环境变量 XIAOYING_NO_WEB_COCKPIT=1 可整体退回 Tk 原生版。
"""
import os
from pathlib import Path

from .cockpit_host import CockpitHost

_APP_DIR = Path(__file__).resolve().parent.parent
# 宿主目录固定在 docs 根，三页静态稿在 pages/ 子目录。
_DOCS = _APP_DIR / "docs"
_RUNTIME = _APP_DIR / "runtime" / "webview2"
_STORAGE = _RUNTIME / "cockpit_storage"

_OPEN_MAP = {
    "open:selection": "show_selection",
    "open:products": "show_products",
    "open:profit": "show_profit",
}

# 业务静态页 → 相对 docs 根的入口文件。
# 驾驶舱大屏已下线：它整屏数值都是写死的样例，电商口径的数据不允许展示假值。
# 现在只保留三页真实数据界面（选品 / 商品库 / 利润），首页由 Tk 大屏按本机商品库绘制。
_PAGE_URL = {
    "selection": "pages/pick.html",
    "products": "pages/lib.html",
    "profit": "pages/profit.html",
}
_ENTRY_PAGE = "selection"
# 网页内 nav 的 data-pg → 内部页 key
_PG_TO_KEY = {"home": "home", "pick": "selection", "lib": "products", "profit": "profit"}


def _state(ui):
    return getattr(ui, "_cockpit_web_state", None)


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
        tip.title("驾驶舱提示")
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
    if not (docs / _PAGE_URL[_ENTRY_PAGE]).exists():
        return None
    log_path = _APP_DIR / "runtime" / "logs" / "cockpit_web.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        log_path = Path(os.environ.get("TEMP", ".")) / "cockpit_web.log"

    st = {"host": None, "ready": False, "failed": False, "geo": None, "visible": False,
          "page": "home", "log": str(log_path)}
    os.environ["XIAOYING_COCKPIT_LOG"] = st["log"]

    def on_ready(ok: bool, err: str) -> None:
        st["ready"] = ok
        if ok:
            st["failed"] = False
            # 引擎起好了但页面还没被请求：保持隐藏，首页仍由 Tk 绘制。
            if st.get("page") in _PAGE_URL:
                try:
                    ui._home_dirty = True
                    ui.after(30, ui._draw_home_now)
                except Exception:
                    pass
        else:
            st["failed"] = True
            st["error"] = err
            # 引擎起不来（缺 WebView2 运行时 / 被安全软件拦）时给一句人话，
            # 不然用户切到选品页只看到一片深底，完全不知道发生了什么。
            try:
                _notify(ui, "业务页面的网页引擎没能启动，已自动回退到原生列表。\n"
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
        if text == "open:settings":
            try:
                ui.after(0, lambda: _open_settings(ui))
            except Exception:
                pass
            return
        # 页面内 nav 点击：三页之间切 URL；点「首页」交回 Tk 大屏
        if text.startswith("page:"):
            key = text[len("page:"):].strip()
            if key == "home" or key in _PAGE_URL:
                ui.after(0, lambda k=key: navigate_page(ui, k))
            return
        # 静态稿按钮动作：跑榜 / 导出 / 备份 / 存库 / 登录等桥接回 Python 流水线
        if text.startswith("act:"):
            try:
                from . import web_actions
                ui.after(0, lambda t=text: web_actions.dispatch(ui, t))
            except Exception:
                pass
            return
        fn = _OPEN_MAP.get(text)
        if not fn:
            return
        try:
            ui.after(0, lambda f=fn: getattr(ui, f)())
        except Exception:
            pass

    try:
        host = CockpitHost(
            ui, docs, _STORAGE,
            webview2_runtime=_RUNTIME if (_RUNTIME / "msedgewebview2.exe").exists() else None,
            ready_cb=on_ready, on_message=on_message,
            entry=_PAGE_URL[_ENTRY_PAGE])
        host.start()
        st["host"] = host
    except Exception:
        return None
    ui._cockpit_web_state = st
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

    # 首页归 Tk 大屏：网页层只承担三页业务页。当前在首页就直接交还绘制权，
    # 同时把网页窗口藏起来，别挡着 Tk 画的真实数据大屏。
    if st.get("page") not in _PAGE_URL:
        if st.get("visible"):
            st["visible"] = False
            try:
                host.hide()
            except Exception:
                pass
        return False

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


def navigate_page(ui, key: str) -> None:
    """在同一宿主内切换到驾驶舱或三页静态稿（路线 A）。

    key: home / selection / products / profit。宿主未就绪或起不来时静默返回，
    调用方可回退到 Tk 原生页流程。
    """
    st = _state(ui)
    if not st:
        return
    # 首页不是网页页：藏起宿主，交回 Tk 大屏重画
    if key == "home":
        st["page"] = "home"
        if st.get("visible"):
            st["visible"] = False
            try:
                st["host"].hide()
            except Exception:
                pass
        try:
            ui._home_dirty = True
            ui.after(30, ui._draw_home_now)
        except Exception:
            pass
        return
    if key not in _PAGE_URL:
        return
    if not st.get("host"):
        return
    host = st["host"]
    vhost = getattr(host, "vhost", "xiaoying.cockpit")
    url = f"https://{vhost}/{_PAGE_URL[key]}"
    try:
        host.navigate(url)
        st["page"] = key
        host.show()
        st["visible"] = True
        # 导航完成后把内存真实行 / 主图回灌到对应静态稿（内部走 when_ready 排队）
        try:
            from . import web_actions
            web_actions.hydrate(ui, key)
        except Exception:
            pass
    except Exception:
        pass


def crash_info(ui):
    """最近一次渲染进程崩溃的 (次数, 时间戳)；没崩过返回 (0, 0)。"""
    st = _state(ui)
    host = (st or {}).get("host")
    if host is None:
        return (0, 0.0)
    return (getattr(host, "crash_n", 0), getattr(host, "crash_at", 0.0))


def current_page(ui) -> str:
    st = _state(ui)
    return (st or {}).get("page", "home")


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


def set_visible(ui, visible: bool) -> None:
    st = _state(ui)
    if not st or not st.get("host"):
        return
    if st.get("visible") == visible:
        return
    st["visible"] = visible
    try:
        (st["host"].show if visible else st["host"].hide)()
    except Exception:
        pass


def shutdown(ui) -> None:
    st = _state(ui)
    if st and st.get("host"):
        try:
            st["host"].stop()
        except Exception:
            pass
