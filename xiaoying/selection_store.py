# -*- coding: utf-8 -*-
"""FastMoss 选品持续更新库。

不是“每次跑完生成一份快照、跨天去重”，而是按商品持续更新：
- 同一个商品保留首次采集、最近采集、采集次数；
- 每次采集都追加一条 observation，形成销量/排名变化历史；
- 最新总表始终只有一行一个商品，今天的 10 单会被明天的 20 单覆盖；
- 旧字段不会被空值或 0 误覆盖（例如详情页没采到 7 天数据时，保留榜单行数据）。
"""
from __future__ import annotations
from . import swallow

import csv
import hashlib
import json
import re
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .selection_data import FIELDS, OUTPUT_DIR, csv_cell, num

DB_PATH = OUTPUT_DIR / "selection_store.db"

# 建表/索引/迁移只在进程内跑一次；后续 26 处 init_db() 调用直接返回，
# 避免每次查询都重跑 executescript 解析整段 DDL。按库路径区分，便于测试换库重建。
_DB_INIT_DONE: Optional[str] = None

_PRODUCT_COLUMNS = (
    "platform", "product_key", "product_id", "title", "shop", "category",
    "country", "rank_type", "rank", "total_sales", "total_gmv", "sales7",
    "gmv7", "price_min", "price_max", "commission", "creators", "videos",
    "image", "url", "source", "first_seen", "last_seen", "update_count",
    "prev_rank", "prev_total_sales", "prev_total_gmv", "prev_sales7",
    "prev_gmv7", "payload_json",
)

HISTORY_FIELDS = [
    "run_id", "平台", "商品ID", "标题", "排名", "榜单", "国家/地区", "类目",
    "跟品建议", "AI分", "总销量", "总销售额", "总GMV", "近7天销量", "近7天销售额", "佣金比例",
    "售价下限", "售价上限", "运费", "关联达人", "视频数", "主图",
    "商品链接", "采集时间", "采集方式",
]


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def product_key(platform: str, row: Dict[str, Any]) -> str:
    pid = str(row.get("商品ID") or "").strip()
    # 商品身份只看“平台 + 国家 + 榜单 + 商品ID”，不把类目放进来：
    # 榜单行类目和详情页类目经常写法不同，旧逻辑会把同一个商品拆成两行。
    # 同一商品如果在不同榜单出现，仍按榜单分开持续更新。
    scope = "|".join([
        str(row.get("国家/地区") or ""),
        str(row.get("榜单") or ""),
    ])
    scope_hash = hashlib.sha1(scope.encode("utf-8")).hexdigest()[:8]
    if pid:
        return f"id:{pid}|{scope_hash}"
    basis = "%s|%s|%s|%s|%s" % (
        platform, row.get("标题") or "", row.get("店铺") or "",
        row.get("商品链接") or row.get("TikTok链接") or "", scope)
    return "hash:" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:20]


def _connect() -> sqlite3.Connection:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    try:
        conn = sqlite3.connect(str(DB_PATH), timeout=20)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=8000")
        # 打开后探一次页头；坏库（截断/非 db）可能在连接阶段不报错，
        # 到首条查询才抛 DatabaseError，这里提前识别并归档重建。
        conn.execute("PRAGMA user_version").fetchone()
        return conn
    except sqlite3.Error:
        # 坏库（截断/非 db）在打开、设 WAL 或探页头时就报错：先归档坏文件再建新库。
        try:
            _rebuild_corrupt_db(None)
        except Exception as e:
            swallow.note("selection_store:_connect:88", e)
        conn = sqlite3.connect(str(DB_PATH), timeout=20)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=8000")
        return conn


def _merge_legacy_duplicates(conn: sqlite3.Connection) -> None:
    """一次性合并旧版“类目进 key”造成的同商品多行。

    只合并有明确商品 ID 的行；按 platform + product_id + country + rank_type 分组。
    保留最近一次采集那行，把旧行里的非空字段并进去，观测历史改挂到保留 key。
    """
    groups = conn.execute(
        "SELECT platform, product_id, country, rank_type, COUNT(*) AS n "
        "FROM products WHERE product_id<>'' "
        "GROUP BY platform, product_id, country, rank_type HAVING n>1"
    ).fetchall()
    for g in groups:
        rows = conn.execute(
            "SELECT * FROM products WHERE platform=? AND product_id=? AND country=? AND rank_type=? "
            "ORDER BY last_seen ASC, rowid ASC",
            (g["platform"], g["product_id"], g["country"], g["rank_type"]),
        ).fetchall()
        if len(rows) < 2:
            continue
        keep = rows[-1]
        merged: Dict[str, Any] = {}
        first_seen = min((r["first_seen"] or "" for r in rows if r["first_seen"]), default="")
        last_seen = max((r["last_seen"] or "" for r in rows if r["last_seen"]), default="")
        total_count = 0
        for r in rows:
            try:
                payload = json.loads(r["payload_json"] or "{}")
            except Exception:
                payload = {}
            for k, v in payload.items():
                if _blank(v):
                    continue
                # 旧->新依次覆盖；新版没采到的 0 不覆盖旧版真值。
                if v in (0, 0.0, "0") and merged.get(k):
                    continue
                merged[k] = v
            total_count += int(r["update_count"] or 0)
        merged["首次采集时间"] = first_seen or merged.get("首次采集时间") or ""
        merged["最近采集时间"] = last_seen or merged.get("最近采集时间") or ""
        merged["采集次数"] = total_count
        merged["更新状态"] = "更新" if total_count > 1 else "新增"
        payload = json.dumps(merged, ensure_ascii=False)
        conn.execute(
            "UPDATE products SET payload_json=?, first_seen=?, last_seen=?, update_count=? "
            "WHERE platform=? AND product_key=?",
            (payload, first_seen, last_seen, total_count,
             keep["platform"], keep["product_key"]),
        )
        for r in rows[:-1]:
            conn.execute(
                "UPDATE observations SET product_key=? WHERE platform=? AND product_key=?",
                (keep["product_key"], r["platform"], r["product_key"]),
            )
            conn.execute(
                "DELETE FROM products WHERE platform=? AND product_key=?",
                (r["platform"], r["product_key"]),
            )


