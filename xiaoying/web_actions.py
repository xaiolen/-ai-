"""三页银白静态稿（路线 A）→ Python 流水线动作桥接。

静态页里的按钮经 ``window.chrome.webview.postMessage('act:<name>')``（可选
``act:<name>:<json>``）把动作送到驾驶舱宿主，``cockpit_web`` 在 on_message 里
转调 :func:`dispatch`。

落地原则（与本轮架构决策一致）：

* **后端可独立完成**（备份库、导出 CSV、保存利润模板等）：直接在后台线程调
  ``selection_store`` / ``config``，结果经 ``host.js`` 回灌页面 toast，不碰 Tk 控件。
* **强依赖原生交互控件**（跑榜、暂停、停止、续跑、历史、登录）：静态稿只作入口，
  兜底切回既有 Tk 原生工作台（``_open_workbench``），再调对应既有方法，复用现有
  流水线 / 日志 / 结果表。
* 纯前端交互（平台切换、分页、搜索、重置示例）不走本模块，留在页面内。

注意：后台线程一律不直接碰 Tk；需要回主线程的 UI 动作统一 ``ui.after(0, ...)``。
"""
import json
import threading
from typing import Any, Callable, Dict, Optional

from . import app_log


# ------------------------------------------------------------- 宿主 / 回灌

def _host(ui: Any) -> Optional[Any]:
    """取驾驶舱 WebView2 宿主；路线 A 未就绪或已回退原生时返回 None。"""
    try:
        from . import cockpit_web
        st = cockpit_web._state(ui)
        return (st or {}).get("host")
    except Exception:
        return None


def toast(ui: Any, msg: str, kind: str = "info") -> None:
    """经宿主向页面注入 toast；页面需暴露全局 ``window.__xyToast(msg, kind)``。

    宿主不可用时静默降级，只写应用日志，不抛异常打断主线程。
    """
    msg = str(msg)
    try:
        host = _host(ui)
        if host is not None:
            body = ("try{window.__xyToast&&window.__xyToast(%s,%s);}catch(e){}"
                    % (json.dumps(msg, ensure_ascii=False), json.dumps(kind)))
            host.js(body)
    except Exception as exc:
        app_log.error("web-toast", exc, msg[:120])
    app_log.info("web-act", msg)


def _after(ui: Any, ms: int, fn: Callable[[], None]) -> None:
    try:
        ui.after(ms, fn)
    except Exception as exc:
        app_log.error("web-after", exc)


def _worker_alive(ui: Any) -> bool:
    w = getattr(ui, "worker", None)
    return bool(w and getattr(w, "is_alive", lambda: False)())


# ------------------------------------------------------------- 后端动作

def _export_all(ui: Any) -> None:
    """全平台商品库导出 CSV + JSON，后台线程写盘，结果回主线程 toast。"""
    from . import selection_data, selection_store

    def work() -> None:
        paths = []
        total = 0
        for plat in selection_data.PLATFORMS.keys():
            try:
                res = selection_store.export_latest(plat)
                total += int(res.get("count") or 0)
                paths.append(str(res.get("csv") or ""))
            except Exception as exc:
                app_log.error("web-export", exc, plat)
        paths = [p for p in paths if p]

        def done() -> None:
            if paths:
                toast(ui, f"已导出 {total} 个商品：{paths[0]}", "ok")
            else:
                toast(ui, "商品库暂无数据可导出，先跑一轮选品。", "warn")

        _after(ui, 0, done)

    threading.Thread(target=work, daemon=True, name="web-export").start()


def _backup_db(ui: Any) -> None:
    """整库备份到 backup 目录，后台线程拷贝，避免大库冻界面。"""
    from . import selection_store

    def work() -> None:
        try:
            path = selection_store.backup_database()
            size_mb = selection_store.database_size() / 1024 / 1024

            def done() -> None:
                toast(ui, f"数据库已备份：{path}（当前库 {size_mb:.1f} MB）", "ok")
        except Exception as exc:
            app_log.error("web-backup", exc)

            def done() -> None:
                toast(ui, f"备份失败：{exc}", "error")

        _after(ui, 0, done)

    threading.Thread(target=work, daemon=True, name="web-backup").start()


def _save_profit_template(ui: Any, payload: Dict[str, Any]) -> None:
    """把利润页参数存入 config.json 的 profit_template 段。"""
    from . import config

    data = dict(payload.get("params") or payload or {})
    if not data:
        toast(ui, "没有可保存的利润参数。", "warn")
        return

    def work() -> None:
        try:
            cfg = config.load_config()
            cfg["profit_template"] = data
            config.save_config(cfg)

            def done() -> None:
                toast(ui, "利润模板已保存。", "ok")
        except Exception as exc:
            app_log.error("web-profit-template", exc)

            def done() -> None:
                toast(ui, f"保存模板失败：{exc}", "error")

        _after(ui, 0, done)

    threading.Thread(target=work, daemon=True, name="web-profit-template").start()


