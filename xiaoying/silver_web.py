"""银白工作台（docs/workbench/silver.html）的 WebView2 承载层。

和 cockpit_web.py 同一套宿主，只是换了 vhost / 入口页：
- 就绪后把本机真实数据灌给页面：window.XY.setData({stats, library, profit, traffic})
- 页面里点「开始选品 / 连接后台 / 运行流程」→ postMessage('open:xxx')
  → 转调 ui 上原有的 Tk 业务页，真活儿仍在旧页面里跑。
- 环境变量 XIAOYING_NO_SILVER=1 可退回深色驾驶舱。
- 环境变量 XIAOYING_COCKPIT_DARK=1 也退回深色驾驶舱（老界面留存开关）。
"""
import json
import os
import sqlite3
import time
from pathlib import Path

from .cockpit_host import CockpitHost

_APP_DIR = Path(__file__).resolve().parent.parent
_DOCS = _APP_DIR / "docs" / "workbench"
_RUNTIME = _APP_DIR / "runtime" / "webview2"
_STORAGE = _RUNTIME / "workbench_storage"
_ENTRY = "silver.html"
_VHOST = "xiaoying.workbench"
_DB = _APP_DIR / "runtime" / "selection" / "selection_store.db"
_CONFIG = _APP_DIR / "config.json"

_OPEN_MAP = {
    "open:selection": "show_selection",
    "open:products": "show_products",
    "open:profit": "show_profit",
    "open:traffic": "show_traffic",
}

# 自带主页：浏览器标签新建后的落地页（本地，零外网）
_BROWSER_HOME = "https://www.fastmoss.com/zh/dashboard"


def disabled() -> bool:
    return (os.environ.get("XIAOYING_NO_SILVER") == "1"
            or os.environ.get("XIAOYING_COCKPIT_DARK") == "1")


def enabled() -> bool:
    """银白工作台已停用：首页永久回退到深色网页驾驶舱 cockpit_web。

    本模块文件保留在包内（历史回退开关 / 排查用），但不再接管首页、
    不再创建 WebView2 承载层。
    """
    return False


# ---------------------------------------------------------------- 数据采集
def _num(value, default: float = 0.0) -> float:
    text = str(value if value is not None else "").replace(",", "")
    for junk in ("RM", "rm", "%", " ", "件"):
        text = text.replace(junk, "")
    try:
        return float(text)
    except Exception:
        return default


def _load_rows(limit: int = 400):
    rows = []
    if not _DB.exists():
        return rows
    try:
        conn = sqlite3.connect(str(_DB), timeout=8)
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "SELECT platform, product_key, payload_json, first_seen, last_seen "
            "FROM products ORDER BY last_seen DESC LIMIT ?", (int(limit),))
        for r in cur:
            try:
                payload = json.loads(r["payload_json"] or "{}")
            except Exception:
                payload = {}
            rows.append((str(r["platform"] or ""), payload,
                         str(r["first_seen"] or ""), str(r["last_seen"] or "")))
        conn.close()
    except Exception:
        return []
    return rows


def _platform_label(raw: str) -> str:
    low = (raw or "").lower()
    if "fastmoss" in low:
        return "FastMoss"
    if "douyin" in low or "抖音" in raw:
        return "TikTok"
    return raw.upper() if raw else "TikTok"


def _lib_item(platform: str, payload: dict, first_seen: str, last_seen: str) -> dict:
    stamp = (str(payload.get("采集时间") or first_seen or last_seen or "")).strip()
    return {
        "t": str(payload.get("标题") or payload.get("title") or "").strip() or "（无标题）",
        "platform": _platform_label(platform),
        "rank": int(_num(payload.get("排名") or payload.get("rank"))),
        "c": str(payload.get("类目") or payload.get("category") or "—"),
        "price": _num(payload.get("售价下限")),
        "ship": _num(payload.get("运费")),
        "com": _num(payload.get("佣金比例")),
        "sales": int(_num(payload.get("总销量"))),
        "d7": int(_num(payload.get("近7天销量"))),
        "heat": int(_num(payload.get("人气指标"))),
        "inf": int(_num(payload.get("关联达人"))),
        "ai": int(_num(payload.get("AI分"))),
        "date": stamp[:10],
        "checked": False,
    }