def _rebuild_corrupt_db(conn: Optional[sqlite3.Connection] = None) -> None:
    """主库损坏（截断/非 db/页读不出）时归档坏文件并重建空库，避免阻断采集启动。"""
    if conn is not None:
        try:
            conn.close()
        except Exception as e:
            swallow.note("selection_store:_rebuild_corrupt_db:160", e)
    # Windows 上 close 后句柄释放有延迟，稍候再移动，避免坏文件被占用残留。
    time.sleep(0.25)
    bak_dir = OUTPUT_DIR / "corrupt"
    bak_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    for suffix in ("", "-wal", "-shm"):
        f = DB_PATH.with_name(DB_PATH.name + suffix)
        if not f.exists():
            continue
        moved = False
        for _ in range(3):
            try:
                shutil.move(str(f), str(bak_dir / f"{DB_PATH.name}{suffix}.{stamp}"))
                moved = True
                break
            except Exception:
                time.sleep(0.15)
        if moved:
            continue
        # 移不走（占用/权限）：先尝试删除；仍被占用时截断清空文件内容，
        # 让新连接基于空文件建库，而不是保留坏页被再次读到。
        try:
            f.unlink()
            continue
        except Exception as e:
            swallow.note("selection_store:_rebuild_corrupt_db:186", e)
        try:
            with open(f, "wb"):
                pass
        except Exception as e:
            swallow.note("selection_store:_rebuild_corrupt_db:191", e)


_SCHEMA_SQL = """
            CREATE TABLE IF NOT EXISTS products (
                platform TEXT NOT NULL,
                product_key TEXT NOT NULL,
                product_id TEXT DEFAULT '',
                title TEXT DEFAULT '',
                shop TEXT DEFAULT '',
                category TEXT DEFAULT '',
                country TEXT DEFAULT '',
                rank_type TEXT DEFAULT '',
                rank INTEGER DEFAULT 0,
                total_sales INTEGER DEFAULT 0,
                total_gmv REAL DEFAULT 0,
                sales7 INTEGER DEFAULT 0,
                gmv7 REAL DEFAULT 0,
                price_min REAL DEFAULT 0,
                price_max REAL DEFAULT 0,
                commission REAL DEFAULT 0,
                creators INTEGER DEFAULT 0,
                videos INTEGER DEFAULT 0,
                image TEXT DEFAULT '',
                url TEXT DEFAULT '',
                source TEXT DEFAULT '',
                first_seen TEXT DEFAULT '',
                last_seen TEXT DEFAULT '',
                update_count INTEGER DEFAULT 0,
                prev_rank INTEGER DEFAULT 0,
                prev_total_sales INTEGER DEFAULT 0,
                prev_total_gmv REAL DEFAULT 0,
                prev_sales7 INTEGER DEFAULT 0,
                prev_gmv7 REAL DEFAULT 0,
                payload_json TEXT DEFAULT '{}',
                PRIMARY KEY (platform, product_key)
            );
            CREATE TABLE IF NOT EXISTS observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT DEFAULT '',
                platform TEXT DEFAULT '',
                product_key TEXT DEFAULT '',
                product_id TEXT DEFAULT '',
                observed_at TEXT DEFAULT '',
                rank INTEGER DEFAULT 0,
                rank_type TEXT DEFAULT '',
                country TEXT DEFAULT '',
                category TEXT DEFAULT '',
                total_sales INTEGER DEFAULT 0,
                total_gmv REAL DEFAULT 0,
                sales7 INTEGER DEFAULT 0,
                gmv7 REAL DEFAULT 0,
                price_min REAL DEFAULT 0,
                price_max REAL DEFAULT 0,
                commission REAL DEFAULT 0,
                creators INTEGER DEFAULT 0,
                videos INTEGER DEFAULT 0,
                source TEXT DEFAULT '',
                payload_json TEXT DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_products_last
                ON products(platform, last_seen);
            CREATE INDEX IF NOT EXISTS idx_products_filter
                ON products(platform, country, rank_type);
            CREATE INDEX IF NOT EXISTS idx_obs_key
                ON observations(platform, product_key, observed_at);
            CREATE INDEX IF NOT EXISTS idx_obs_run
                ON observations(run_id);
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                platform TEXT DEFAULT '',
                started_at TEXT DEFAULT '',
                finished_at TEXT DEFAULT '',
                status TEXT DEFAULT 'running',
                mode TEXT DEFAULT '',
                params_json TEXT DEFAULT '{}',
                total INTEGER DEFAULT 0,
                done INTEGER DEFAULT 0,
                new_count INTEGER DEFAULT 0,
                update_count INTEGER DEFAULT 0,
                message TEXT DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_runs_platform
                ON runs(platform, started_at);
            CREATE TABLE IF NOT EXISTS watchlist (
                platform TEXT NOT NULL,
                product_key TEXT NOT NULL,
                title TEXT DEFAULT '',
                url TEXT DEFAULT '',
                image TEXT DEFAULT '',
                note TEXT DEFAULT '',
                snapshot_json TEXT DEFAULT '{}',
                added_at TEXT DEFAULT '',
                PRIMARY KEY (platform, product_key)
            );
            CREATE TABLE IF NOT EXISTS outcomes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                platform TEXT NOT NULL,
                product_key TEXT NOT NULL,
                product_id TEXT DEFAULT '',
                title TEXT DEFAULT '',
                label TEXT DEFAULT '',
                success INTEGER DEFAULT 0,
                sales7 INTEGER DEFAULT 0,
                sales14 INTEGER DEFAULT 0,
                sales30 INTEGER DEFAULT 0,
                gmv30 REAL DEFAULT 0,
                profit REAL DEFAULT 0,
                return_rate REAL DEFAULT 0,
                note TEXT DEFAULT '',
                rule_score REAL DEFAULT 0,
                feature_json TEXT DEFAULT '[]',
                recorded_at TEXT DEFAULT '',
                updated_at TEXT DEFAULT '',
                UNIQUE(platform, product_key)
            );
            CREATE INDEX IF NOT EXISTS idx_outcomes_platform
                ON outcomes(platform, updated_at);
            CREATE INDEX IF NOT EXISTS idx_watchlist_platform_added
                ON watchlist(platform, added_at);
            """