# ------------------------------------------------------------- 兜底原生

def _ensure_native(ui: Any, kind: str, then: Optional[str] = None,
                   then_arg: Any = None, delay: int = 320) -> None:
    """隐藏静态稿、拉起既有 Tk 原生工作台；可选延迟调用原生方法。

    首次构建原生工作台是异步的（after 30ms 建板），所以目标方法延迟一帧再调，
    给控件留出就绪时间；原生方法内部也有控件存在性判断兜底。
    """
    def go_native() -> None:
        try:
            ui._open_workbench(kind)
        except Exception as exc:
            app_log.error("web-native", exc, kind)
            toast(ui, "打开原生工作台失败。", "error")
            return
        if not then:
            return

        def later() -> None:
            try:
                fn = getattr(ui, then, None)
                if callable(fn):
                    if then_arg is None:
                        fn()
                    else:
                        fn(then_arg)
                else:
                    app_log.warn("web-native-then", None, f"缺少原生方法 {then}")
            except Exception as exc:
                app_log.error("web-native-then", exc, then)

        _after(ui, delay, later)

    _after(ui, 0, go_native)


def _pick_start(ui: Any) -> None:
    """开始选品：兜底原生工作台后走既有跑榜入口（含未登录自动登录流程）。"""
    _ensure_native(ui, "selection", then="_start_pipeline")


def _pick_resume(ui: Any) -> None:
    """继续上次任务：读最近一次运行参数，兜底原生后续跑。"""
    from . import selection_store

    last = selection_store.latest_run()
    params = dict((last or {}).get("params") or {})
    if not params:
        toast(ui, "没有可续跑的历史任务，先开始一轮选品。", "warn")
        return

    def go() -> None:
        _ensure_native(ui, "selection", then="_begin_run", then_arg=params)

    _after(ui, 0, go)


def _pick_history(ui: Any) -> None:
    _ensure_native(ui, "selection", then="_show_run_history")


def _pick_pause(ui: Any) -> None:
    if not _worker_alive(ui):
        toast(ui, "当前没有在跑的任务。", "warn")
        return
    _after(ui, 0, lambda: ui._toggle_pause())


def _pick_stop(ui: Any) -> None:
    if not _worker_alive(ui):
        toast(ui, "当前没有在跑的任务。", "warn")
        return
    _after(ui, 0, lambda: ui._stop_pipeline())


def _open_login(ui: Any) -> None:
    """登录：兜底原生工作台后打开平台登录面板（扫码 / 验证码）。"""
    _ensure_native(ui, "selection", then="_open_login_page")


# ------------------------------------------------------------- 占位动作

def _todo(ui: Any, what: str) -> None:
    """尚未在静态稿内接通的动作：明确提示在原生页操作，不做假反馈。"""
    toast(ui, f"「{what}」需在原生工作台操作，下版接入静态页。", "warn")


# ------------------------------------------------------------- 分发

_ACTIONS: Dict[str, Callable[[Any, Dict[str, Any]], None]] = {
    # 选品
    "pick_start": lambda ui, p: _pick_start(ui),
    "pick_resume": lambda ui, p: _pick_resume(ui),
    "pick_history": lambda ui, p: _pick_history(ui),
    "pick_pause": lambda ui, p: _pick_pause(ui),
    "pick_stop": lambda ui, p: _pick_stop(ui),
    "pick_export": lambda ui, p: _export_all(ui),
    "pick_preset": lambda ui, p: _todo(ui, "保存筛选预设"),
    "pick_batch": lambda ui, p: _todo(ui, "批量操作"),
    # 商品库
    "lib_backup": lambda ui, p: _backup_db(ui),
    "lib_export": lambda ui, p: _export_all(ui),
    "lib_delete": lambda ui, p: _todo(ui, "删除选中"),
    "lib_retry_img": lambda ui, p: _todo(ui, "重试缺图"),
    "lib_merge": lambda ui, p: _todo(ui, "合并重复主题"),
    # 利润（参数表暂未接可编辑输入，先占位；_save_profit_template 留待后续接入）
    "profit_save": lambda ui, p: _todo(ui, "保存利润模板"),
    "profit_import": lambda ui, p: _todo(ui, "导入店铺费率"),
    # 登录
    "login": lambda ui, p: _open_login(ui),
}


def dispatch(ui: Any, text: str) -> None:
    """解析 ``act:<name>`` / ``act:<name>:<json>`` 并分发到对应处理器。"""
    body = text[len("act:"):].strip()
    if not body:
        return
    name, raw = body, ""
    if ":" in body:
        name, raw = body.split(":", 1)
    payload: Dict[str, Any] = {}
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                payload = parsed
        except Exception:
            payload = {}

    handler = _ACTIONS.get(name)
    if handler is None:
        toast(ui, f"未知动作：{name}", "warn")
        return
    try:
        handler(ui, payload)
    except Exception as exc:
        app_log.error("web-dispatch", exc, name)
        toast(ui, f"动作「{name}」执行失败：{exc}", "error")
