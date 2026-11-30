"""工作台内嵌浏览器：第二个 WebView2，叠在银白页面 chrome 下方显示。

取代原来的「独立浏览器壳窗口」：不再弹出带原生标题栏的多标签窗口，
浏览器标签、地址栏一律由工作台网页（silver.html 顶部 tabstrip）绘制，
真实网页渲染由这里的 WebView2 负责，位置严格卡在 chrome 下沿。

- 与 silver_web 共用 CockpitHost（同一套 SetParent + SetWindowPos 机制）
- 独立 UserData 目录 runtime/webview2/browser_storage，登录态与工作台隔离、可持久化
- 外部网页没有 hb 心跳，创建后关掉宿主的「无心跳自动重载」，否则 20 秒白重载三次
"""
from pathlib import Path

from .cockpit_host import CockpitHost

_APP_DIR = Path(__file__).resolve().parent.parent
_RUNTIME = _APP_DIR / "runtime" / "webview2"
_STORAGE = _RUNTIME / "browser_storage"
_DOCS = _APP_DIR / "docs"
_VHOST = "xiaoying.browser"
DEFAULT_TOP = 108


def state(ui):
    return getattr(ui, "_wb_browser", None)


def _hwnd(ui):
    try:
        return int(ui.home.winfo_id())
    except Exception:
        return 0


def _ensure(ui, url=None):
    st = state(ui)
    if st and st.get("host"):
        if url:
            st["host"].navigate(url)
            st["url"] = url
        return st
    st = {"host": None, "ready": False, "failed": False, "url": url or "",
          "top": DEFAULT_TOP, "geo": None, "visible": False}
    ui._wb_browser = st
    docs = _DOCS if _DOCS.exists() else _APP_DIR

    def on_ready(ok, err):
        st["ready"] = bool(ok)
        st["failed"] = not ok
        if ok:
            try:
                host = st.get("host")
                if host is not None:
                    host._hb_giveup = True      # 外部网页没有 hb，别自动重载
                    host._hb_limit = 1e9
                if url:
                    host.navigate(url)
                _place(ui, st)
                ui.after(0, lambda: _show(ui, st))
            except Exception:
                pass
        else:
            try:
                app = getattr(ui, "app", None)
                if app is not None and hasattr(app, "log"):
                    app.log("内嵌浏览器引擎启动失败：" + (err or "")[:120], "warn")
            except Exception:
                pass

    try:
        host = CockpitHost(
            ui.home, docs, _STORAGE,
            webview2_runtime=(_RUNTIME if (_RUNTIME / "msedgewebview2.exe").exists() else None),
            ready_cb=on_ready, on_message=None,
            vhost=_VHOST, entry="browser-home.html",
            start_url=(url or None), cdp_port=0)
        host.start()
        st["host"] = host
    except Exception:
        st["failed"] = True
        return st
    return st


def _place(ui, st):
    host = st.get("host")
    if not host:
        return
    try:
        w = int(ui.home.winfo_width())
        h = int(ui.home.winfo_height())
    except Exception:
        return
    if w < 80 or h < 80:
        return
    top = max(40, int(st.get("top") or DEFAULT_TOP))
    geo = (0, top, w, max(120, h - top))
    if st.get("geo") != geo:
        host.resize(*geo)
        st["geo"] = geo


def _notify(ui, st, on):
    """告诉工作台网页：进/出浏览器模式（隐藏 .shell、换标签名与地址）。"""
    sil = getattr(ui, "_silver_web_state", None)
    if not sil or not sil.get("host"):
        return
    try:
        import json
        url = json.dumps(st.get("url") or "", ensure_ascii=False)
        sil["host"].js("window.XY && window.XY.setBrowser(%s, %s)"
                       % ("true" if on else "false", url))
    except Exception:
        pass


def _show(ui, st):
    host = st.get("host")
    if not host:
        return
    _place(ui, st)
    host.show()
    st["visible"] = True
    _notify(ui, st, True)


def open_url(ui, url):
    """打开/切换浏览器标签；url 为空时停在浏览器主页。"""
    st = _ensure(ui, url)
    if st.get("ready"):
        _show(ui, st)
    return st


def set_top(ui, top):
    """网页回报 chrome 底沿像素高度，浏览器内容区就从这个 y 开始。"""
    st = state(ui)
    if not st:
        return
    try:
        st["top"] = max(40, int(top))
        st["geo"] = None
    except Exception:
        return
    if st.get("visible"):
        _place(ui, st)


def navigate(ui, url):
    st = _ensure(ui, url)
    host = st.get("host")
    if host:
        if not st.get("ready"):
            st["url"] = url
        else:
            st["geo"] = None
            _show(ui, st)


def back(ui):
    _js(ui, "history.back()")


def forward(ui):
    _js(ui, "history.forward()")


def reload(ui):
    _js(ui, "location.reload()")


def _js(ui, body):
    st = state(ui)
    if st and st.get("host"):
        try:
            st["host"].js(body)
        except Exception:
            pass


def close(ui):
    st = state(ui)
    if not st or not st.get("host"):
        return
    try:
        st["host"].hide()
    except Exception:
        pass
    st["visible"] = False


def sync(ui):
    """工作台重绘/尺寸变化后调用：保持浏览器矩形与 chrome 下沿一致并置顶。"""
    st = state(ui)
    if not st or not st.get("visible") or not st.get("host"):
        return
    _place(ui, st)
    try:
        st["host"].show()
    except Exception:
        pass


def shutdown(ui):
    st = state(ui)
    if st and st.get("host"):
        try:
            st["host"].stop()
        except Exception:
            pass