def init_db() -> None:
    global _DB_INIT_DONE
    if _DB_INIT_DONE == str(DB_PATH):
        return
    conn = _connect()
    try:
        conn.executescript(_SCHEMA_SQL)
        try:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
            if version < 1:
                _merge_legacy_duplicates(conn)
                conn.execute("PRAGMA user_version=1")
            if version < 2:
                conn.execute("PRAGMA user_version=2")
        except Exception:
            # 迁移失败不能挡住正常采集；下次启动再试。
            pass
        conn.commit()
    except sqlite3.Error:
        # 主库损坏：归档坏文件（含 WAL/SHM）后重建空库，不让坏库阻断启动。
        # 旧连接可能尚未成功建立、仍持有坏文件句柄，这里不把它传进归档；
        # 由下方 _connect() 在干净状态下重新归档并建新库。
        try:
            conn.close()
        except Exception as e:
            swallow.note("selection_store:init_db:339", e)
        _rebuild_corrupt_db(None)
        try:
            _DB_INIT_DONE = None
            conn = _connect()
            conn.executescript(_SCHEMA_SQL)
            conn.commit()
        except Exception:
            try:
                conn.close()
            except Exception as e:
                swallow.note("selection_store:init_db:350", e)
            return
    finally:
        try:
            conn.close()
        except Exception as e:
            swallow.note("selection_store:init_db:356", e)
    _DB_INIT_DONE = str(DB_PATH)


def record_run_start(run_id: str, platform: str, params: Dict[str, Any],
                     total: int = 0) -> None:
    """记录一次选品运行，供“运行历史”页读取。"""
    init_db()
    conn = _connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO runs(run_id,platform,started_at,finished_at,status,mode,"
            "params_json,total,done,new_count,update_count,message) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(run_id), str(platform), _now(), "", "running",
             str(params.get("mode") or ""), json.dumps(params, ensure_ascii=False),
             int(total or 0), 0, 0, 0, ""),
        )
        conn.commit()
    finally:
        conn.close()


def record_run_progress(run_id: str, done: int, total: int) -> None:
    """每采到一条刷新一次进度；断点续跑也读这里。"""
    init_db()
    conn = _connect()
    try:
        conn.execute(
            "UPDATE runs SET done=?, total=?, status='running' WHERE run_id=?",
            (int(done or 0), int(total or 0), str(run_id)),
        )
        conn.commit()
    finally:
        conn.close()


def record_run_finish(run_id: str, status: str, done: int, total: int,
                      new_count: int = 0, update_count: int = 0,
                      message: str = "") -> None:
    init_db()
    conn = _connect()
    try:
        conn.execute(
            "UPDATE runs SET finished_at=?, status=?, done=?, total=?, "
            "new_count=?, update_count=?, message=? WHERE run_id=?",
            (_now(), str(status), int(done or 0), int(total or 0),
             int(new_count or 0), int(update_count or 0), str(message or ""), str(run_id)),
        )
        conn.commit()
    finally:
        conn.close()


def list_runs(platform: str = "", limit: int = 30) -> List[Dict[str, str]]:
    init_db()
    conn = _connect()
    try:
        sql = "SELECT * FROM runs"
        params: List[Any] = []
        if platform:
            sql += " WHERE platform=?"
            params.append(platform)
        sql += " ORDER BY started_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        out: List[Dict[str, str]] = []
        for r in conn.execute(sql, params):
            item = dict(r)
            try:
                item["params"] = json.loads(item.get("params_json") or "{}")
            except Exception:
                item["params"] = {}
            out.append(item)
        return out
    finally:
        conn.close()


