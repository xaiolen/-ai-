"""驾驶舱 WebView2 集成：把 cockpit.html（本地 ECharts）嵌进首页画布。

- draw(ui, w, h) -> bool：接管首页返回 True；未就绪时先画深底返回 False，
  就绪回调里置 dirty 触发重画，下一帧无缝切到网页版。
- set_visible(ui, visible)：跳去选品/商品库等业务页时藏起网页窗口，回首页再亮出来。
- 网页里点「业务入口」→ postMessage('open:xxx') → 这里转调 ui 的对应跳转方法。
- 环境变量 XIAOYING_NO_WEB_COCKPIT=1 可退回旧 Tk 位图版。
"""
import base64
import contextlib
import os
from pathlib import Path

from .cockpit_host import CockpitHost

_APP_DIR = Path(__file__).resolve().parent.parent
# 宿主目录上移到 docs 根：驾驶舱在 cockpit/ 子目录，三页静态稿在 pages/ 子目录，
# 同一个 WebView2 实例据此 navigate 到两套页面（路线 A 复用宿主）。
_DOCS = _APP_DIR / "docs"
_RUNTIME = _APP_DIR / "runtime" / "webview2"
_STORAGE = _RUNTIME / "cockpit_storage"

_OPEN_MAP = {
    "open:selection": "show_selection",
    "open:products": "show_products",
    "open:profit": "show_profit",
}

# 业务静态页 → 相对 docs 根的入口文件；home 回驾驶舱。
_PAGE_URL = {
    "home": "cockpit/cockpit.html",
    "selection": "pages/pick.html",
    "products": "pages/lib.html",
    "profit": "pages/profit.html",
}
# 网页内 nav 的 data-pg → 内部页 key
_PG_TO_KEY = {"home": "home", "pick": "selection", "lib": "products", "profit": "profit"}


def _state(ui):
    return getattr(ui, "_cockpit_web_state", None)


def page_rel(key: str) -> str:
    """页 key → docs 下的入口文件（桌面小球拿它拼外部浏览器地址）。"""
    return _PAGE_URL.get(str(key or "home"), _PAGE_URL["home"])


def current_page(ui) -> str:
    """当前停在哪一页：home / selection / products / profit。

    宿主状态里 page 由 open_view / navigate_page 维护；拿不到就当工作台，
    宁可打开总览，也不要指到一个不存在的页面。
    """
    st = _state(ui)
    if not st:
        return "home"
    return str(st.get("page") or "home")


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
    if not (docs / "cockpit" / "cockpit.html").exists():
        return None
    log_path = _APP_DIR / "runtime" / "logs" / "cockpit_web.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        log_path = Path(os.environ.get("TEMP", ".")) / "cockpit_web.log"

    st = {"host": None, "ready": False, "failed": False, "geo": None, "visible": True,
          "log": str(log_path)}
    os.environ["XIAOYING_COCKPIT_LOG"] = st["log"]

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
                _notify(ui, "驾驶舱网页引擎没能启动，已自动回退到旧版绘制。\n"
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
        # 三页静态稿侧栏点击：在同一宿主内切换 URL，不走 Tk 原生业务页
        if text == "nav:done":
            # 新文档已加载：稍等一拍再撤遮罩，让首帧先落到画布上
            with contextlib.suppress(Exception):
                ui.after(120, lambda: _veil_hide(ui))
            return
        if text.startswith("page:"):
            key = text[len("page:"):].strip()
            if key in _PAGE_URL:
                ui.after(0, lambda k=key: _goto(ui, k))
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
                from .cockpit_host import _log as _hlog
                _hlog(f"hot {spec} -> {aid or '未绑定'}")
            except Exception as e:
                from . import swallow
                swallow.note("cockpit_web.hotkey", e)
                return
            if aid:
                try:
                    ui.after(0, lambda a=aid: hotkeys.run_action(app, a))
                except Exception as e:
                    from . import swallow
                    swallow.note("cockpit_web.hotkey_run", e, level=swallow.MANUAL)
            else:
                try:
                    app.log(f"网页按键 {spec} 未绑定动作", "info")
                except Exception as e:
                    from . import swallow
                    swallow.note("cockpit_web.hotkey_log", e)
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
            entry="cockpit/cockpit.html")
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
    # 切页遮罩期间不许动画布：清屏会把贴在画布上的冻结帧一起删掉，
    # 底下就是空的（用户看到的又是"黑一下"）。等遮罩撤了再正常接管。
    veiled = bool(st.get("veil_id"))
    if not veiled:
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
    if not st.get("visible") and not veiled:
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
    """在驾驶舱文档内切换业务页（选品 / 商品库 / 利润测算 / 回工作台）。

    走的是 cockpit.html 里的 #appview 内嵌 iframe，**不做整文档导航**：
    WebView2 换文档会把画布清空几帧，那就是用户一直说的"切页黑一下"。
    返回 True 表示已交给页面处理；False 表示宿主不可用，调用方可回退。
    """
    st = _state(ui)
    if not st or not st.get("host") or not st.get("ready"):
        return False
    host = st["host"]
    if key == "home":
        st["page"] = "home"
        with contextlib.suppress(Exception):
            host.js("xyCloseView()")
        return True
    if key not in _PAGE_URL or key == "home":
        return False
    st["page"] = key
    with contextlib.suppress(Exception):
        host.js("xyOpenView('%s')" % key)
    try:
        from . import web_actions
        web_actions.hydrate(ui, key)
    except Exception as exc:
        from . import swallow
        swallow.note("cockpit_web.open_view_hydrate", exc)
    return True