def _traffic() -> dict:
    """流量页指标：本机商品库 + 观测历史能算出来的才是真的，算不出的给 None。"""
    out = {"ctr": None, "uv": None, "sales": None, "gmv": None, "cvr": None,
           "series": [], "note": "", "opts": []}
    if not _DB.exists():
        out["note"] = "本机还没有商品库，先跑一轮选品"
        return out
    rows = []
    try:
        conn = sqlite3.connect(str(_DB), timeout=8)
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "SELECT observed_at, gmv7, sales7 FROM observations ORDER BY observed_at")
        rows = [dict(r) for r in cur]
        conn.close()
    except Exception:
        rows = []

    if not rows:
        out["note"] = "还没有采集观测记录，跑一轮选品后这里会自动出数"
        return out

    sales = sum(int(_num(r.get("sales7"))) for r in rows)
    gmv = sum(_num(r.get("gmv7")) for r in rows)
    days, by_day = set(), {}
    for r in rows:
        day = str(r.get("observed_at") or "")[:10]
        if not day:
            continue
        days.add(day)
        by_day[day] = by_day.get(day, 0.0) + _num(r.get("gmv7"))
    if len(days) >= 2:
        out["series"] = [round(by_day[d], 2) for d in sorted(by_day)]

    out["sales"] = sales
    out["gmv"] = gmv
    if gmv and sales and len(days) >= 1:
        # 客单价 = GMV / 销量，只用来给一条口径提示，不当转化率
        aov = gmv / sales if sales else 0
        out["note"] = ("FastMoss 观测 · {0} 个时点 / {1} 天 · 近 7 天 GMV RM{2:,.0f}、销量 {3:,} 件"
                       .format(len(rows), len(days), gmv, sales))
        head = "本机近 7 天 GMV 合计 RM{:,.0f}，销量 {:,.0f} 件。".format(gmv, sales)
        if aov:
            head = ("本机近 7 天 GMV 合计 RM{:,.0f}，销量 {:,.0f} 件，客单价约 RM{:.2f}。"
                    .format(gmv, sales, aov))
        out["opts"] = [
            head,
            "CTR / UV / 转化率需要 TK 卖家后台登录后才有，本机商品库给不出来，这里留空不编造。",
        ]
    else:
        out["note"] = "观测记录里缺 GMV / 销量，跑一轮完整选品后再看"
    return out


def _profit() -> dict:
    """利润页口径：读 config.json 的 profit 段，映射到页面输入框的 key。"""
    if not _CONFIG.exists():
        return {}
    try:
        cfg = json.loads(_CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {}
    p = cfg.get("profit") or {}
    if not isinstance(p, dict):
        return {}
    mapped = {}
    pairs = [
        ("commission", "platform_rate", 100),
        ("payment", "payment_rate", 100),
        ("influencer", "creator_rate", 100),
        ("tax", "tax_rate", 100),
        ("duty", "duty_rate", 100),
        ("target", "min_margin", 100),
        ("ad", "ad_cost_myr", 1),
        ("last", "last_cost_myr", 1),
        ("store", "wh_cost_myr", 1),
        ("other", "other_cost_myr", 1),
    ]
    for key, src, scale in pairs:
        if src in p and p[src] not in (None, ""):
            try:
                mapped[key] = round(float(p[src]) * scale, 4)
            except Exception:
                pass
    return mapped


def _home(library_count: int) -> dict:
    """首页「本机数据概况」：观测条数、去重商品、最近一轮运行状态。"""
    run_cn = {"ok": "完成", "done": "完成", "failed": "失败",
              "stopped": "已停止", "running": "运行中"}
    out = {"obs": 0, "prod": 0, "lastObs": "", "run": "未跑过", "runD": "—",
           "libTitle": "商品库 · 共 %d 个商品 · 本机实时" % library_count,
           "trafficSub": ("从本机商品库与 FastMoss 观测记录聚合；"
                          "点击率 / 访客数 / 转化率要卖家后台登录后才有，没有就留空，不编造。")}
    if not _DB.exists():
        return out
    try:
        conn = sqlite3.connect(str(_DB), timeout=8)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT COUNT(*) AS n, MAX(observed_at) AS t, COUNT(DISTINCT product_id) AS p "
            "FROM observations").fetchone()
        out["obs"] = int(row["n"] or 0)
        out["prod"] = int(row["p"] or 0)
        if row["t"]:
            out["lastObs"] = str(row["t"])[:16]
        r = conn.execute(
            "SELECT status, done, total, started_at FROM runs "
            "ORDER BY started_at DESC LIMIT 1").fetchone()
        if r:
            cn = run_cn.get(str(r["status"]).lower(), str(r["status"]))
            out["run"] = "%s · %s/%s" % (cn, int(r["done"] or 0), int(r["total"] or 0))
            out["runD"] = str(r["started_at"] or "")[:16]
        conn.close()
    except Exception:
        pass
    return out