def clear_runs() -> int:
    """清空运行历史记录（含断点），返回删除条数。商品库/跟品/回填结果不受影响。"""
    init_db()
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM runs")
        conn.commit()
        return int(cur.rowcount or 0)
    finally:
        conn.close()


def prune_old(keep_days: int) -> Dict[str, int]:
    """按保留天数清理选品过程数据：观测历史 observations、运行历史 runs。

    商品库 products、跟品清单 watchlist、回填结果 outcomes 属于资产，一律不删。
    时间戳为空的记录不参与比较，避免误删。返回各类删除条数。
    """
    init_db()
    keep = max(1, int(keep_days or 15))
    cutoff = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - keep * 86400))
    conn = _connect()
    out = {"observations": 0, "runs": 0}
    try:
        cur = conn.execute(
            "DELETE FROM observations WHERE observed_at <> '' AND observed_at < ?", (cutoff,))
        out["observations"] = int(cur.rowcount or 0)
        cur = conn.execute(
            "DELETE FROM runs WHERE started_at <> '' AND started_at < ?", (cutoff,))
        out["runs"] = int(cur.rowcount or 0)
        conn.commit()
    finally:
        conn.close()
    return out


def add_watch(platform: str, row: Dict[str, Any], note: str = "") -> None:
    """加入跟品清单；以商品 key 去重，重复加入只更新快照。"""
    init_db()
    key = product_key(platform, row)
    conn = _connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO watchlist(platform,product_key,title,url,image,note,"
            "snapshot_json,added_at) VALUES(?,?,?,?,?,?,?,?)",
            (str(platform), key, str(row.get("标题") or ""),
             str(row.get("商品链接") or row.get("TikTok链接") or ""),
             str(row.get("主图") or ""), str(note or ""),
             json.dumps(row, ensure_ascii=False), _now()),
        )
        conn.commit()
    finally:
        conn.close()


def remove_watch(platform: str, key: str) -> None:
    init_db()
    conn = _connect()
    try:
        conn.execute("DELETE FROM watchlist WHERE platform=? AND product_key=?",
                     (str(platform), str(key)))
        conn.commit()
    finally:
        conn.close()


def remove_watches(items: List[Tuple[str, str]]) -> int:
    """批量移出跟品清单，单事务提交，避免逐条开连接写库。"""
    init_db()
    todo = [(str(p), str(k)) for p, k in items if p and k]
    if not todo:
        return 0
    conn = _connect()
    try:
        conn.executemany(
            "DELETE FROM watchlist WHERE platform=? AND product_key=?", todo)
        conn.commit()
        return len(todo)
    finally:
        conn.close()


def list_watch(platform: str = "", limit: int = 200) -> List[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        sql = "SELECT * FROM watchlist"
        params: List[Any] = []
        if platform:
            sql += " WHERE platform=?"
            params.append(platform)
        sql += " ORDER BY added_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        out = []
        for r in conn.execute(sql, params):
            item = dict(r)
            try:
                item.update(json.loads(item.get("snapshot_json") or "{}"))
            except Exception as e:
                swallow.note("selection_store:list_watch:533", e)
            item["product_key"] = r["product_key"]
            out.append(item)
        return out
    finally:
        conn.close()


def trend(platform: str, key: str, limit: int = 40) -> List[Dict[str, Any]]:
    """单个商品的观测历史，按时间正序；用于趋势窗口。"""
    init_db()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM observations WHERE platform=? AND product_key=? "
            "ORDER BY observed_at DESC, id DESC LIMIT ?",
            (str(platform), str(key), max(1, int(limit))),
        ).fetchall()
        out = []
        for r in reversed(rows):
            item = dict(r)
            try:
                item.update(json.loads(item.get("payload_json") or "{}"))
            except Exception as e:
                swallow.note("selection_store:trend:557", e)
            item["observed_at"] = r["observed_at"]
            out.append(item)
        return out
    finally:
        conn.close()


