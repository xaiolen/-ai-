"""三页银白静态稿（路线 A）→ Python 流水线动作桥接。

静态页里的按钮经 ``window.chrome.webview.postMessage('act:<name>')``（可选
``act:<name>:<json>``）把动作送到网页层宿主，``web_shell`` 在 on_message 里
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
import re
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import app_log
from . import swallow


# ------------------------------------------------------------- 宿主 / 回灌

def _host(ui: Any) -> Optional[Any]:
    """取网页层 WebView2 宿主；路线 A 未就绪或已回退原生时返回 None。"""
    try:
        from . import web_shell
        st = web_shell._state(ui)
        return (st or {}).get("host")
    except Exception as e:
        swallow.note("web_actions:_host:33", e)
        return None


def toast(ui: Any, msg: str, kind: str = "info") -> None:
    """经宿主向当前页面注入 toast；页面需暴露 ``window.__xyToast(msg, kind)``。

    注入跑在顶层 shell 文档，函数定义在各 iframe 里，必须走 shell 的
    ``xyPageCall`` 转发到当前激活页——直接在顶层找 ``window.__xyToast``
    永远是 undefined，toast 会静默落空。宿主不可用时静默降级，只写应用日志。
    """
    msg = str(msg)
    try:
        host = _host(ui)
        if host is not None:
            body = ("window.xyPageCall&&window.xyPageCall('__xyToast',[%s,%s])"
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


def _lib_delete(ui: Any, payload: Dict[str, Any]) -> None:
    """按前端勾选的 (platform, product_key) 批量删除本机商品库。"""
    from . import selection_store

    raw = payload.get("items") or []
    items = [(str(i.get("platform") or ""), str(i.get("key") or "")) for i in raw]
    items = [(p, k) for p, k in items if p and k]
    if not items:
        toast(ui, "还没有勾选要删除的商品。", "warn")
        return
    # 后端再拦一道：整库删除必须带 all_ok。
    # 前端那个「打字确认」万一被绕过（脚本、旧页面缓存），这里兜住。
    try:
        total = int(selection_store.count_products())
    except Exception:  # noqa: BLE001
        total = 0
    if total > 1 and len(items) >= total and not payload.get("all_ok"):
        toast(ui, "这是整库删除，已被拦下。请逐条挑着删，或在页面里照抄「删除全部」确认。", "warn")
        return

    def work() -> None:
        try:
            # 删之前先备份整库：真删错了还能从备份捞回来，不靠运气
            bak = selection_store.backup_db("before-delete")
            n = selection_store.delete_products(items)

            def done() -> None:
                tip = f"已删除 {n} 个商品，30 秒内可以点「撤销」放回来。"
                if n < len(items):
                    tip = ("已删除 %d 个，另有 %d 个在库里没找到（可能在另一台机器删过或重采后换了标识）。"
                           % (n, len(items) - n))
                toast(ui, tip, "ok" if n else "warn")
                if bak:
                    app_log.info("web-lib-delete", "删前备份：%s" % bak)
                # 删库后重建内存商品库并回灌当前静态稿（内部后台取数→主线程灌表）
                try:
                    ui._refresh_products()
                except Exception as e:
                    swallow.note("web_actions:done:137", e)
                _repush_library(ui)
        except Exception as exc:
            app_log.error("web-lib-delete", exc)

            def done() -> None:
                toast(ui, f"删除失败：{exc}", "error")

        _after(ui, 0, done)

    threading.Thread(target=work, daemon=True, name="web-lib-delete").start()


# ------------------------------------------------------------- 行回灌

def _s(v: Any) -> str:
    return "" if v is None else str(v)


def _img_url(raw: Any) -> str:
    """本地落盘图 → 可显示 URL。

    采集把主图存成 D:\\...\\runtime\\selection\\images\\rank001_xxx.jpg，页面在
    xiaoying.web 域名下读不了绝对路径（上一版主图整列空白就是这个原因），
    这里统一转成 xiaoying.img 虚拟域名。
    """
    p = str(raw or "").strip()
    if not p:
        return ""
    if p.lower().startswith(("http://", "https://", "data:")):
        return p
    name = p.replace("\\", "/").rstrip("/").split("/")[-1]
    return ("https://xiaoying.img/" + name) if name else ""


def _trend_points(raw: Any) -> List[List[Any]]:
    """payload 里的 __trend → 前端迷你折线用的点阵（只保留数字对）。"""
    out: List[List[Any]] = []
    if not isinstance(raw, dict):
        return out
    pts = raw.get("sales") or []
    for p in pts if isinstance(pts, (list, tuple)) else []:
        try:
            out.append([str(p[0])[:10], float(p[1])])
        except (TypeError, ValueError, IndexError):
            continue
    return out


_RE_LAUNCH_OK = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _ok_launch(raw: Any) -> str:
    """上架时间只认 YYYY-MM-DD 开头。

    历史那批 FastMoss 行在这一列串过值（"4840"、"1.20万"、"0" 都是别的
    列的数字），宁可空着让页面显示「—」，也不把销量当上架日期展示。
    """
    text = _s(raw).strip()
    return text[:10] if _RE_LAUNCH_OK.match(text) else ""


def _ok_pct(raw: Any) -> str:
    """佣金比例只接受 0~100。串列会冒出 6000.0 这种，超出就留空。"""
    text = _s(raw).strip()
    if text in ("", "0"):
        return text
    try:
        val = float(text)
    except (TypeError, ValueError):
        return text
    return text if 0 < val <= 100 else ""


def _lib_row(r: Dict[str, Any]) -> Dict[str, Any]:
    from . import selection_data
    pkey = str(r.get("_platform_key") or "")
    pname = selection_data.PLATFORMS.get(pkey, {}).get("name", pkey)
    return {
        "site": pname,
        "rank": _s(r.get("排名")),
        "title": _s(r.get("标题")),
        "shop": _s(r.get("店铺")),
        "cat": _s(r.get("类目")),
        "price": _s(r.get("售价下限")),
        "price2": _s(r.get("售价上限")),
        "ship": _s(r.get("运费")),
        "com": _ok_pct(r.get("佣金比例")),
        # 销量口径：郑和给 30 天，FastMoss 只有 7 天。空着不填会整列「—」，
# 所以退回 7 天值，同时在 tag 里写清是哪个口径，不把两个数混成一个。
        "sale": _s(r.get("近30天销量") or r.get("近7天销量")),
        "saleTag": "30天" if _s(r.get("近30天销量")) not in ("", "0") else (
            "7天" if _s(r.get("近7天销量")) not in ("", "0") else ""),
        "gmv30": _s(r.get("近30天销售额") or r.get("近7天销售额")),
        "gmvTag": "30天" if _s(r.get("近30天销售额")) not in ("", "0.0", "0") else (
            "7天" if _s(r.get("近7天销售额")) not in ("", "0.0", "0") else ""),
        "imp": _s(r.get("曝光量")),
        "cvr": _s(r.get("转化率")),
        "sale7": _s(r.get("近7天销量")),
        "s7": _s(r.get("近7天销量")),
        "pop": _s(r.get("人气指标")),
        "daren": _s(r.get("关联达人")),
        "darenNew": _s(r.get("达人新增")),
        "video": _s(r.get("视频数")),
        "videoNew": _s(r.get("视频新增")),
        "live": _s(r.get("直播总数")),
        "liveNew": _s(r.get("直播新增")),
        "total": _s(r.get("总销量")),
        "gmv": _s(r.get("总销售额")),
        "launch": _ok_launch(r.get("上架时间")),
        "mode": _s(r.get("物流类型")),
        "ai": _s(r.get("AI分")),
        "first": _s(r.get("首次采集时间"))[:16],
        "img": _img_url(r.get("主图")),
        "trend": _trend_points(r.get("__trend")),
        "key": _s(r.get("_key")),
        "pid": _s(r.get("商品ID")),
        "platform": pkey,
        # 运营标记 / 分组标签（payload 中文键 + 冗余列英文键兼容读取）
        "fav": bool(r.get("收藏")) or bool(r.get("is_favorite")),
        "pinned": bool(r.get("置顶")) or bool(r.get("is_pinned")),
        "blocked": bool(r.get("黑名单")) or bool(r.get("is_blocked")),
        "tags": r.get("分组标签") or r.get("group_tags") or [],
        "lifecycle": _s(r.get("lifecycle")),
        "risk": _s(r.get("risk_tags")),
        "sentiment": _s(r.get("sentiment")),
        "traffic": _s(r.get("traffic")),
    }


def _pick_row(r: Dict[str, Any]) -> Dict[str, Any]:
    from . import selection_data
    # 平台名 → key：行内「平台」是中文名，反查一次；查不到就退回当前数据源
    pkey = str(r.get("_platform_key") or "")
    if not pkey:
        pname = _s(r.get("平台"))
        for k, meta in selection_data.PLATFORMS.items():
            if meta.get("name") == pname:
                pkey = k
                break
    return {
        "platform": pkey,
        "t": _s(r.get("标题")),
        "r": _s(r.get("排名")),
        "gmv": _s(r.get("总GMV") or r.get("总销售额")),
        "sale": _s(r.get("总销量")),
        "daren": _s(r.get("关联达人")),
        "price": _s(r.get("售价下限")),
        "ship": _s(r.get("运费")),
        "com": _s(r.get("佣金比例")),
        "s7": _s(r.get("近7天销量")),
        "ai": _s(r.get("AI分")),
        "adv": _s(r.get("跟品建议") or r.get("AI等级")),
        "img": _s(r.get("主图")),
    }


def _platform_meta(ui: Any) -> Dict[str, Any]:
    """当前平台的筛选项集合：网页的「数据源」切换后靠它重建榜单/国家/类目。"""
    from . import selection_data, category_tree

    key = str(getattr(ui, "current_platform", "") or "fastmoss")
    meta = selection_data.PLATFORMS.get(key) or selection_data.PLATFORMS["fastmoss"]
    countries = [(c[0] if isinstance(c, (tuple, list)) else str(c)) for c in meta.get("countries") or []]
    return {
        "key": meta.get("key") or key,
        "name": meta.get("name") or key,
        "title": meta.get("title") or "",
        "subtitle": meta.get("subtitle") or "",
        "ranks": list(meta.get("rank_types") or []),
        "periods": list(meta.get("rank_periods") or []),
        "countries": countries,
        "categories": category_tree.level1_with_all(key),
        "category_tree": category_tree.to_frontend(key),
        "shops": list(meta.get("shop_types") or []),
        "has_api": bool(meta.get("has_api")),
    }


def _push_meta(ui: Any) -> None:
    host = _host(ui)
    if host is None:
        return
    try:
        host.js("window.xyPageCall&&window.xyPageCall('__xyMeta',%s)"
                % json.dumps([_platform_meta(ui)], ensure_ascii=False))
    except Exception as exc:
        app_log.error("web-meta", exc)


def _set_platform(ui: Any, key: str) -> bool:
    """切换数据源：优先走原生 _switch_platform（会重置筛选、刷新提示），
    网页模式下原生控件可能已被裁掉，失败就手动落 current_platform 与筛选变量。"""
    from . import selection_data

    key = str(key or "").strip()
    if key not in selection_data.PLATFORMS:
        return False
    if str(getattr(ui, "current_platform", "")) == key:
        return True
    try:
        ui._switch_platform(key)
        return True
    except Exception as exc:
        app_log.warn("web-platform", exc, key)
    meta = selection_data.PLATFORMS[key]
    ui.current_platform = key
    ui.meta = meta
    pairs = (("rank_var", (meta.get("rank_types") or ["销量榜"])[0]),
             ("period_var", (meta.get("rank_periods") or ["日榜"])[0]),
             ("country_var", meta.get("default_country") or (meta.get("countries") or [("", "")])[0][0]),
             ("category_var", meta.get("default_category") or "全部"),
             ("subcategory_var", "全部"), ("subsubcategory_var", "全部"),
             ("shop_type_var", "全部"), ("sub_rank_var", "全部"))
    for attr, val in pairs:
        var = getattr(ui, attr, None)
        try:
            if var is not None:
                var.set(str(val))
        except Exception as e:
            swallow.note("web_actions:_set_platform", e)
    return True


def _load_library(ui: Any) -> Dict[str, Dict[str, Any]]:
    """商品库页的内存缓存。

    原生商品库表已下线后，没人再往 ``_products_rows`` 里填东西，网页商品库
    于是一直是「库里还是空的」——哪怕库里已经有几十条。这里直接从库里读全平台，
    按 product_key 建索引，口径与原生表格一致（主图、AI 分、平台名都取真实字段）。

    读一次实测 50–100ms，而且原生表格重建时会把 ``_products_rows`` 清空，
    来回切页就会反复读库、把切页顶出掉帧。所以另存一份 ``_lib_cache``：
    带时间戳、只在数据真的变了的时候作废（``_drop_lib_cache``）。
    """
    from . import selection_data, selection_store

    cached = getattr(ui, "_lib_cache", None)
    if isinstance(cached, dict) and cached.get("rows") is not None:
        return cached["rows"]

    out: Dict[str, Dict[str, Any]] = {}
    for plat in selection_data.PLATFORMS:
        try:
            items = selection_store.latest_rows(plat, limit=0) or []
        except Exception as exc:
            app_log.warn("web-library", exc, plat)
            continue
        for item in items:
            row = dict(item)
            row["_platform_key"] = plat
            key = str(row.get("_key") or "") or "%s|%s" % (plat, row.get("标题") or "")
            out[key] = row
    try:
        ui._products_rows = out
        ui._lib_cache = {"rows": out, "at": time.time()}
    except (AttributeError, TypeError) as exc:
        swallow.note("web_actions:_load_library", exc)
    return out


def _drop_lib_cache(ui: Any) -> None:
    """库里有增删改之后调用：下次回灌重读一遍，别推旧数据。"""
    try:
        ui._lib_cache = None
        ui._products_rows = {}
    except (AttributeError, TypeError) as exc:
        swallow.note("web_actions:_drop_lib_cache", exc)


def _repush_library(ui: Any) -> None:
    """删/撤销之后，把库里的最新行重新推给网页商品库。

    以前只调 ``_refresh_products()``，那只刷原生表格；网页层是 iframe，
    不重新 hydrate 就会一直停在删除前的那一屏，看着像「撤销没生效」。
    """
    try:
        _drop_lib_cache(ui)          # 删/撤销是真的改了库，缓存必须作废
        _load_library(ui)
        hydrate(ui, "products")
    except Exception as exc:  # noqa: BLE001
        swallow.note("web_actions:repush", exc)


def hydrate(ui: Any, key: str) -> None:
    """导航到三页后，把内存里的真实行 / 主图回灌到对应静态稿。

    三个业务页现在是网页层文档内嵌的 iframe（切页不换文档，才不会黑一下），
    所以注入要落到 iframe 里；``__xyHydrate`` 由网页层提供，页面没加载完会排队。
    拿不到内嵌桥时（老的整文档导航）退回直调顶层 window。
    经 ``js_when_ready`` 排队，等 NavigationCompleted 后再注入，避免打在旧页 /
    空白页被页面初始化覆盖。后端无数据时不回灌，保留页面自带静态示例占位。
    """
    host = _host(ui)
    if host is None:
        return

    def _body(fn: str, payload) -> str:
        data = json.dumps(payload, ensure_ascii=False)
        return ("try{if(window.xyHydrate){window.xyHydrate('%s',%s);}"
                "else if(window.%s){window.%s(%s);}}catch(e){}"
                % (fn, data, fn, fn, data))

    def _slow(page: str, step: str, t0: float) -> None:
        """回灌哪一步慢就报出来：这一步在主线程上，>25ms 就会被用户看到掉帧。"""
        ms = (time.perf_counter() - t0) * 1000
        if ms > 25:
            app_log.info("回灌耗时 %s/%s %.0fms" % (page, step, ms))

    try:
        if key == "products":
            t_lib = time.perf_counter()
            cache = getattr(ui, "_products_rows", None) or {}
            if not cache:
                cache = _load_library(ui)
            _slow(key, "读库", t_lib)
            t_map = time.perf_counter()
            rows = [_lib_row(r) for r in cache.values()]
            _slow(key, "拼行", t_map)
            # 迷你折线：payload 里没存 __trend 的（老数据、只回填过详情的），
            # 从 product_trends 表补一次，别让整列空着。
            # 以前一行开一次连接（N 行 = N 次连接），商品库切页实测 119–419ms，
            # 现在整批一次查完，剩下的只是拼装。
            try:
                from . import selection_store
                want = [(str(r.get("_platform_key") or ""), str(r.get("_key") or ""))
                        for r, out in zip(cache.values(), rows) if not out.get("trend")]
                want = [w for w in want if w[1]]
                if want:
                    bulk = selection_store.load_trends_many(want)
                    for r, out in zip(cache.values(), rows):
                        if out.get("trend"):
                            continue
                        series = bulk.get((str(r.get("_platform_key") or ""),
                                           str(r.get("_key") or ""))) or {}
                        pts = series.get("sales") or []
                        if pts:
                            out["trend"] = [[str(p[0]), p[1]] for p in pts][:30]
            except Exception as e:  # noqa: BLE001
                swallow.note("hydrate:products:trend", e)
            if not rows:
                return
            t_push = time.perf_counter()
            host.js_when_ready(_body("__hydrateLib", rows))
            _slow(key, "注入", t_push)
        elif key == "selection":
            # 进页先给一次平台元信息：数据源选择框的榜单/国家/类目要靠它建
            _push_meta(ui)
            rows = [_pick_row(r) for r in (getattr(ui, "rows", None) or [])]
            meta = getattr(ui, "run_meta", None) or {}
            status = {
                "stopped": bool(getattr(ui, "stop_event", None) and ui.stop_event.is_set()),
                "failed": bool(getattr(ui, "_run_error", False)),
                "done": int(getattr(ui, "_run_done", 0) or 0),
                "total": int(getattr(ui, "_run_total", 0) or 0),
                "new": int(getattr(ui, "last_new", 0) or 0),
                "updated": int(getattr(ui, "last_updated", 0) or 0),
                "dry_run": bool(meta.get("dry_run", False)),
                "resume": bool(getattr(ui, "_resume_cfg", None) or meta.get("resume", False)),
            }
            if rows:
                host.js_when_ready(_body("__hydratePick", rows))
            host.js_when_ready(_body("__hydratePickStatus", status))
        elif key == "festival":
            from . import festival
            rows = festival.list_upcoming()
            host.js_when_ready(_body("__hydrateFestival", rows))
        elif key == "policy":
            from . import policy_watch
            payload = {"rows": policy_watch.list_policies(), "stats": policy_watch.stats()}
            host.js_when_ready(_body("__hydratePolicy", payload))
        elif key == "settings":
            host.js_when_ready(_body("__hydrateSettings", _settings_payload()))
    except Exception as exc:
        app_log.error("web-hydrate", exc, key)


# ------------------------------------------------------------- 后台引擎 + 事件回灌

def _ensure_engine(ui: Any, kind: str, then: Optional[str] = None,
                   then_arg: Any = None, delay: int = 380) -> None:
    """在后台搭好原生控件当"引擎"，网页保持可见，不再把旧深蓝页翻上来。

    原生控件只提供流水线所需的状态：事件队列、暂停/停止开关、结果表、日志缓冲。
    网页层不隐藏，所以用户看到的始终是新页面。
    """
    def go_engine() -> None:
        try:
            ui._open_workbench(kind, show=False)
        except Exception as exc:
            app_log.error("web-engine", exc, kind)
            toast(ui, f"后台引擎启动失败：{exc}", "error")
            # 网页层是唯一界面：失败必须写到页面的日志面板，否则用户只看到「没动静」。
            try:
                _forward(ui, {"type": "log", "level": "warn",
                              "text": f"启动失败：{exc}"})
            except Exception as exc2:
                app_log.error("web-engine-echo", exc2)
            return
        _attach_bridge(ui)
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
                    app_log.warn("web-engine-then", None, f"缺少原生方法 {then}")
            except Exception as exc:
                app_log.error("web-engine-then", exc, then)

        _after(ui, delay, later)

    _after(ui, 0, go_engine)


def _attach_bridge(ui: Any) -> None:
    """把原生事件处理包一层：原生照常更新控件，同时把进度/日志/行推给网页。"""
    if getattr(ui, "_web_bridge_on", False):
        return
    orig = getattr(ui, "_handle", None)
    if not callable(orig):
        return

    def wrapped(ev: Dict[str, Any]) -> None:
        try:
            orig(ev)
        finally:
            try:
                _forward(ui, ev)
            except Exception as exc:
                app_log.error("web-forward", exc)

    try:
        ui._handle = wrapped
        ui._web_bridge_on = True
    except Exception as exc:
        app_log.error("web-bridge", exc)


def _forward(ui: Any, ev: Dict[str, Any]) -> None:
    host = _host(ui)
    if host is None:
        return
    kind = ev.get("type")
    # 业务页在 shell 的 iframe 里，顶层文档收不到这些函数：
    # 统一经 shell 的 xyPageCall 转一层，转到当前显示的那一页。
    if kind == "log":
        args = [str(ev.get("text") or ""), str(ev.get("level") or "info")]
        body = ("window.xyPageCall&&window.xyPageCall('__xyLog',%s)"
                % json.dumps(args, ensure_ascii=False))
    elif kind == "progress":
        args = [int(ev.get("done") or 0), int(ev.get("total") or 0),
                str(ev.get("text") or ""), int(ev.get("dup") or 0)]
        body = ("window.xyPageCall&&window.xyPageCall('__xyProgress',%s)"
                % json.dumps(args, ensure_ascii=False))
    elif kind == "row":
        args = [_pick_row(ev.get("row") or {})]
        body = ("window.xyPageCall&&window.xyPageCall('__xyRow',%s)"
                % json.dumps(args, ensure_ascii=False))
    elif kind == "pause":
        args = [str(ev.get("text") or "暂停")]
        body = ("window.xyPageCall&&window.xyPageCall('__xyPause',%s)"
                % json.dumps(args, ensure_ascii=False))
    elif kind in ("done", "error", "quota_fallback"):
        args = [kind, str(ev.get("text") or "")]
        body = ("window.xyPageCall&&window.xyPageCall('__xyState',%s)"
                % json.dumps(args, ensure_ascii=False))
    else:
        return
    host.js(body)


def _apply_filters(ui: Any, payload: Dict[str, Any]) -> None:
    """把网页上选中的榜单/站点/类目/店铺类型写进原生变量，参数口径与老页一致。"""
    # 先切数据源：切完原生会把榜单/国家/类目重置成该平台的默认值，
    # 所以平台的切换必须排在下面赋值之前，否则会被旧平台的选项覆盖。
    plat = str(payload.get("platform") or "").strip()
    if plat and _set_platform(ui, plat):
        _push_meta(ui)
    # 主键：子类目没随提交带上来时按「全部」清空，避免跨平台残留旧子类目。
    pairs = (("rank", "rank_var"), ("country", "country_var"),
             ("cat", "category_var"), ("shop", "shop_type_var"),
             ("cat2", "subcategory_var"), ("cat3", "subsubcategory_var"))
    for key, attr in pairs:
        var = getattr(ui, attr, None)
        if var is None:
            continue
        val = str(payload.get(key) or "").strip()
        if not val and attr in ("subcategory_var", "subsubcategory_var"):
            val = "全部"
        if not val:
            continue
        try:
            var.set(val)
        except Exception as e:
            swallow.note("web_actions:_apply_filters:324", e)
    # 兼容旧参数名：仅在有值时覆盖，空值不动主键刚设好的结果。
    legacy = (("category2", "subcategory_var"), ("category3", "subsubcategory_var"))
    for key, attr in legacy:
        val = str(payload.get(key) or "").strip()
        var = getattr(ui, attr, None)
        if not val or var is None:
            continue
        try:
            var.set(val)
        except Exception as e:
            swallow.note("web_actions:_apply_filters:324", e)
    # 榜单周期（郑和/飞瓜有日/周/月榜，FastMoss 没有这一层）
    period = str(payload.get("period") or "").strip()
    pvar = getattr(ui, "period_var", None)
    if period and pvar is not None:
        try:
            pvar.set(period)
        except Exception as e:
            swallow.note("web_actions:_apply_filters:period", e)
    # 名次区间 / 按页跑：网页填的数以前没人读，改了等于没改，这里补上口径。
    nums = (("start_rank", "start_var", 1, 500), ("end_rank", "end_var", 1, 500),
            ("start_page", "page_start_var", 1, 50), ("end_page", "page_end_var", 1, 50))
    for key, attr, low, high in nums:
        raw = str(payload.get(key) or "").strip()
        var = getattr(ui, attr, None)
        if not raw or var is None:
            continue
        try:
            num = max(low, min(high, int(float(raw))))
        except (TypeError, ValueError):
            # 网页填了非数字：当作没填，继续用原生原值，不算故障
            num = None
        except Exception as e:
            swallow.note("web_actions:_apply_filters:num", e)
            num = None
        if num is not None:
            var.set(str(num))
    flag = str(payload.get("page_mode") or "").strip().lower()
    pv = getattr(ui, "page_mode_var", None)
    if flag and pv is not None:
        want = flag in ("1", "true", "on", "yes")
        try:
            if bool(pv.get()) != want:
                pv.set(want)
        except Exception as e:
            swallow.note("web_actions:_apply_filters:page_mode", e)


def _pick_platform(ui: Any, payload: Dict[str, Any]) -> None:
    """切换数据源（FastMoss / 郑和 / 飞瓜）：只切筛选体系，不启动采集。"""
    key = str(payload.get("platform") or payload.get("key") or "").strip()
    if not key:
        return
    if not _set_platform(ui, key):
        toast(ui, f"没有这个数据源：{key}", "warn")
        return
    _push_meta(ui)


def _sync_categories(ui: Any, payload: Dict[str, Any]) -> None:
    """刷新平台类目树：FastMoss 走接口写缓存；郑和/飞瓜返回待采集状态。"""
    from . import category_tree

    plat = str(payload.get("platform")
               or getattr(ui, "current_platform", "fastmoss") or "fastmoss")
    res = category_tree.sync_fastmoss() if plat == "fastmoss" else category_tree.sync_web(plat)
    if res.get("ok"):
        toast(ui, f"类目已更新：{res.get('platform')} 共 {res.get('count')} 个一级类目", "info")
        _push_meta(ui)
    elif res.get("pending"):
        toast(ui, str(res.get("reason") or "该平台类目需登录后采集"), "warn")
    else:
        toast(ui, f"类目拉取失败：{res.get('error') or '未知原因'}", "warn")


def _want_platforms(payload: Dict[str, Any]) -> List[str]:
    """取出前端勾选的平台顺序（第一个是主平台）。只有一个时返回空表，走老逻辑。"""
    raw = payload.get("platforms")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = [raw]
    if not isinstance(raw, list):
        return []
    out: List[str] = []
    for k in raw:
        k = str(k or "").strip()
        if k and k not in out:
            out.append(k)
    return out


def _watch_platform_queue(ui: Any, plats: List[str]) -> None:
    """多平台连跑：把「后面还要跑哪几个」挂到窗口上，由流水线收尾时自己接下一个。

    不在这里轮询 worker：引擎的线程在跑完一轮后仍然活着，轮询会永远等下去
    （实测：郑和跑完 20 条后状态停在「本轮完成」，飞瓜一直没开始）。
    串行而不是并行，是因为三个平台共用同一个内置浏览器，并行会互相抢页面。
    """
    rest = list(plats[1:])
    try:
        ui._xy_plat_rest = rest
    except Exception as exc:
        app_log.error("web-platq-set", exc)
        return
    _forward(ui, {"type": "log", "level": "info",
                  "text": "已排队：%s，跑完一个自动接下一个。" % " → ".join(plats)})


def _pick_start(ui: Any, payload: Dict[str, Any]) -> None:
    """开始选品：后台引擎 + 网页就地跑，不再跳旧工作台。

    勾了多个平台时，跑完一个自动切下一个，串行复用同一个浏览器。
    """
    plats = _want_platforms(payload)
    payload = dict(payload)
    payload.pop("platforms", None)
    _apply_filters(ui, payload)

    def go() -> None:
        if len(plats) > 1:
            toast(ui, "连跑 %d 个平台：%s，跑完一个自动接下一个。"
                  % (len(plats), " → ".join(plats)), "info")
            _watch_platform_queue(ui, plats)
        else:
            toast(ui, "开始选品：网页模式下采集，进度与结果会实时回填到本页。", "info")
        _ensure_engine(ui, "selection", then="_start_pipeline")

    _after(ui, 0, go)


def _pick_resume(ui: Any) -> None:
    """继续上次任务：读最近一次运行参数，后台跑，网页留在原处。"""
    from . import selection_store

    last = selection_store.latest_run()
    params = dict((last or {}).get("params") or {})
    if not params:
        toast(ui, "没有可续跑的历史任务，先开始一轮选品。", "warn")
        return

    def go() -> None:
        toast(ui, "继续上次任务：参数取自最近一次运行。", "info")
        _ensure_engine(ui, "selection", then="_begin_run", then_arg=params)

    _after(ui, 0, go)


def _pick_history(ui: Any) -> None:
    """运行历史：读库把最近几轮推到网页抽屉里，不弹原生窗口。"""
    from . import selection_store

    try:
        rows = selection_store.list_runs(limit=12) if hasattr(selection_store, "list_runs") else []
    except Exception:
        rows = []
    host = _host(ui)
    brief = [{"started_at": str(r.get("started_at") or ""),
              "done": int(r.get("done") or 0),
              "total": int(r.get("total") or 0),
              "status": str(r.get("status") or "")} for r in rows[:12]]
    if host is not None:
        try:
            host.js("window.xyPageCall&&window.xyPageCall('__xyRuns',%s)"
                    % json.dumps([brief], ensure_ascii=False))
            return
        except Exception as exc:
            app_log.error("web-runs", exc)
    if not brief:
        toast(ui, "还没有运行历史，先跑一轮选品。", "info")


def _pick_pause(ui: Any) -> None:
    """暂停/继续。网页是唯一界面：状态必须回到按钮和日志面板上，
    否则用户点完只看到"什么都没发生"（原生按钮文案早就看不见了）。"""
    if not _worker_alive(ui):
        toast(ui, "当前没有在跑的任务。", "warn")
        return

    def go() -> None:
        ui._toggle_pause()
        paused = False
        try:
            paused = bool(getattr(ui, "pause_event", None) and ui.pause_event.is_set())
        except Exception as exc:
            app_log.error("web-pause", exc)
        _forward(ui, {"type": "pause", "text": "继续" if paused else "暂停"})
        _forward(ui, {"type": "log", "level": "warn" if paused else "info",
                      "text": ("已暂停：当前这条跑完后停，不会跳条。" if paused
                               else "继续流水线。")})

    _after(ui, 0, go)


def _pick_stop(ui: Any) -> None:
    if not _worker_alive(ui):
        toast(ui, "当前没有在跑的任务。", "warn")
        return

    def go() -> None:
        _forward(ui, {"type": "log", "level": "warn",
                      "text": "正在停止：当前这条收尾后结束，浏览器标签一起关。"})
        _forward(ui, {"type": "pause", "text": "暂停"})
        ui._stop_pipeline()

    _after(ui, 0, go)


def _open_login(ui: Any) -> None:
    """登录：后台引擎拉起平台登录面板（扫码 / 验证码），不需要打开旧工作台页。"""
    toast(ui, "打开登录面板：扫码或输手机号验证码，登录后会自动继续。", "info")
    _ensure_engine(ui, "selection", then="_open_login_page")


# ------------------------------------------------------------- 1688 以图搜款

def _image_at(rows: list, idx: Any) -> str:
    """按回灌顺序取第 idx 行的主图；越界 / 无主图返回空串。"""
    try:
        i = int(idx)
        row = rows[i]
    except Exception as e:
        swallow.note("web_actions:_image_at:401", e)
        return ""
    return str((row or {}).get("主图") or "").strip()


IMAGE_SEARCH_IS_LAST_STEP = True  # 1688 以图搜款是链条终点，之后一律人工


def after_image_search_needs_human() -> bool:
    """链条是否在"以图搜款"处交回人工。True 表示后面不再让 AI 自己挑款。"""
    return IMAGE_SEARCH_IS_LAST_STEP


def _handoff_1688(ui: Any, where: str) -> None:
    """到站提示：把"AI 到此为止"这件事说清楚，避免又出现"指甲刀换成饼干"。"""
    try:
        app_log.info("handoff", "到 1688 以图搜款（%s），后续人工挑款" % where)
    except Exception as e:
        swallow.note("web_actions:_handoff_1688", e)
    toast(ui, "已经到 1688 以图搜款这一步，后面的挑款由你手动点（AI 不再替你选）。", "info")


def _start_img_search(ui: Any, img: str, where: str) -> None:
    def go() -> None:
        try:
            ui._open_1688_by_image(img)
            _handoff_1688(ui, where)
        except Exception as exc:
            app_log.error("web-img-search", exc, where)
            toast(ui, "打开 1688 图搜失败。", "error")

    _after(ui, 0, go)


def _pick_img_search(ui: Any, payload: Dict[str, Any]) -> None:
    """选品结果表「搜同款」：按行索引取本次结果主图去 1688 图搜。"""
    rows = list(getattr(ui, "rows", None) or [])
    img = _image_at(rows, payload.get("idx"))
    if not img:
        toast(ui, "这条商品没有可上传的主图；登录后重跑可补全。", "warn")
        return
    _start_img_search(ui, img, "pick")


def _lib_img_search(ui: Any, payload: Dict[str, Any]) -> None:
    """商品库「搜同款」：按回灌顺序取该行主图去 1688 图搜。"""
    rows = list(getattr(ui, "_products_rows", {}).values())
    img = _image_at(rows, payload.get("idx"))
    if not img:
        toast(ui, "这条商品没有可上传的主图；登录后重跑可补全。", "warn")
        return
    _start_img_search(ui, img, "lib")


def _lib_issues(ui: Any, payload: Dict[str, Any]) -> None:
    """采集体检：把残缺/对不上的商品列成一张清单，并落一份 CSV 给用户看。"""
    from . import selection_store

    rows = []
    for plat in ("zhenghe", "fastmoss"):
        try:
            rows += selection_store.latest_rows(plat, 0) or []
        except Exception as e:  # noqa: BLE001
            swallow.note("web_actions:issues_rows", e)
    bad = []
    for r in rows or []:
        try:
            payload_d = json.loads(r.get("payload_json") or "{}")
        except ValueError:
            payload_d = {}
        miss = [k for k in ("标题", "店铺", "类目", "佣金比例", "上架时间")
                if not str(r.get(k) or "").strip()]
        lack = payload_d.get("缺块") or []
        check = payload_d.get("投流核对") or {}
        if miss or lack or check.get("ok") is False:
            bad.append({
                "来源": r.get("platform"), "标题": r.get("title") or "",
                "缺字段": "、".join(miss), "没读到": "、".join(lack),
                "投流核对": "对不上" if check.get("ok") is False else "",
            })
    if not bad:
        toast(ui, "体检通过：没有残缺商品。", "ok")
        return
    path = ""
    try:
        import csv as _csv
        d = Path(__file__).resolve().parent.parent / "runtime" / "reports"
        d.mkdir(parents=True, exist_ok=True)
        path = str(d / ("数据体检_%s.csv" % time.strftime("%Y%m%d_%H%M%S")))
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = _csv.DictWriter(f, fieldnames=["来源", "标题", "缺字段", "没读到", "投流核对"])
            w.writeheader()
            w.writerows(bad)
    except OSError as e:
        swallow.note("web_actions:issues_csv", e)
        path = ""
    toast(ui, "发现 %d 条数据不全%s" % (len(bad), ("，清单：" + path) if path else ""), "warn")


def _lib_undo(ui: Any, payload: Dict[str, Any]) -> None:
    """撤销这一批删除：只放回最近 30 秒删掉的，超过就不动（防误点放大）。"""
    from . import selection_store

    secs = int(payload.get("seconds") or 30)

    def work() -> None:
        try:
            n = selection_store.restore_recent(secs)

            def done() -> None:
                if n:
                    toast(ui, f"已把 {n} 个商品放回来。", "ok")
                else:
                    toast(ui, "30 秒内没有可撤销的删除。", "warn")
                try:
                    ui._refresh_products()
                except Exception as e:  # noqa: BLE001
                    swallow.note("web_actions:undo:refresh", e)
                _repush_library(ui)

            _after(ui, 0, done)
        except Exception as exc:  # noqa: BLE001
            app_log.error("web-lib-undo", exc)
            _after(ui, 0, lambda: toast(ui, f"撤销失败：{exc}", "error"))

    threading.Thread(target=work, daemon=True, name="web-lib-undo").start()


def _lib_alerts(ui: Any, payload: Dict[str, Any]) -> None:
    """页面改版告警：读指纹变更历史，给界面一条能看见的提示。"""
    from . import zh_dom

    src = str(payload.get("source") or "zhenghe")
    rows = zh_dom.fp_history(src, limit=5)
    last = rows[-1] if rows else {}
    alert = ""
    if last.get("diff"):
        esc = zh_dom.escalate_shift(last["diff"], src)
        if esc.get("level") == "alert":
            alert = "连续 %d 条都读到同一处变化：%s" % (esc.get("hit", 0), esc.get("detail", ""))
        elif esc.get("level") == "watch":
            alert = "发现变化（第 %d 条）：%s" % (esc.get("hit", 0), esc.get("detail", ""))
    host = _host(ui)
    if host is None:
        return
    # 以前写的是 ui.eval(...)，Workbench 上根本没有 eval 方法（日志里连报 9 次
    # AttributeError），所以改版告警从来没显示过。改走网页层的 xyPageCall。
    payload_js = json.dumps({
        "at": last.get("t"), "diff": last.get("diff") or [], "text": alert,
        "history": len(rows),
    }, ensure_ascii=False)
    try:
        host.js("window.xyPageCall&&window.xyPageCall('__xyAlert',[%s])" % payload_js)
    except Exception as exc:  # noqa: BLE001
        swallow.note("web_actions:lib_alerts:js", exc)


def _lib_health(ui: Any, payload: Dict[str, Any]) -> None:
    """一键体检：只修可逆、无害、不改功能的项；商品数据与配置一律不动。"""
    from . import health_check

    def work() -> None:
        try:
            res = health_check.run(auto_fix=True)
        except Exception as exc:  # noqa: BLE001
            app_log.error("web-lib-health", exc)

            def bad() -> None:
                toast(ui, "体检没跑起来：%s" % exc, "error")

            _after(ui, 0, bad)
            return

        def done() -> None:
            toast(ui, health_check.brief(res), "ok" if res.get("ok") else "warn")
            app_log.info("web-lib-health", res.get("summary", ""))

        _after(ui, 0, done)

    threading.Thread(target=work, daemon=True, name="web-lib-health").start()


def _lib_restore(ui: Any, payload: Dict[str, Any]) -> None:
    """把上次删掉的商品放回商品库（删除时已归档整行，这里重放回去）。"""
    from . import selection_store

    def work() -> None:
        try:
            n = selection_store.restore_deleted(limit=int(payload.get("limit") or 0))
        except Exception as exc:  # noqa: BLE001
            app_log.error("web-lib-restore", exc)

            def bad() -> None:
                toast(ui, f"恢复失败：{exc}", "error")
            _after(ui, 0, bad)
            return

        def done() -> None:
            toast(ui, (f"已恢复 {n} 个商品。" if n else "回收站里没有可恢复的商品。"),
                  "ok" if n else "warn")
            if n:
                try:
                    ui._refresh_products()
                except Exception as e:  # noqa: BLE001
                    swallow.note("web_actions:lib_restore", e)

        _after(ui, 0, done)

    threading.Thread(target=work, daemon=True, name="web-lib-restore").start()


def _lib_flag(ui: Any, payload: Dict[str, Any]) -> None:
    """收藏 / 置顶 / 黑名单切换。flag: favorite | pinned | blocked。"""
    from . import selection_store
    platform = str(payload.get("platform") or "")
    key = str(payload.get("key") or "")
    flag = str(payload.get("flag") or "")
    on = bool(payload.get("on"))
    if not platform or not key or flag not in ("favorite", "pinned", "blocked"):
        toast(ui, "标记参数不全。", "warn")
        return

    def work() -> None:
        try:
            selection_store.set_flag(platform, key, flag, on)
            _after(ui, 0, lambda: _repush_library(ui))
        except Exception as exc:
            app_log.error("web-lib-flag", exc)
            _after(ui, 0, lambda: toast(ui, f"标记失败：{exc}", "error"))

    threading.Thread(target=work, daemon=True, name="web-lib-flag").start()


def _lib_tag(ui: Any, payload: Dict[str, Any]) -> None:
    """覆盖分组标签：tags 为字符串列表。"""
    from . import selection_store
    platform = str(payload.get("platform") or "")
    key = str(payload.get("key") or "")
    tags = [str(t).strip() for t in (payload.get("tags") or []) if str(t).strip()]
    if not platform or not key:
        toast(ui, "缺少商品标识。", "warn")
        return

    def work() -> None:
        try:
            selection_store.set_group_tags(platform, key, tags)
            _after(ui, 0, lambda: _repush_library(ui))
        except Exception as exc:
            app_log.error("web-lib-tag", exc)
            _after(ui, 0, lambda: toast(ui, f"标签保存失败：{exc}", "error"))

    threading.Thread(target=work, daemon=True, name="web-lib-tag").start()


def _lib_archive(ui: Any, payload: Dict[str, Any]) -> None:
    """批量下载选中商品主图 / 详情图到本机归档目录。"""
    from . import picture_archive
    raw = payload.get("items") or []
    rows = list(getattr(ui, "_products_rows", {}).values())
    picked = []
    for i in raw:
        p, k = str(i.get("platform") or ""), str(i.get("key") or "")
        match = next((r for r in rows if str(r.get("_platform_key") or "") == p
                      and str(r.get("_key") or "") == k), None)
        if match:
            picked.append(match)
    if not picked:
        toast(ui, "还没有勾选要归档图片的商品。", "warn")
        return

    def work() -> None:
        try:
            res = picture_archive.archive(picked)

            def done() -> None:
                if res.get("saved"):
                    toast(ui, f"已归档 {res['saved']} 张主图：{res['dir']}", "ok")
                else:
                    toast(ui, "图片没下载成功（可能缺主图或网络受限）。", "warn")
            _after(ui, 0, done)
        except Exception as exc:
            app_log.error("web-lib-archive", exc)
            _after(ui, 0, lambda: toast(ui, f"归档失败：{exc}", "error"))

    threading.Thread(target=work, daemon=True, name="web-lib-archive").start()


def _lib_dupes(ui: Any, payload: Dict[str, Any]) -> None:
    """扫描库内重复 / 相似款，把分组报告回灌页面。"""
    from . import duplicate
    rows = list(getattr(ui, "_products_rows", {}).values())
    groups = duplicate.find_groups(rows)
    host = _host(ui)
    if host is not None:
        try:
            host.js("window.xyPageCall&&window.xyPageCall('__xyDupes',%s)"
                    % json.dumps(groups, ensure_ascii=False))
        except Exception as exc:
            swallow.note("web-actions:lib-dupes", exc)
    if not groups:
        toast(ui, "没有发现重复 / 相似款。", "ok")


def _lib_merge(ui: Any, payload: Dict[str, Any]) -> None:
    """合并重复款：keep 保留，drop 归档删除，观测历史挂到 keep。"""
    from . import selection_store
    platform = str(payload.get("platform") or "")
    keep = str(payload.get("keep") or "")
    drop = str(payload.get("drop") or "")
    if not platform or not keep or not drop:
        toast(ui, "合并参数不全。", "warn")
        return

    def work() -> None:
        try:
            res = selection_store.merge_duplicate(platform, keep, drop)

            def done() -> None:
                if res.get("ok"):
                    toast(ui, "已合并重复款。", "ok")
                    _repush_library(ui)
                else:
                    toast(ui, res.get("reason") or "合并失败。", "warn")
            _after(ui, 0, done)
        except Exception as exc:
            app_log.error("web-lib-merge", exc)
            _after(ui, 0, lambda: toast(ui, f"合并失败：{exc}", "error"))

    threading.Thread(target=work, daemon=True, name="web-lib-merge").start()


def _img_search_latest(ui: Any, payload: Dict[str, Any]) -> None:
    """顶部「以图搜款」：取商品库最近一张有主图的商品去 1688 图搜。"""
    def go() -> None:
        try:
            ui._image_search_latest()
        except Exception as exc:
            app_log.error("web-img-search", exc, "latest")
            toast(ui, "打开 1688 图搜失败。", "error")

    _after(ui, 0, go)


# ------------------------------------------------------------- 节日日历 / 平台政策

def _push_festival(ui: Any) -> None:
    from . import festival
    rows = festival.list_upcoming()
    host = _host(ui)
    if host is not None:
        try:
            host.js("window.xyPageCall&&window.xyPageCall('__hydrateFestival',%s)"
                    % json.dumps(rows, ensure_ascii=False))
        except Exception as exc:
            swallow.note("web-actions:push-festival", exc)


def _festival_refresh(ui: Any, payload: Dict[str, Any]) -> None:
    """补节日基线并回灌。内置基线为主，联网补充失败不影响基线展示。"""
    def work() -> None:
        try:
            from . import festival
            festival.seed_baseline()
            _after(ui, 0, lambda: _push_festival(ui))
        except Exception as exc:
            app_log.error("web-festival", exc)
            _after(ui, 0, lambda: toast(ui, f"日历刷新失败：{exc}", "error"))

    threading.Thread(target=work, daemon=True, name="web-festival").start()


def _push_policy(ui: Any) -> None:
    from . import policy_watch
    payload = {"rows": policy_watch.list_policies(), "stats": policy_watch.stats()}
    host = _host(ui)
    if host is not None:
        try:
            host.js("window.xyPageCall&&window.xyPageCall('__hydratePolicy',%s)"
                    % json.dumps(payload, ensure_ascii=False))
        except Exception as exc:
            swallow.note("web-actions:push-policy", exc)


def _policy_refresh(ui: Any, payload: Dict[str, Any]) -> None:
    """立即检索各平台规则中心；联网慢，放后台线程，完成后回灌并提示新增数。"""
    toast(ui, "正在检索各平台规则中心，约 20–40 秒。", "info")

    def work() -> None:
        try:
            from . import policy_watch
            res = policy_watch.run_daily()
            added = int(res.get("added") or 0)
            failed = int(res.get("failed") or 0)

            def done() -> None:
                _push_policy(ui)
                if added:
                    toast(ui, f"检索完成：新增 {added} 条政策。", "ok")
                elif failed:
                    toast(ui, "部分平台规则中心未取到（可能需登录或被限流），已保留已有记录。", "warn")
                else:
                    toast(ui, "检索完成：暂无新政策。", "info")

            _after(ui, 0, done)
        except Exception as exc:
            app_log.error("web-policy", exc)
            _after(ui, 0, lambda: toast(ui, f"政策检索失败：{exc}", "error"))

    threading.Thread(target=work, daemon=True, name="web-policy-refresh").start()


def _policy_read(ui: Any, payload: Dict[str, Any]) -> None:
    from . import policy_watch
    pid = int(payload.get("id") or 0)
    if pid:
        policy_watch.mark_read(pid)
    _after(ui, 0, lambda: _push_policy(ui))


# ------------------------------------------------------------- 商品详情

def _item_bundle(platform: str, key: str) -> Dict[str, Any]:
    """详情页要的一整包：商品全字段 + 趋势序列 + 评论归类。"""
    from . import selection_pipeline, selection_store

    row = selection_store.get_product(platform, key)
    if not row:
        return {"ok": False, "why": "库里没有这个商品（可能已被删除）"}
    # 详情和列表用同一套口径守卫：串过列的佣金/上架时间一律不往外发
    row = dict(row)
    row["佣金比例"] = _ok_pct(row.get("佣金比例"))
    row["上架时间"] = _ok_launch(row.get("上架时间"))
    trends = selection_store.load_trends(platform, key)
    reviews = selection_store.load_reviews(platform, key, limit=500)
    summary = selection_pipeline.classify_reviews(reviews) if reviews else {}
    # 采集档案：这条数据是哪次采的、花了多久、缺哪块 —— 详情页直接显示，不用翻日志
    # 注意 get_product() 返回的就是 payload 本身（不是行，不带 payload_json 字段），
    # 以前这里再 json.loads(row["payload_json"]) 会永远拿到空字典，采集档案整块不显示。
    payload = dict(row)
    read = payload.get("读取标记") or {}
    gather = {
        "采集时间": str(payload.get("采集时间") or payload.get("最近采集时间") or ""),
        "采集次数": int(payload.get("采集次数") or 0),
        "表数": read.get("表数"),
        "投流条数": len(payload.get("投流明细") or []),
        "评论实得": payload.get("评论实得"),
        "缺块": payload.get("缺块") or [],
        "采集耗时": payload.get("采集耗时") or {},
        "结构变更": payload.get("结构变更") or [],
        "结构告警": payload.get("结构告警") or {},
    }
    # 数据不全：关键字段成片缺失就直说，别让「—」冒充「真的是 0」
    need = ("标题", "店铺", "类目", "佣金比例", "上架时间")
    miss = [k for k in need if not str(row.get(k) or "").strip()]
    gather["数据不全"] = bool(miss)
    gather["缺字段"] = miss
    return {
        "ok": True,
        "platform": platform,
        "key": key,
        "item": row,
        "trends": trends,
        "reviews": reviews[:60],
        "review_summary": summary,
        "has_trend": bool(trends),
        "img": _img_url(row.get("主图")),
        "gather": gather,
    }


def _item_detail(ui: Any, payload: Dict[str, Any]) -> None:
    """双击行/打开详情：只读本机库，不联网，几十毫秒。"""
    platform = str(payload.get("platform") or "zhenghe")
    key = str(payload.get("key") or "")
    data = _item_bundle(platform, key)
    host = _host(ui)
    if host is None:
        toast(ui, "详情页只在网页界面可用。", "warn")
        return
    try:
        host.js("window.xyPageCall&&window.xyPageCall('__xyItem',%s)"
                % json.dumps([data], ensure_ascii=False))
    except Exception as exc:
        app_log.error("web-item-detail", exc)


def _item_fetch(ui: Any, payload: Dict[str, Any]) -> None:
    """按需去郑和抓这一条商品的详情（曝光/转化/投流/趋势都在这页）。"""
    from . import selection_pipeline, selection_store

    platform = str(payload.get("platform") or "zhenghe")
    key = str(payload.get("key") or "")
    pid = str(payload.get("pid") or "")
    title = str(payload.get("title") or "")
    if not key:
        toast(ui, "缺少商品标识，无法抓取。", "warn")
        return
    if platform != "zhenghe":
        toast(ui, "按需抓详情目前只接了郑和，%s 的详情页还是老数据。" % platform, "warn")
        return
    if _worker_alive(ui):
        toast(ui, "正在跑采集，先等这一轮结束再抓详情。", "warn")
        return
    toast(ui, "开始抓详情，约 8–15 秒。", "info")

    def work() -> None:
        res: Dict[str, Any] = {}
        try:
            res = selection_pipeline.fetch_zhenghe_detail(pid, title)
            if res.get("ok"):
                fields = {k: v for k, v in (res.get("row") or {}).items()
                          if not str(k).startswith("__")}
                fields.update(res.get("extra") or {})
                # 被一致性校验判死的字段要清掉旧值，否则界面一直显示上一次的错数
                trust = res.get("row") or {}
                dead = [k for k in ("曝光量", "转化率", "总销量", "佣金比例", "上架时间")
                        if k not in trust]
                if dead:
                    fields["__清除"] = dead
                selection_store.merge_payload(platform, key, fields)
                if res.get("trend"):
                    selection_store.save_trends(platform, key, res["trend"])
                # 郑和详情页自带评论（含它自己标的好评/差评），顺手入库，
                # 省得为了几条评论再开一次 TikTok 商城。
                rows = res.get("reviews") or []
                if rows:
                    clean = []
                    for r in rows:
                        clean.append({
                            "review_id": str(r.get("review_id") or ""),
                            "rating": r.get("star"),
                            "body": r.get("body") or "",
                            "created_at": r.get("created_at") or "",
                            "sentiment": r.get("sentiment") or "mid",
                        })
                    selection_store.save_reviews(platform, key, clean)
        except Exception as exc:  # noqa: BLE001
            app_log.error("web-item-fetch", exc)
            res = {"ok": False, "why": "%s: %s" % (type(exc).__name__, exc)}

        def done() -> None:
            data = _item_bundle(platform, key)
            data["fetch_ok"] = bool(res.get("ok"))
            data["fetch_why"] = str(res.get("why") or "")
            data["fetch_note"] = str(res.get("extra_note") or "")
            data["review_got"] = len(res.get("reviews") or [])
            host = _host(ui)
            if host is not None:
                try:
                    host.js("window.xyPageCall&&window.xyPageCall('__xyItem',%s)"
                            % json.dumps([data], ensure_ascii=False))
                except Exception as exc:  # noqa: BLE001
                    app_log.error("web-item-fetch:push", exc)
            if res.get("ok"):
                toast(ui, "详情已更新。", "ok")
            else:
                toast(ui, res.get("why") or "详情没抓到。", "error")

        _after(ui, 0, done)

    threading.Thread(target=work, daemon=True, name="web-item-fetch").start()


def _item_reviews(ui: Any, payload: Dict[str, Any]) -> None:
    """抓 TikTok 商城评论并归类好评/差评。抓不到就把原因说清楚。"""
    from . import selection_pipeline, selection_store

    platform = str(payload.get("platform") or "zhenghe")
    key = str(payload.get("key") or "")
    pid = str(payload.get("pid") or "")
    if not key or not pid:
        toast(ui, "缺少商品ID，拿不到 TikTok 商品页。", "warn")
        return
    if _worker_alive(ui):
        toast(ui, "正在跑采集，先等这一轮结束再抓评论。", "warn")
        return
    toast(ui, "正在打开 TikTok 商城抓评论，约 20–40 秒。", "info")

    def work() -> None:
        res: Dict[str, Any] = {}
        try:
            res = selection_pipeline.fetch_tiktok_reviews(pid)
            rows = res.get("rows") or []
            if rows:
                clean = []
                for r in rows:
                    rate = r.get("rating")
                    senti = ""
                    try:
                        if rate is not None and float(rate) >= 4:
                            senti = "good"
                        elif rate is not None and float(rate) <= 2:
                            senti = "bad"
                        else:
                            senti = "mid"
                    except (TypeError, ValueError):
                        senti = "mid"
                    clean.append({"review_id": str(r.get("id") or ""),
                                  "rating": rate, "body": r.get("body") or "",
                                  "created_at": r.get("when") or "",
                                  "sentiment": senti})
                selection_store.save_reviews(platform, key, clean)
        except Exception as exc:  # noqa: BLE001
            app_log.error("web-item-reviews", exc)
            res = {"ok": False, "why": "%s: %s" % (type(exc).__name__, exc)}

        def done() -> None:
            data = _item_bundle(platform, key)
            data["fetch_ok"] = bool(res.get("ok"))
            data["fetch_why"] = str(res.get("why") or "")
            # 页面明确写了「没有评价」不算失败：没评价就是没评价，照实说。
            data["no_reviews"] = bool(res.get("empty"))
            host = _host(ui)
            if host is not None:
                try:
                    host.js("window.xyPageCall&&window.xyPageCall('__xyItem',%s)"
                            % json.dumps([data], ensure_ascii=False))
                except Exception as exc:  # noqa: BLE001
                    app_log.error("web-item-reviews:push", exc)
            if res.get("ok"):
                toast(ui, "评论已抓到 %d 条。" % len(res.get("rows") or []), "ok")
            elif res.get("empty"):
                toast(ui, "这个商品还没有评价。", "info")
            else:
                toast(ui, res.get("why") or "评论没抓到。", "error")

        _after(ui, 0, done)

    threading.Thread(target=work, daemon=True, name="web-item-reviews").start()


def _open_tiktok(ui: Any, payload: Dict[str, Any]) -> None:
    """打开该商品在 TikTok 商城的主页（系统默认浏览器，不动内嵌页）。"""
    pid = "".join(ch for ch in str(payload.get("pid") or "") if ch.isalnum())
    if not pid:
        toast(ui, "没有商品ID，拼不出 TikTok 商品链接。", "warn")
        return
    url = "https://shop.tiktok.com/view/product/%s" % pid
    try:
        webbrowser.open(url)
        toast(ui, "已在浏览器打开 TikTok 商品页。", "ok")
    except Exception as exc:  # noqa: BLE001
        app_log.error("web-open-tiktok", exc)
        toast(ui, "打开浏览器失败：%s" % exc, "error")


# ------------------------------------------------------------- 设置页：存储与浏览器配置

def _storage_sections() -> List[Dict[str, Any]]:
    """设置页列出的文件产物类别（选择器仓库/元素库在数据库里，不进文件清理）。"""
    from .config import RUNTIME_DIR
    from .selection_data import IMAGE_DIR, OUTPUT_DIR
    return [
        {"key": "images", "label": "商品主图", "dir": str(IMAGE_DIR), "clean": "images"},
        {"key": "exports", "label": "导出快照", "dir": str(OUTPUT_DIR), "clean": "exports"},
        {"key": "logs", "label": "运行日志", "dir": str(RUNTIME_DIR / "logs"), "clean": "logs"},
        {"key": "failures", "label": "失败截图", "dir": str(RUNTIME_DIR / "failures"), "clean": "failures"},
        {"key": "tmp", "label": "临时文件", "dir": str(RUNTIME_DIR / "tmp"), "clean": "tmp"},
        {"key": "browser_cache", "label": "浏览器缓存", "dir": str(RUNTIME_DIR / "browser_data"), "clean": "browser_cache"},
    ]


def _settings_payload() -> Dict[str, Any]:
    """组装设置页数据：各目录路径 + 文件数/体积 + 当前浏览器连接配置。"""
    from . import cache_cleaner
    from .config import load_config
    stats = cache_cleaner.stats()
    bc = cache_cleaner.browser_cache_stats()
    sections: List[Dict[str, Any]] = []
    for s in _storage_sections():
        if s["clean"] == "browser_cache":
            st = {"files": bc["files"], "mb": bc["mb"]}
        else:
            st = stats.get(s["clean"]) or {"files": 0, "mb": 0.0}
        sections.append({**s, "files": float(st.get("files", 0)), "mb": float(st.get("mb", 0))})
    b = (load_config().get("browser") or {})
    return {"sections": sections, "browser": {
        "proxy": str(b.get("proxy") or ""),
        "profile": str(b.get("profile") or ""),
        "user_agent": str(b.get("user_agent") or ""),
        "call_timeout": str(b.get("call_timeout") or ""),
    }}


def _settings_push(ui: Any) -> None:
    """把设置页数据回灌到当前设置页 iframe。"""
    host = _host(ui)
    if host is None:
        return
    data = json.dumps(_settings_payload(), ensure_ascii=False)
    host.js_when_ready(
        "try{if(window.xyHydrate){window.xyHydrate('settings',%s);}}catch(e){}" % data)


def _settings_clean(ui: Any, payload: Dict[str, Any]) -> None:
    """按类别清理文件产物；浏览器缓存只清可再生 Cache，不碰 Cookie 与登录资料。"""
    keys = payload.get("keys") or []
    if keys == ["all"]:
        keys = [s["key"] for s in _storage_sections()]
    secs = {s["key"]: s for s in _storage_sections()}
    keys = [k for k in keys if k in secs]
    if not keys:
        toast(ui, "没有可清理的类别。", "warn")
        return

    def work() -> None:
        from . import cache_cleaner, selection_store
        deleted = 0
        freed = 0.0
        errs: List[str] = []
        for k in keys:
            clean = secs[k]["clean"]
            try:
                if clean == "browser_cache":
                    r = cache_cleaner.clean_browser_cache()
                else:
                    r = cache_cleaner.clean([clean])
                    if clean == "images":
                        # 图片目录再扫一遍，删掉没被任何在售/回收站商品引用的孤儿图
                        selection_store.cleanup_orphan_images()
                deleted += int(r.get("deleted", 0))
                freed += float(r.get("mb", 0))
            except Exception as e:
                errs.append(str(e)[:80])
                swallow.note("web-settings-clean", e)

        def done() -> None:
            if errs:
                toast(ui, f"清理完成 {deleted} 项，部分失败：{'; '.join(errs[:2])}", "warn")
            else:
                toast(ui, f"已清理 {deleted} 个文件，释放 {freed:.1f} MB。", "ok")
            _settings_push(ui)
        _after(ui, 0, done)

    threading.Thread(target=work, daemon=True, name="settings-clean").start()


def _settings_save_browser(ui: Any, payload: Dict[str, Any]) -> None:
    """保存浏览器连接配置（代理 / profile / UA / 超时），规整后落 config.json。"""
    from . import browser as _b
    from .config import load_config, save_config
    cfg = load_config()
    norm = _b.normalize_browser_cfg(payload or {}, defaults=cfg.get("browser") or {})
    cfg.setdefault("browser", {}).update(norm)
    save_config(cfg)
    toast(ui, "浏览器连接配置已保存；下次启动内置浏览器时生效。", "ok")
    _settings_push(ui)


def _settings_open_dir(ui: Any, payload: Dict[str, Any]) -> None:
    """在系统资源管理器打开对应产物目录。"""
    sec = next((s for s in _storage_sections() if s["key"] == payload.get("key")), None)
    if sec:
        webbrowser.open(sec["dir"])


# ------------------------------------------------------------- 占位动作

# ------------------------------------------------------------- 分发

_ACTIONS: Dict[str, Callable[[Any, Dict[str, Any]], None]] = {
    # 选品
    "pick_start": lambda ui, p: _pick_start(ui, p),
    "pick_platform": lambda ui, p: _pick_platform(ui, p),
    "sync_categories": lambda ui, p: _sync_categories(ui, p),
    "pick_resume": lambda ui, p: _pick_resume(ui),
    "pick_history": lambda ui, p: _pick_history(ui),
    "pick_pause": lambda ui, p: _pick_pause(ui),
    "pick_stop": lambda ui, p: _pick_stop(ui),
    "pick_export": lambda ui, p: _export_all(ui),
    # 商品库
    "lib_backup": lambda ui, p: _backup_db(ui),
    "lib_export": lambda ui, p: _export_all(ui),
    "lib_delete": lambda ui, p: _lib_delete(ui, p),
    "lib_undo": lambda ui, p: _lib_undo(ui, p),
    "lib_issues": lambda ui, p: _lib_issues(ui, p),
    "lib_health": lambda ui, p: _lib_health(ui, p),
    "lib_alerts": lambda ui, p: _lib_alerts(ui, p),
    "lib_restore": lambda ui, p: _lib_restore(ui, p),
    "lib_flag": lambda ui, p: _lib_flag(ui, p),
    "lib_tag": lambda ui, p: _lib_tag(ui, p),
    "lib_archive": lambda ui, p: _lib_archive(ui, p),
    "lib_dupes": lambda ui, p: _lib_dupes(ui, p),
    "lib_merge": lambda ui, p: _lib_merge(ui, p),
    # 1688 以图搜款
    "pick_img_search": lambda ui, p: _pick_img_search(ui, p),
    "lib_img_search": lambda ui, p: _lib_img_search(ui, p),
    "img_search_latest": lambda ui, p: _img_search_latest(ui, p),
    # 登录
    "login": lambda ui, p: _open_login(ui),
    # 商品详情
    "item_detail": lambda ui, p: _item_detail(ui, p),
    "item_fetch": lambda ui, p: _item_fetch(ui, p),
    "item_reviews": lambda ui, p: _item_reviews(ui, p),
    "open_tiktok": lambda ui, p: _open_tiktok(ui, p),
    # 节日日历 / 平台政策
    "festival_refresh": lambda ui, p: _festival_refresh(ui, p),
    "policy_refresh": lambda ui, p: _policy_refresh(ui, p),
    "policy_read": lambda ui, p: _policy_read(ui, p),
    # 店铺真实数据
    # 设置页
    "settings_clean": lambda ui, p: _settings_clean(ui, p),
    "settings_save_browser": lambda ui, p: _settings_save_browser(ui, p),
    "settings_open_dir": lambda ui, p: _settings_open_dir(ui, p),
    "settings_stats": lambda ui, p: _settings_push(ui),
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