def collect() -> dict:
    rows = _load_rows()
    library = [_lib_item(*r) for r in rows]
    today = time.strftime("%Y-%m-%d")
    today_count = sum(1 for r in rows if (r[2] or "").startswith(today))
    margin_min = 0.18
    try:
        cfg = json.loads(_CONFIG.read_text(encoding="utf-8")) if _CONFIG.exists() else {}
        margin_min = float((cfg.get("profit") or {}).get("min_margin", 0.18) or 0.18)
    except Exception:
        pass
    ok = 0
    for r in rows:
        rate = _num(r[1].get("估算净利率"))
        if rate and rate > 1:  # 存的是百分数
            rate = rate / 100.0
        if rate >= margin_min:
            ok += 1
    try:
        conn = sqlite3.connect(str(_DB), timeout=6)
        watch = int(conn.execute("select count(*) from watchlist").fetchone()[0] or 0)
        conn.close()
    except Exception:
        watch = 0
    return {
        "stats": {"library": len(library), "today": today_count, "ok": ok, "nodes": watch},
        "home": _home(len(library)),
        "library": library,
        "profit": _profit(),
        "traffic": _traffic(),
    }


# ---------------------------------------------------------------- 宿主
def _state(ui):
    return getattr(ui, "_silver_web_state", None)


def _push(ui, keys=None) -> None:
    st = _state(ui)
    if not st or not st.get("ready") or not st.get("host"):
        return
    try:
        data = collect()
    except Exception:
        return
    if keys:
        data = {k: v for k, v in data.items() if k in keys}
    try:
        st["host"].js("window.XY && window.XY.setData(" + json.dumps(data, ensure_ascii=False) + ")")
        st["pushed_at"] = time.time()
    except Exception:
        pass


def _on_browser(ui, text: str) -> None:
    """网页顶部 tabstrip 的浏览器指令 -> 内嵌 WebView2（workbench_browser）。"""
    from . import workbench_browser as wb
    cmd = text[len("browser:"):].strip()
    try:
        from .cockpit_host import _log
        _log("browser cmd " + cmd[:60])
    except Exception:
        pass
    try:
        if cmd in ("new", "open", ""):
            ui.after(0, lambda: wb.open_url(ui, _BROWSER_HOME))
        elif cmd.startswith("goto:"):
            url = cmd[5:].strip()
            if url and "://" not in url:
                url = "https://" + url
            ui.after(0, lambda u=url: wb.navigate(ui, u))
        elif cmd.startswith("top:"):
            wb.set_top(ui, cmd[4:].strip())
        elif cmd == "back":
            ui.after(0, lambda: wb.back(ui))
        elif cmd == "forward":
            ui.after(0, lambda: wb.forward(ui))
        elif cmd == "reload":
            ui.after(0, lambda: wb.reload(ui))
        elif cmd == "close":
            ui.after(0, lambda: _close_browser(ui))
    except Exception:
        pass