def save_outcome(platform: str, row: Dict[str, Any], label: str,
                 success: int, metrics: Dict[str, Any], note: str = "",
                 rule_score: float = 0.0, feature_json: str = "[]") -> Dict[str, Any]:
    """回填一条真实业务结果；同一商品重复回填只更新，不产生重复行。"""
    init_db()
    key = product_key(platform, row)
    now = _now()
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO outcomes
               (platform, product_key, product_id, title, label, success,
                sales7, sales14, sales30, gmv30, profit, return_rate, note,
                rule_score, feature_json, recorded_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(platform, product_key) DO UPDATE SET
                 product_id=excluded.product_id,
                 title=excluded.title,
                 label=excluded.label,
                 success=excluded.success,
                 sales7=excluded.sales7,
                 sales14=excluded.sales14,
                 sales30=excluded.sales30,
                 gmv30=excluded.gmv30,
                 profit=excluded.profit,
                 return_rate=excluded.return_rate,
                 note=excluded.note,
                 rule_score=excluded.rule_score,
                 feature_json=excluded.feature_json,
                 updated_at=excluded.updated_at
            """,
            (str(platform), key, str(row.get("商品ID") or ""),
             str(row.get("标题") or ""), str(label or ""), int(success or 0),
             int(metrics.get("sales7") or 0), int(metrics.get("sales14") or 0),
             int(metrics.get("sales30") or 0), float(metrics.get("gmv30") or 0.0),
             float(metrics.get("profit") or 0.0), float(metrics.get("return_rate") or 0.0),
             str(note or ""), float(rule_score or 0.0), str(feature_json or "[]"),
             now, now),
        )
        conn.commit()
        return get_outcome(platform, key) or {}
    finally:
        conn.close()


def get_outcome(platform: str, key: str) -> Optional[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        r = conn.execute(
            "SELECT * FROM outcomes WHERE platform=? AND product_key=?",
            (str(platform), str(key)),
        ).fetchone()
        return dict(r) if r else None
    finally:
        conn.close()


def list_outcomes(platform: str = "", limit: int = 500) -> List[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        sql = "SELECT * FROM outcomes"
        params: List[Any] = []
        if platform:
            sql += " WHERE platform=?"
            params.append(str(platform))
        sql += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params.append(max(1, int(limit)))
        return [dict(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()


def outcome_stats(platform: str = "") -> Dict[str, int]:
    init_db()
    conn = _connect()
    try:
        where = " WHERE platform=?" if platform else ""
        params = (str(platform),) if platform else ()
        row = conn.execute(
            "SELECT COUNT(*) AS n, SUM(CASE WHEN success=1 THEN 1 ELSE 0 END) AS ok, "
            "SUM(CASE WHEN success=0 THEN 1 ELSE 0 END) AS bad FROM outcomes" + where,
            params,
        ).fetchone()
        return {
            "n": int(row["n"] or 0),
            "success": int(row["ok"] or 0),
            "fail": int(row["bad"] or 0),
        }
    finally:
        conn.close()


def delete_outcome(outcome_id: int) -> None:
    init_db()
    conn = _connect()
    try:
        conn.execute("DELETE FROM outcomes WHERE id=?", (int(outcome_id),))
        conn.commit()
    finally:
        conn.close()


def delete_outcomes(outcome_ids: List[int]) -> int:
    """批量删除结果台账，单事务提交，避免逐条开连接写库。"""
    init_db()
    todo = [int(i) for i in outcome_ids if i]
    if not todo:
        return 0
    conn = _connect()
    try:
        conn.executemany("DELETE FROM outcomes WHERE id=?", [(i,) for i in todo])
        conn.commit()
        return len(todo)
    finally:
        conn.close()


def export_outcomes(platform: str = "", stamp: str = "") -> str:
    init_db()
    rows = list_outcomes(platform, limit=100000)
    stamp = stamp or time.strftime("%Y%m%d_%H%M%S")
    path = OUTPUT_DIR / f"真实结果台账_{platform or 'all'}_{stamp}.csv"
    columns = [
        "记录时间", "平台", "商品ID", "标题", "结果标签", "是否成功",
        "7天销量", "14天销量", "30天销量", "30天GMV", "实际利润",
        "退货率%", "规则分", "备注",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for r in rows:
            writer.writerow({
                "记录时间": r.get("updated_at") or "",
                "平台": r.get("platform") or "",
                "商品ID": r.get("product_id") or "",
                "标题": csv_cell(r.get("title") or ""),
                "结果标签": r.get("label") or "",
                "是否成功": "成功" if int(r.get("success") or 0) else "失败",
                "7天销量": r.get("sales7") or 0,
                "14天销量": r.get("sales14") or 0,
                "30天销量": r.get("sales30") or 0,
                "30天GMV": r.get("gmv30") or 0,
                "实际利润": r.get("profit") or 0,
                "退货率%": r.get("return_rate") or 0,
                "规则分": r.get("rule_score") or 0,
                "备注": csv_cell(r.get("note") or ""),
            })
    return str(path)


def latest_run(platform: str = "") -> Optional[Dict[str, Any]]:
    rows = list_runs(platform, limit=1)
    return rows[0] if rows else None


class SelectionStore:
    """一个流水线运行内的持续更新写入器。"""

    def __init__(self, platform: str, run_id: str = "") -> None:
        init_db()
        self.platform = platform
        self.run_id = run_id or time.strftime("%Y%m%d_%H%M%S")
        self.conn = _connect()

    def close(self) -> None:
        try:
            self.conn.commit()
        finally:
            self.conn.close()

    def upsert(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """写入/更新一个商品，返回带“上次值/增量/更新状态”的行。"""
        new = dict(row)
        key = product_key(self.platform, new)
        now = _now()
        # 兼容旧库：旧 key 里混入了类目，同一个商品会被当成新商品。
        # 优先按 product_id + 国家 + 榜单 找旧行，找到就沿用旧 key，避免拆行。
        old = None
        pid = str(new.get("商品ID") or "").strip()
        if pid:
            cur = self.conn.execute(
                "SELECT * FROM products WHERE platform=? AND product_id=? AND country=? "
                "AND rank_type=? ORDER BY last_seen DESC LIMIT 1",
                (self.platform, pid, new.get("国家/地区") or "", new.get("榜单") or ""),
            )
            old = cur.fetchone()
        if old is None:
            title = str(new.get("标题") or "").strip()
            shop = str(new.get("店铺") or "").strip()
            if title:
                cur = self.conn.execute(
                    "SELECT * FROM products WHERE platform=? AND title=? AND shop=? AND country=? "
                    "AND rank_type=? ORDER BY last_seen DESC LIMIT 1",
                    (self.platform, title, shop, new.get("国家/地区") or "", new.get("榜单") or ""),
                )
                old = cur.fetchone()
        if old is not None:
            key = str(old["product_key"])
        if old is None:
            cur = self.conn.execute(
                "SELECT * FROM products WHERE platform=? AND product_key=?",
                (self.platform, key),
            )
            old = cur.fetchone()
        old_payload: Dict[str, Any] = {}
        if old:
            try:
                old_payload = json.loads(old["payload_json"] or "{}")
            except Exception:
                old_payload = {}
        merged: Dict[str, Any] = dict(old_payload)
        numeric_preserve = {
            "商品卡占比", "店铺自营占比", "达人分销占比", "视频占比", "直播占比",
            "广告流量占比", "广告消耗", "广告ROI", "广告曝光", "售价下限", "售价上限",
            "总销量", "总销售额", "关联达人", "视频数", "SKU数", "评论数",
        }
        for k, v in new.items():
            if _blank(v):
                continue
            # 7天数据缺失时不能把旧值改成 0；有明确来源才允许覆盖。
            if k in ("近7天销量", "近7天销售额") and not new.get("7天数据来源"):
                if old_payload.get(k):
                    continue
            # 详情页/换榜单没返回的 0，不要覆盖旧的非零真值。
            if k in numeric_preserve and v in (0, 0.0, "0") and old_payload.get(k):
                continue
            if k == "总GMV" and v in (0, 0.0) and old_payload.get("总GMV"):
                continue
            merged[k] = v
        merged.setdefault("平台", new.get("平台") or self.platform)
        merged["商品ID"] = merged.get("商品ID") or str(new.get("商品ID") or "")
        merged["商品链接"] = merged.get("商品链接") or str(new.get("商品链接") or "")
        merged["采集时间"] = now
        merged["最近采集时间"] = now
        merged["首次采集时间"] = (old["first_seen"] if old and old["first_seen"] else
                                  merged.get("首次采集时间") or now)
        merged["采集次数"] = int(old["update_count"] or 0) + 1 if old else 1
        merged["更新状态"] = "更新" if old else "新增"

        old_rank = int(old["rank"] or 0) if old else 0
        old_total = int(old["total_sales"] or 0) if old else 0
        old_gmv = float(old["total_gmv"] or 0) if old else 0.0
        old_sales7 = int(old["sales7"] or 0) if old else 0
        old_gmv7 = float(old["gmv7"] or 0) if old else 0.0
        old_price_min = float(old["price_min"] or 0) if old else 0.0
        old_price_max = float(old["price_max"] or 0) if old else 0.0
        rank = int(num(merged.get("排名")))
        total_sales = int(num(merged.get("总销量")))
        total_gmv = float(num(merged.get("总销售额")))
        sales7 = int(num(merged.get("近7天销量")))
        gmv7 = float(num(merged.get("近7天销售额")))
        price_min = float(num(merged.get("售价下限")))
        price_max = float(num(merged.get("售价上限")))

        merged["上次排名"] = old_rank if old else ""
        merged["排名变化"] = (old_rank - rank) if (old and old_rank and rank) else ""
        merged["上次总销量"] = old_total if old else ""
        merged["总销量增量"] = (total_sales - old_total) if old else ""
        merged["上次总销售额"] = old_gmv if old else ""
        merged["总销售额增量"] = round(total_gmv - old_gmv, 2) if old else ""
        merged["上次近7天销量"] = old_sales7 if old else ""
        merged["近7天销量增量"] = (sales7 - old_sales7) if old else ""
        merged["上次近7天销售额"] = old_gmv7 if old else ""
        merged["近7天销售额增量"] = round(gmv7 - old_gmv7, 2) if old else ""
        merged["上次售价下限"] = old_price_min if old else ""
        merged["上次售价上限"] = old_price_max if old else ""
        if old and old_price_min and price_min:
            merged["售价变化"] = round(price_min - old_price_min, 2)
        else:
            merged["售价变化"] = ""

        payload = json.dumps(merged, ensure_ascii=False)
        values = (
            self.platform, key, merged.get("商品ID") or "", merged.get("标题") or "",
            merged.get("店铺") or "", merged.get("类目") or "", merged.get("国家/地区") or "",
            merged.get("榜单") or "", rank, total_sales, total_gmv, sales7, gmv7,
            float(num(merged.get("售价下限"))), float(num(merged.get("售价上限"))),
            float(num(merged.get("佣金比例"))), int(num(merged.get("关联达人"))),
            int(num(merged.get("视频数"))), merged.get("主图") or "",
            merged.get("商品链接") or "", merged.get("采集方式") or "",
            merged["首次采集时间"], now, int(merged["采集次数"]),
            old_rank, old_total, old_gmv, old_sales7, old_gmv7, payload,
        )
        sql = (
            "INSERT INTO products (%s) VALUES (%s) "
            "ON CONFLICT(platform, product_key) DO UPDATE SET "
            "product_id=excluded.product_id, title=excluded.title, shop=excluded.shop, "
            "category=excluded.category, country=excluded.country, rank_type=excluded.rank_type, "
            "rank=excluded.rank, total_sales=excluded.total_sales, total_gmv=excluded.total_gmv, "
            "sales7=excluded.sales7, gmv7=excluded.gmv7, price_min=excluded.price_min, "
            "price_max=excluded.price_max, commission=excluded.commission, "
            "creators=excluded.creators, videos=excluded.videos, image=excluded.image, "
            "url=excluded.url, source=excluded.source, first_seen=excluded.first_seen, "
            "last_seen=excluded.last_seen, update_count=excluded.update_count, "
            "prev_rank=excluded.prev_rank, prev_total_sales=excluded.prev_total_sales, "
            "prev_total_gmv=excluded.prev_total_gmv, prev_sales7=excluded.prev_sales7, "
            "prev_gmv7=excluded.prev_gmv7, payload_json=excluded.payload_json"
        ) % (", ".join(_PRODUCT_COLUMNS), ", ".join("?" for _ in _PRODUCT_COLUMNS))
        self.conn.execute(sql, values)
        self.conn.execute(
            """INSERT INTO observations
               (run_id, platform, product_key, product_id, observed_at, rank, rank_type,
                country, category, total_sales, total_gmv, sales7, gmv7, price_min,
                price_max, commission, creators, videos, source, payload_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (self.run_id, self.platform, key, merged.get("商品ID") or "", now, rank,
             merged.get("榜单") or "", merged.get("国家/地区") or "", merged.get("类目") or "",
             total_sales, total_gmv, sales7, gmv7, float(num(merged.get("售价下限"))),
             float(num(merged.get("售价上限"))), float(num(merged.get("佣金比例"))),
             int(num(merged.get("关联达人"))), int(num(merged.get("视频数"))),
             merged.get("采集方式") or "", payload),
        )
        self.conn.commit()
        for k in FIELDS:
            merged.setdefault(k, "")
        return merged

    def stats(self) -> Dict[str, int]:
        cur = self.conn.execute(
            "SELECT COUNT(*) AS n FROM products WHERE platform=?", (self.platform,)
        )
        return {"products": int(cur.fetchone()["n"] or 0)}


def library_counts(today_key: str = "") -> Dict[str, int]:
    """首页 KPI 轻量计数：总数 / 今日新增走 SQL 聚合，不全量反序列化 payload_json。

    审查、异常这类散落在 JSON 字段里的标记仍由调用方轻量过滤；这里只把最贵的
    全表 COUNT 与日期匹配下推到数据库，避免库大时主线程逐条 json.loads。
    """
    init_db()
    conn = _connect()
    out = {"total": 0, "today": 0}
    try:
        row = conn.execute("SELECT COUNT(*) AS n FROM products").fetchone()
        out["total"] = int(row["n"] or 0)
        if today_key:
            r = conn.execute(
                "SELECT COUNT(*) AS n FROM products WHERE first_seen LIKE ?",
                (f"%{today_key}%",)).fetchone()
            out["today"] = int(r["n"] or 0)
    except Exception as e:
        swallow.note("selection_store:library_counts:909", e)
    finally:
        try:
            conn.close()
        except Exception as e:
            swallow.note("selection_store:library_counts:914", e)
    return out


def latest_rows(platform: str, limit: int = 0, country: str = "",
                rank_type: str = "", category: str = "") -> List[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        sql = "SELECT product_key, payload_json FROM products WHERE platform=?"
        params: List[Any] = [platform]
        if country:
            sql += " AND country=?"
            params.append(country)
        if rank_type:
            sql += " AND rank_type=?"
            params.append(rank_type)
        if category and category not in ("全部", "全站"):
            # 榜单行类目和详情页类目经常是“一级 / 二级”，用包含匹配避免总表 0 条。
            sql += " AND (category=? OR category LIKE ?)"
            params.extend([category, f"%{category}%"])
        sql += " ORDER BY rank ASC, last_seen DESC"
        if limit:
            sql += " LIMIT ?"
            params.append(int(limit))
        rows = []
        for r in conn.execute(sql, params):
            try:
                item = json.loads(r["payload_json"] or "{}")
            except Exception:
                item = {}
            for k in FIELDS:
                item.setdefault(k, "")
            # 商品库删除要用库里真实主键，别在界面上重新推导（国家/榜单口径可能已变）
            item["_key"] = str(r["product_key"] or "")
            rows.append(item)
        return rows
    finally:
        conn.close()


def delete_products(items: List[Tuple[str, str]]) -> int:
    """按 (platform, product_key) 从本机商品库删除，返回实际处理的条数。

    只删 products 本表；观测历史与结果台账不动，避免误删用户回填的真实数据。
    """
    init_db()
    todo = [(str(p), str(k)) for p, k in items if p and k]
    if not todo:
        return 0
    conn = _connect()
    try:
        conn.executemany(
            "DELETE FROM products WHERE platform=? AND product_key=?", todo)
        conn.commit()
        return len(todo)
    finally:
        conn.close()


def export_latest(platform: str, stamp: str = "", country: str = "",
                  rank_type: str = "", category: str = "") -> Dict[str, str]:
    rows = latest_rows(platform, country=country, rank_type=rank_type, category=category)
    stamp = stamp or time.strftime("%Y%m%d_%H%M%S")
    safe = {"fastmoss": "fastmoss", "zhenghe": "zhenghe", "feigua": "feigua"}.get(platform, "zhenghe")
    scope = "_".join(x for x in (country, rank_type, category) if x)
    suffix = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]+", "_", scope)
    csv_path = OUTPUT_DIR / f"{safe}_持续更新总表_{suffix}_{stamp}.csv" if suffix else \
        OUTPUT_DIR / f"{safe}_持续更新总表_{stamp}.csv"
    json_path = csv_path.with_suffix(".json")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: csv_cell(row.get(k, "")) for k in FIELDS})
    json_path.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"csv": str(csv_path), "json": str(json_path), "count": str(len(rows))}