def _goto(ui, key: str) -> None:
    """页面里点导航：优先同文档切换，宿主不支持时才退回整文档导航。"""
    if open_view(ui, key):
        return
    navigate_page(ui, key)


def navigate_page(ui, key: str) -> None:
    """在同一宿主内切换到驾驶舱或三页静态稿（路线 A）。

    key: home / selection / products / profit。宿主未就绪或起不来时静默返回，
    调用方可回退到 Tk 原生页流程。

    切页是整文档导航，WebView2 会先把画布清成底色几帧——屏幕上看就是"黑一下"，
    这也是用户反复说的"闪屏"。所以先贴一张当前画面（veil），再把网页层藏起来，
    等新文档导航完（nav:done）再撤。抓图失败就直接走原流程，遮罩绝不挡操作。
    """
    if key not in _PAGE_URL:
        return
    st = _state(ui)
    if not st or not st.get("host"):
        return
    host = st["host"]
    vhost = getattr(host, "vhost", "xiaoying.cockpit")
    url = f"https://{vhost}/{_PAGE_URL[key]}"
    veiled = _veil_show(ui)
    try:
        host.navigate(url)
        st["page"] = key
        if veiled:
            # 兜底：导航事件丢了也要把画面放出来，不能一直停在旧帧上
            with contextlib.suppress(Exception):
                ui.after(2500, lambda: _veil_hide(ui))
        else:
            host.show()
            st["visible"] = True
        # 导航完成后把内存真实行 / 主图回灌到对应静态稿（内部走 when_ready 排队）
        try:
            from . import web_actions
            web_actions.hydrate(ui, key)
        except Exception:
            pass
    except Exception:
        _veil_hide(ui)


def _veil_show(ui) -> bool:
    """切页前把"现在这一屏"贴在画布上，然后藏掉网页子窗口。成功返回 True。"""
    st = _state(ui)
    if not st or not st.get("host"):
        return False
    cv = getattr(ui, "home", None)
    if cv is None or st.get("veil_id"):
        return False
    try:
        png = st["host"].snapshot_png()
    except Exception:
        png = None
    if not png:
        return False
    try:
        import tkinter as tk
        img = tk.PhotoImage(data=base64.b64encode(png).decode("ascii"))
        st["veil_img"] = img                       # 必须留引用，否则被回收成空白
        st["veil_id"] = cv.create_image(0, 0, anchor="nw", image=img)
        cv.tag_raise(st["veil_id"])
        st["host"].hide()
        st["visible"] = False
        return True
    except Exception:
        _veil_hide(ui)
        return False


def _veil_hide(ui) -> None:
    """撤掉切页遮罩并把网页层放出来。可重复调用。"""
    st = _state(ui)
    if not st:
        return
    host = st.get("host")
    if host is not None:
        with contextlib.suppress(Exception):
            host.show()
            st["visible"] = True
    vid = st.pop("veil_id", None)
    img = st.pop("veil_img", None)
    cv = getattr(ui, "home", None)
    if vid and cv is not None:
        def _drop(vid=vid, img=img, cv=cv):
            # 网页层比画布高，多留一帧再删，撤遮罩那一下不会露出画布底
            with contextlib.suppress(Exception):
                cv.delete(vid)

        with contextlib.suppress(Exception):
            cv.after(220, _drop)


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