def _close_browser(ui) -> None:
    from . import workbench_browser as wb
    try:
        wb.close(ui)
    except Exception:
        pass
    try:
        st = _state(ui)
        if st and st.get("host"):
            st["host"].js("window.XY && window.XY.setBrowser(false)")
    except Exception:
        pass


def _create(ui):
    if not (_DOCS / _ENTRY).exists():
        return None
    log_path = _APP_DIR / "logs" / "silver_web.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        log_path = Path(os.environ.get("TEMP", ".")) / "silver_web.log"

    st = {"host": None, "ready": False, "failed": False, "geo": None,
          "visible": True, "pushed_at": 0.0, "log": str(log_path)}
    os.environ["XIAOYING_COCKPIT_LOG"] = st["log"]

    def on_ready(ok: bool, err: str) -> None:
        st["ready"] = ok
        if ok:
            st["failed"] = False
            # 就绪后 300ms 再灌数据：页面脚本已跑完，window.XY 一定存在
            try:
                ui.after(300, lambda: _push(ui))
                ui._home_dirty = True
                ui.after(30, ui._draw_home_now)
            except Exception:
                pass
        else:
            st["failed"] = True
            try:
                app = getattr(ui, "app", None)
                if app is not None and hasattr(app, "log"):
                    app.log("银白工作台引擎启动失败，回退旧驾驶舱：" + (err or "")[:120], "warn")
            except Exception:
                pass

    def on_message(text: str) -> None:
        text = (text or "").strip()
        if text.startswith("data:"):
            ui_after_push = lambda: _push(ui)
            try:
                ui.after(0, ui_after_push)
            except Exception:
                pass
            return
        if text.startswith("browser:"):
            _on_browser(ui, text)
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
            ui, _DOCS, _STORAGE,
            webview2_runtime=_RUNTIME if (_RUNTIME / "msedgewebview2.exe").exists() else None,
            ready_cb=on_ready, on_message=on_message,
            vhost=_VHOST, entry=_ENTRY)
        host.start()
        st["host"] = host
    except Exception:
        return None
    ui._silver_web_state = st
    return st


def draw(ui, w: int, h: int) -> bool:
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
    try:
        tk_hwnd = int(ui.winfo_id())
    except Exception:
        tk_hwnd = 0
    if tk_hwnd and st.get("tk_hwnd") != tk_hwnd:
        st["tk_hwnd"] = tk_hwnd
        st["geo"] = None
        host.reparent(ui)

    cv = ui.home
    try:
        cv.delete("all")
        ui._home_hits = []
        cv.create_rectangle(0, 0, w, h, fill="#ECEEF1", outline="", tags="web_bg")
    except Exception:
        pass

    geo = (0, 0, int(w), int(h))
    if st["geo"] != geo:
        host.resize(*geo)
        st["geo"] = geo
    if not st["ready"]:
        # 未就绪也已画好浅底占位，先占住首页，别让旧驾驶舱再往上画一版
        return True

    if time.time() - float(st.get("pushed_at") or 0) > 8:
        _push(ui)

    host.show()
    st["visible"] = True
    # 浏览器标签开着时，页面重绘会把它压到下层，这里重新贴回 chrome 下沿并置顶
    try:
        from . import workbench_browser as wb
        wb.sync(ui)
    except Exception:
        pass
    return True


def sync_geometry(ui) -> None:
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
    try:
        from . import workbench_browser as wb
        (wb.sync if visible else wb.close)(ui)
    except Exception:
        pass
    if visible:
        _push(ui)


def invalidate(ui) -> None:
    """别处改了数据（跑完选品、删商品）后调一下，下次进首页会重灌。"""
    st = _state(ui)
    if st:
        st["pushed_at"] = 0.0


def shutdown(ui) -> None:
    st = _state(ui)
    if st and st.get("host"):
        try:
            st["host"].stop()
        except Exception:
            pass
    try:
        from . import workbench_browser as wb
        wb.shutdown(ui)
    except Exception:
        pass