def export_history(platform: str, stamp: str = "") -> str:
    init_db()
    stamp = stamp or time.strftime("%Y%m%d_%H%M%S")
    safe = {"fastmoss": "fastmoss", "zhenghe": "zhenghe", "feigua": "feigua"}.get(platform, "zhenghe")
    path = OUTPUT_DIR / f"{safe}_观测历史_{stamp}.csv"
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM observations WHERE platform=? ORDER BY observed_at ASC, id ASC",
            (platform,),
        ).fetchall()
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=HISTORY_FIELDS)
            writer.writeheader()
            for r in rows:
                try:
                    payload = json.loads(r["payload_json"] or "{}")
                except Exception:
                    payload = {}
                payload.update({
                    "run_id": r["run_id"], "商品ID": r["product_id"] or payload.get("商品ID", ""),
                    "排名": r["rank"], "榜单": r["rank_type"], "国家/地区": r["country"],
                    "类目": r["category"], "总销量": r["total_sales"],
                    "总销售额": r["total_gmv"], "近7天销量": r["sales7"],
                    "近7天销售额": r["gmv7"], "佣金比例": r["commission"],
                    "售价下限": r["price_min"], "售价上限": r["price_max"],
                    "关联达人": r["creators"], "视频数": r["videos"],
                    "采集方式": r["source"], "采集时间": r["observed_at"],
                })
                writer.writerow({k: csv_cell(payload.get(k, "")) for k in HISTORY_FIELDS})
    finally:
        conn.close()
    return str(path)


# ------------------------------------------------------------ 备份 / 恢复
BACKUP_DIR = OUTPUT_DIR / "backup"


def _db_sidecars() -> List[Path]:
    """WAL 模式下的 -wal / -shm 附属文件；恢复/复制时一并处理。"""
    return [DB_PATH.with_name(DB_PATH.stem + "-wal"),
            DB_PATH.with_name(DB_PATH.stem + "-shm")]


def backup_database(stamp: str = "") -> str:
    """把当前选品库整库复制一份到 backup 目录（含 WAL 合并）。

    恢复用文件级拷贝即可，比逐条 CSV 导入更可靠；导出 CSV/JSON 仍走 export_latest。
    返回备份文件绝对路径。
    """
    init_db()
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    # 先把 WAL 里未落盘的改动合并进主库，再拷贝，避免备份丢最近几条。
    conn = _connect()
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
    finally:
        conn.close()
    stamp = stamp or time.strftime("%Y%m%d_%H%M%S")
    target = BACKUP_DIR / f"selection_store_backup_{stamp}.db"
    if DB_PATH.exists():
        shutil.copy2(str(DB_PATH), str(target))
    else:
        # 库文件还没生成时先建空库再备份，保证备份动作有产物。
        init_db()
        shutil.copy2(str(DB_PATH), str(target))
    return str(target)


def list_backups() -> List[Dict[str, Any]]:
    """列出全部备份，按备份时间倒序（文件名时间戳 + 文件 mtime）。"""
    if not BACKUP_DIR.exists():
        return []
    items: List[Dict[str, Any]] = []
    for p in BACKUP_DIR.glob("selection_store_backup_*.db"):
        try:
            st = p.stat()
            items.append({
                "path": str(p),
                "name": p.name,
                "size": st.st_size,
                "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
            })
        except OSError:
            continue
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


def restore_database(backup_path: str) -> None:
    """从备份 db 恢复当前选品库；恢复前先自动备份现库作为安全网。"""
    src = Path(str(backup_path))
    if not src.exists():
        raise FileNotFoundError(f"备份文件不存在：{src}")
    # 覆盖前先确认备份本身是完好可读的 SQLite：文件损坏 / 被截断 / 非 db 时
    # 直接拒绝恢复，避免把坏文件拷到主库顶替掉现有数据（安全网备份也不会白做）。
    try:
        chk = sqlite3.connect(str(src))
        try:
            row = chk.execute("PRAGMA quick_check").fetchone()
        finally:
            chk.close()
        if not row or str(row[0]).strip().lower() != "ok":
            raise RuntimeError(f"备份完整性检查未通过：{row[0] if row else '空结果'}")
    except sqlite3.Error as e:
        raise RuntimeError(f"备份文件不是可用的数据库，已拒绝覆盖当前库：{e}") from e
    # 恢复前先把当前库留一份自动备份，覆盖出错还能回滚。
    try:
        backup_database(time.strftime("%Y%m%d_%H%M%S_before_restore"))
    except Exception as e:
        swallow.note("selection_store:restore_database:1105", e)
    # 关闭可能存在的 WAL 附属，避免旧 WAL 覆盖恢复进来的数据。
    conn = _connect()
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
    finally:
        conn.close()
    shutil.copy2(str(src), str(DB_PATH))
    for side in _db_sidecars():
        try:
            if side.exists():
                side.unlink()
        except OSError:
            pass


def database_size() -> int:
    """当前主库文件字节数（不含 WAL 附属），用于界面展示占用。"""
    return DB_PATH.stat().st_size if DB_PATH.exists() else 0
