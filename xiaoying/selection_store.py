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
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from .selection_data import FIELDS, OUTPUT_DIR, IMAGE_DIR, csv_cell, num, estimate_profit
from . import data_source
from . import app_log

DB_PATH = OUTPUT_DIR / "selection_store.db"

# 进程内写锁：采集线程 / 界面线程 / 调度线程并发写同一 SQLite 时，串行化提交，
# 避免两个写事务同时进入造成 busy；读路径不加锁（WAL 允许单写多读）。
_WRITE_LOCK = threading.RLock()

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
    # v4：金额权威列（整数分）与佣金基点，缺值为 NULL
    "total_gmv_cents", "gmv7_cents", "price_min_cents", "price_max_cents", "commission_bp",
)

HISTORY_FIELDS = [
    "run_id", "平台", "商品ID", "标题", "排名", "榜单", "国家/地区", "类目",
    "跟品建议", "AI分", "总销量", "总销售额", "总GMV", "近7天销量", "近7天销售额", "佣金比例",
    "售价下限", "售价上限", "运费", "关联达人", "视频数", "主图",
    "商品链接", "采集时间", "采集方式",
]


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _now_tz() -> str:
    """带时区偏移的采集时间（v4）：跨时区比对、换电脑后排序都不会错位。"""
    t = time.localtime()
    off = time.strftime("%z", t) or "+0800"
    return time.strftime("%Y-%m-%d %H:%M:%S", t) + "%s:%s" % (off[:3], off[3:])


def _num_or_none(value: Any) -> Optional[float]:
    """取数：缺值/占位/解析失败一律 None，绝不补 0。

    0 只允许来自平台真的给了 0（文本里有数字 0）。这样「没读到」和
    「真的是 0」在库里可区分，排序、均值、涨幅都不会被假 0 污染。
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace(",", "").replace("\u00a0", "").strip()
    if not text or text in ("--", "-", "—", "暂无", "无"):
        return None
    v = num(text)
    if v == 0.0 and not any(ch.isdigit() for ch in text):
        return None
    return v


def _i(value: Any) -> Optional[int]:
    v = _num_or_none(value)
    return None if v is None else int(v)


def _cents(value: Any) -> Optional[int]:
    """金额 → 整数分；缺值保持 None。"""
    v = _num_or_none(value)
    return None if v is None else int(round(v * 100))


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
    scope_hash = hashlib.sha1(scope.encode("utf-8")).hexdigest()[:12]
    if pid:
        return f"id:{pid}|{scope_hash}"
    basis = "%s|%s|%s|%s|%s" % (
        platform, row.get("标题") or "", row.get("店铺") or "",
        row.get("商品链接") or row.get("TikTok链接") or "", scope)
    return "hash:" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:24]


def _connect() -> sqlite3.Connection:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False：长生命周期连接（SelectionStore）可能在工作线程构造、
    # 在收尾线程 close；连接本身每次方法内独立使用，不跨线程共享同一语句游标。
    def _open() -> sqlite3.Connection:
        c = sqlite3.connect(str(DB_PATH), timeout=20, check_same_thread=False)
        try:
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA busy_timeout=8000")
            c.execute("PRAGMA foreign_keys=ON")
            # 库页数超过阈值时按页自动 checkpoint，避免 WAL 长期不落盘越滚越大（v3）
            c.execute("PRAGMA wal_autocheckpoint=400")
        except Exception:
            # 开库 / 设参数阶段失败的连接困在局部变量里，这里先显式关掉再重抛，避免句柄残留。
            try:
                c.close()
            except Exception:
                pass
            raise
        return c
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = _open()
        # 打开后探一次页头；坏库（截断/非 db）可能在连接阶段不报错，
        # 到首条查询才抛 DatabaseError，这里提前识别并归档重建。
        conn.execute("PRAGMA user_version").fetchone()
        return conn
    except sqlite3.Error:
        # 坏库（截断/非 db）在打开、设 WAL 或探页头时就报错：先关掉探测阶段失败的连接，
        # 再归档坏文件并建新库；_open 内部失败的连接已在其内部关闭。
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        try:
            _rebuild_corrupt_db(None)
        except Exception as e:
            swallow.note("selection_store:_connect:88", e)
        conn = None
        conn = _open()
        conn.execute("PRAGMA busy_timeout=8000")
        return conn


@contextmanager
def _write_conn() -> Iterator[sqlite3.Connection]:
    """串行化写事务：取进程内写锁 → 连接 → 提交；异常先 rollback 再关闭。

    所有「INSERT/UPDATE/DELETE + commit」的短事务写路径都走这里，保证：
    - 并发写被 RLock 串行化，不互相抢写锁；
    - 抛异常时未提交事务显式回滚，不残留持有写锁的半事务；
    - 连接无论成败都关闭。
    """
    init_db()
    conn: Optional[sqlite3.Connection] = None
    with _WRITE_LOCK:
        try:
            conn = _connect()
            yield conn
            conn.commit()
        except Exception:
            if conn is not None:
                try:
                    conn.rollback()
                except Exception as e:
                    swallow.note("selection_store:write-rollback", e)
            raise
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception as e:
                    swallow.note("selection_store:write-close", e)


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
                -- 金额权威列：整数「分」，避免浮点累加尾差（v4）。上面的 REAL 列保留兼容。
                total_gmv_cents INTEGER,
                gmv7_cents INTEGER,
                price_min_cents INTEGER,
                price_max_cents INTEGER,
                commission_bp INTEGER,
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
            -- 商品版本快照：每次字段真的有变化才写一行，供「三天前这个商品什么价」复盘（v4）
            CREATE TABLE IF NOT EXISTS product_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                platform TEXT DEFAULT '',
                product_key TEXT DEFAULT '',
                seen_at TEXT DEFAULT '',
                run_id TEXT DEFAULT '',
                payload_json TEXT DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_ph_key
                ON product_history(platform, product_key, seen_at);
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
                message TEXT DEFAULT '',
                country TEXT DEFAULT '',
                rank_type TEXT DEFAULT '',
                category TEXT DEFAULT '',
                pages TEXT DEFAULT ''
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
            CREATE TABLE IF NOT EXISTS decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT DEFAULT '',
                platform TEXT DEFAULT '',
                rank INTEGER DEFAULT 0,
                product_key TEXT DEFAULT '',
                title TEXT DEFAULT '',
                stage TEXT DEFAULT '',
                reason TEXT DEFAULT '',
                detail_json TEXT DEFAULT '{}',
                decided_at TEXT DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_decisions_run
                ON decisions(run_id, id);
            CREATE INDEX IF NOT EXISTS idx_decisions_stage
                ON decisions(platform, stage, decided_at);
            """


def _migrate_v3(conn: sqlite3.Connection) -> None:
    """v3：观测去重唯一索引 + 采集口径从 JSON 提到独立列。

    背景：observations 只增不删且无约束，同一轮重复插入不会报错，趋势图会翻倍；
    runs.params_json 里其实记了国家/榜单/类目/页数，但埋在 JSON 里没法按列统计。
    """
    # 1) 同一 run + 平台 + 商品 只留最早一条（重复行多为重试导致）
    try:
        conn.execute(
            "DELETE FROM observations WHERE rowid NOT IN ("
            "  SELECT MIN(rowid) FROM observations WHERE run_id<>'' AND product_key<>''"
            "  GROUP BY run_id, platform, product_key)"
            " AND run_id<>'' AND product_key<>''"
        )
    except sqlite3.Error as e:
        swallow.note("selection_store:_migrate_v3:dedupe", e)
    # 2) 部分唯一索引：只管有 run_id 的正式采集行，历史手工/空 run 行不受影响
    try:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_obs_run_product "
            "ON observations(run_id, platform, product_key) WHERE run_id<>''"
        )
    except sqlite3.Error as e:
        swallow.note("selection_store:_migrate_v3:index", e)
    # 3) 口径列（老库 ADD COLUMN，新库由 _SCHEMA_SQL 建）
    for col, ddl in (("country", "TEXT DEFAULT ''"), ("rank_type", "TEXT DEFAULT ''"),
                     ("category", "TEXT DEFAULT ''"), ("pages", "TEXT DEFAULT ''")):
        try:
            conn.execute("ALTER TABLE runs ADD COLUMN %s %s" % (col, ddl))
        except sqlite3.Error:
            pass  # 已存在
    conn.execute("PRAGMA user_version=3")


def _migrate_v4(conn: sqlite3.Connection) -> None:
    """v4：金额改整数分 + 商品版本快照表。

    - 新增 *_cents / commission_bp 列，并从旧 REAL 值一次性换算（四舍五入到分）。
    - 建 product_history：每次字段真变化才追加一行，替掉「只保留上一版」的限制。
    - 数值列的「缺值」从此写 NULL，不再写 0（0 只代表平台确实给了 0）。
    """
    cents_cols = (("total_gmv_cents", "total_gmv"), ("gmv7_cents", "gmv7"),
                  ("price_min_cents", "price_min"), ("price_max_cents", "price_max"))
    for col, _src in cents_cols:
        try:
            conn.execute("ALTER TABLE products ADD COLUMN %s INTEGER" % col)
        except sqlite3.Error:
            pass
    try:
        conn.execute("ALTER TABLE products ADD COLUMN commission_bp INTEGER")
    except sqlite3.Error:
        pass
    # 旧数据换算：一次性把 REAL 金额落到分
    for col, src in cents_cols:
        try:
            conn.execute(
                "UPDATE products SET %s = CAST(ROUND(%s * 100) AS INTEGER) "
                "WHERE %s IS NULL AND %s IS NOT NULL" % (col, src, col, src))
        except sqlite3.Error as e:
            swallow.note("selection_store:_migrate_v4:%s" % col, e)
    try:
        conn.execute(
            "UPDATE products SET commission_bp = CAST(ROUND(commission * 100) AS INTEGER) "
            "WHERE commission_bp IS NULL AND commission IS NOT NULL")
    except sqlite3.Error as e:
        swallow.note("selection_store:_migrate_v4:commission_bp", e)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS product_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT DEFAULT '',
            product_key TEXT DEFAULT '',
            seen_at TEXT DEFAULT '',
            run_id TEXT DEFAULT '',
            payload_json TEXT DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS idx_ph_key
            ON product_history(platform, product_key, seen_at);
    """)
    conn.execute("PRAGMA user_version=4")


def _migrate_v5(conn: sqlite3.Connection) -> None:
    """v5：详情页要用的两张长表 —— 趋势序列、商品评论。

    为什么不塞进 products.payload_json：
    - 趋势是按天的几十上百个点，塞进每行 payload 会让 latest_rows() 每次多读几百 KB；
    - 评论动辄上百条，且要按好评/差评筛选统计，放 JSON 里没法建索引。

    趋势用长表 (metric, day, value) 而不是宽表，是因为郑和的指标会变：
    今天给销量+销售额，明天可能加曝光和转化率，加指标不用改表结构。
    """
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS product_trends (
            platform TEXT DEFAULT '',
            product_key TEXT DEFAULT '',
            metric TEXT DEFAULT '',
            day TEXT DEFAULT '',
            value REAL,
            fetched_at TEXT DEFAULT '',
            PRIMARY KEY (platform, product_key, metric, day)
        );
        CREATE INDEX IF NOT EXISTS idx_pt_key ON product_trends(platform, product_key);

        CREATE TABLE IF NOT EXISTS product_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT DEFAULT '',
            product_key TEXT DEFAULT '',
            review_id TEXT DEFAULT '',
            rating REAL,
            sku TEXT DEFAULT '',
            body TEXT DEFAULT '',
            country TEXT DEFAULT '',
            created_at TEXT DEFAULT '',
            fetched_at TEXT DEFAULT '',
            sentiment TEXT DEFAULT ''
        );
        CREATE UNIQUE INDEX IF NOT EXISTS uq_review
            ON product_reviews(platform, product_key, review_id);
        CREATE INDEX IF NOT EXISTS idx_pr_key
            ON product_reviews(platform, product_key, sentiment);
    """)
    conn.execute("PRAGMA user_version=5")


def get_product(platform: str, product_key_: str) -> Dict[str, Any]:
    """按 key 取单条商品的完整 payload（详情页用）。找不到返回空 dict。"""
    if not product_key_:
        return {}
    init_db()
    conn = _connect()
    try:
        row = conn.execute("SELECT payload_json FROM products WHERE platform=? AND product_key=?",
                           (platform, product_key_)).fetchone()
        if not row:
            return {}
        try:
            payload = json.loads(row[0] or "{}")
        except Exception:
            payload = {}
        payload["_key"] = product_key_
        payload["_platform_key"] = platform
        return payload
    finally:
        conn.close()


def merge_payload(platform: str, product_key_: str, fields: Dict[str, Any]) -> bool:
    """按 key 把字段并进 payload_json，返回是否有这一行。

    按需抓详情用：不进 upsert，因为 upsert 要重新算 key（需要国家/榜单），
    而调用方手上只有一个 key；也不该因为「补详情」把采集次数 +1。
    """
    if not product_key_ or not fields:
        return False
    with _write_conn() as conn:
        cur = conn.execute("SELECT payload_json FROM products WHERE platform=? AND product_key=?",
                           (platform, product_key_))
        row = cur.fetchone()
        if not row:
            return False
        try:
            payload = json.loads(row[0] or "{}")
        except Exception:
            payload = {}
        for k, v in fields.items():
            if k == "__清除":
                # 这一轮校验判定不可信的字段，要真从 payload 里删掉；
                # 光靠「不传新值」清不掉上一次留下的旧数（会一直显示错的旧值）。
                for dead in (v or []):
                    payload.pop(str(dead), None)
                continue
            if _blank(v):
                continue
            payload[k] = v
        payload["最近详情时间"] = _now()
        conn.execute("UPDATE products SET payload_json=? WHERE platform=? AND product_key=?",
                     (json.dumps(payload, ensure_ascii=False), platform, product_key_))
        return True


def save_trends(platform: str, product_key: str, series: Dict[str, Any]) -> int:
    """写趋势序列。series 形如 {"sales": [["2026-11-08", 1234.0], ...]}。

    同一商品同一指标整段替换：郑和每次给的是完整区间，留着旧点会和新点打架。
    """
    if not product_key or not isinstance(series, dict):
        return 0
    now = _now()
    n = 0
    with _write_conn() as conn:
        for metric, points in series.items():
            if not isinstance(points, (list, tuple)):
                continue
            conn.execute("DELETE FROM product_trends WHERE platform=? AND product_key=? AND metric=?",
                         (platform, product_key, str(metric)))
            rows = []
            for p in points:
                try:
                    day, value = str(p[0])[:10], float(p[1])
                except (TypeError, ValueError, IndexError):
                    continue
                if not day or day[:2] != "20":
                    continue
                rows.append((platform, product_key, str(metric), day, value, now))
            if rows:
                conn.executemany(
                    "INSERT OR REPLACE INTO product_trends"
                    "(platform, product_key, metric, day, value, fetched_at)"
                    " VALUES(?,?,?,?,?,?)", rows)
                n += len(rows)
    return n


def load_trends(platform: str, product_key: str) -> Dict[str, List[List[Any]]]:
    """读趋势序列，按 metric 分组、按天升序。没有就返回空 dict，不造点。"""
    out: Dict[str, List[List[Any]]] = {}
    if not product_key:
        return out
    init_db()
    conn = _connect()
    try:
        for metric, day, value in conn.execute(
                "SELECT metric, day, value FROM product_trends"
                " WHERE platform=? AND product_key=? ORDER BY day",
                (platform, product_key)):
            out.setdefault(str(metric), []).append([day, value])
    finally:
        conn.close()
    return out


def load_trends_many(pairs: List[Tuple[str, str]]) -> Dict[Tuple[str, str], Dict[str, List[List[Any]]]]:
    """一次连接批量读多件商品的趋势，别再一行开一次库（切页会卡几百毫秒）。

    pairs 传 [(platform, product_key), ...]，返回 {(platform, product_key): {metric: [[day, value], ...]}}。
    查不到的 key 不会出现在结果里，调用方按空处理即可。
    """
    out: Dict[Tuple[str, str], Dict[str, List[List[Any]]]] = {}
    keys = [(str(p or ""), str(k or "")) for p, k in (pairs or []) if k]
    if not keys:
        return out
    init_db()
    conn = _connect()
    try:
        seen = set(keys)
        # SQLite 变量上限 999：每次最多带 400 组（800 个参数）查询，分批走
        for i in range(0, len(seen), 400):
            chunk = list(seen)[i:i + 400]
            where = " OR ".join(["(platform=? AND product_key=?)"] * len(chunk))
            args: List[Any] = []
            for p, k in chunk:
                args.extend([p, k])
            for plat, pkey, metric, day, value in conn.execute(
                    "SELECT platform, product_key, metric, day, value FROM product_trends"
                    " WHERE " + where + " ORDER BY product_key, day", args):
                out.setdefault((str(plat), str(pkey)), {}).setdefault(str(metric), []).append([day, value])
    finally:
        conn.close()
    return out


def save_reviews(platform: str, product_key: str, rows: List[Dict[str, Any]]) -> int:
    """写评论。按 review_id 去重覆盖，重复抓不会翻倍。"""
    if not product_key or not rows:
        return 0
    now = _now()
    n = 0
    with _write_conn() as conn:
        for r in rows:
            rid = str(r.get("review_id") or "").strip()
            body = str(r.get("body") or "").strip()
            if not rid or not body:
                continue
            conn.execute(
                "INSERT INTO product_reviews"
                "(platform, product_key, review_id, rating, sku, body, country,"
                " created_at, fetched_at, sentiment) VALUES(?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(platform, product_key, review_id) DO UPDATE SET"
                " rating=excluded.rating, sku=excluded.sku, body=excluded.body,"
                " country=excluded.country, created_at=excluded.created_at,"
                " fetched_at=excluded.fetched_at, sentiment=excluded.sentiment",
                (platform, product_key, rid, r.get("rating"), str(r.get("sku") or ""),
                 body, str(r.get("country") or ""), str(r.get("created_at") or ""),
                 now, str(r.get("sentiment") or "")))
            n += 1
    return n


def load_reviews(platform: str, product_key: str, sentiment: str = "",
                 limit: int = 500) -> List[Dict[str, Any]]:
    """读评论；sentiment 给 good/bad 就只取那类，空则全取。"""
    if not product_key:
        return []
    init_db()
    sql = ("SELECT review_id, rating, sku, body, country, created_at, sentiment"
           " FROM product_reviews WHERE platform=? AND product_key=?")
    args: List[Any] = [platform, product_key]
    if sentiment:
        sql += " AND sentiment=?"
        args.append(sentiment)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(max(1, int(limit)))
    conn = _connect()
    try:
        cur = conn.execute(sql, args)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def count_products(platform: str = "") -> int:
    """商品库现有条数。删除前的「是不是整库」判断要用它。"""
    init_db()
    conn = _connect()
    try:
        if platform:
            return int(conn.execute("SELECT COUNT(*) FROM products WHERE platform=?",
                                    (platform,)).fetchone()[0] or 0)
        return int(conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] or 0)
    finally:
        conn.close()


def health_check(limit_errors: int = 1) -> Dict[str, Any]:
    """库自检：完整性 + 三张主表行数 + 最近一次采集时间 + 文件大小。

    只读、不抛异常；返回给启动流程和设置页展示，避免「库悄悄坏了但界面照常」。
    """
    out: Dict[str, Any] = {"ok": False, "quick_check": "", "products": 0,
                           "observations": 0, "last_run": "", "size_mb": 0.0, "error": ""}
    try:
        if DB_PATH.exists():
            out["size_mb"] = round(DB_PATH.stat().st_size / 1048576.0, 2)
        init_db()
        conn = _connect()
        try:
            row = conn.execute("PRAGMA quick_check(%d)" % max(1, int(limit_errors))).fetchone()
            out["quick_check"] = str(row[0]) if row else ""
            out["ok"] = out["quick_check"].strip().lower() == "ok"
            out["products"] = int(conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] or 0)
            out["observations"] = int(conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] or 0)
            r = conn.execute("SELECT started_at FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
            out["last_run"] = str(r[0] or "") if r else ""
        finally:
            conn.close()
    except Exception as e:
        out["error"] = "%s: %s" % (type(e).__name__, e)
        swallow.note("selection_store:health_check", e)
    return out


def _backup_before_migrate(conn: sqlite3.Connection, version: int) -> None:
    """结构升级前先把整库留档。

    迁移脚本出错会被下面的 except 吞掉、库停在半升级状态；有这份留档，
    用户至少能回到升级前那一版，不至于把已有商品全部丢掉。
    用 SQLite 在线备份接口，WAL 里的改动一起带走，不是裸拷文件。
    只保留最近 3 份，避免占盘。
    """
    try:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        path = BACKUP_DIR / ("selection_store_pre_v%d_%s.db" % (version, stamp))
        dst = sqlite3.connect(str(path))
        try:
            conn.backup(dst)
            dst.commit()
        finally:
            dst.close()
        for old in sorted(BACKUP_DIR.glob("selection_store_pre_v*.db"))[:-3]:
            try:
                old.unlink()
            except OSError as e:
                swallow.note("selection_store:_backup_before_migrate:prune", e)
    except Exception as e:
        # 备份失败不拦启动：迁移本身还是照旧跑。
        swallow.note("selection_store:_backup_before_migrate", e)


def init_db() -> None:
    global _DB_INIT_DONE
    if _DB_INIT_DONE == str(DB_PATH):
        return
    conn = _connect()
    try:
        conn.executescript(_SCHEMA_SQL)
        try:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
            if version < 7 and version > 0:
                # 老库要升结构：先留一份原样库，迁移写坏了还能退回。
                _backup_before_migrate(conn, version)
            if version < 1:
                _merge_legacy_duplicates(conn)
                conn.execute("PRAGMA user_version=1")
            if version < 2:
                conn.execute("PRAGMA user_version=2")
            if version < 3:
                _migrate_v3(conn)
            if version < 4:
                _migrate_v4(conn)
            if version < 5:
                _migrate_v5(conn)
            if version < 6:
                _migrate_v6(conn)
            if version < 7:
                _migrate_v7(conn)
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
            "params_json,total,done,new_count,update_count,message,country,rank_type,category,pages) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(run_id), str(platform), _now(), "", "running",
             str(params.get("mode") or ""), json.dumps(params, ensure_ascii=False),
             int(total or 0), 0, 0, 0, "",
             # 口径落到列上，方便按国家/榜单统计历史批次（v3）
             str(params.get("country") or ""), str(params.get("rank_type") or ""),
             str(params.get("category") or ""), str(params.get("pages") or "")),
        )
        conn.commit()
    finally:
        conn.close()


def record_run_progress(run_id: str, done: int, total: int) -> None:
    """每采到一条刷新一次进度；断点续跑也读这里。

    这一路只是"显示用的进度"，绝不能拖住界面：连接超时压到 1.5s、最多重试 3 次，
    仍写不进去（采集线程正好在写同一张表）就放弃这一次，下一条进度再补。
    以前这里等满 8s 才抛 database is locked，等于把主线程按在库里。
    """
    if not str(run_id or "").strip():
        return
    init_db()
    last = None
    for attempt in range(3):
        conn = None
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=1.5)
            conn.execute("PRAGMA busy_timeout=1500")
            conn.execute(
                "UPDATE runs SET done=?, total=?, status='running' WHERE run_id=?",
                (int(done or 0), int(total or 0), str(run_id)),
            )
            conn.commit()
            return
        except sqlite3.OperationalError as exc:
            last = exc
            if "locked" not in str(exc).lower():
                break
            time.sleep(0.08 * (attempt + 1))
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error as exc:
                    last = last or exc
    if last is not None:
        # 进度只是显示用的，丢一帧不影响结果（终态由 record_run_finish 兜底）；
        # 这里只记一行应用日志，不进"异常账本"，免得收尾摘要误报「数据可能不全」。
        app_log.info("selection-progress", "进度落库跳过一次：%s" % str(last)[:80])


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


def last_unfinished_run(platform: str, country: str = "", rank_type: str = "",
                        category: str = "") -> Optional[Dict[str, Any]]:
    """找同口径最近一次没跑完的运行，给断点续采用。

    只认 running / stopped / error 三种状态；正常结束（done）的不算。
    口径（平台+国家+榜单+类目）必须完全一致，否则续采会把别的榜当成自己的进度。
    """
    init_db()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT run_id,done,total,status,started_at,country,rank_type,category "
            "FROM runs WHERE platform=? AND status IN ('running','stopped','error') "
            "AND COALESCE(country,'')=? AND COALESCE(rank_type,'')=? AND COALESCE(category,'')=? "
            "AND done>0 ORDER BY started_at DESC LIMIT 1",
            (str(platform), str(country or ""), str(rank_type or ""), str(category or "")),
        ).fetchall()
    except Exception as e:
        swallow.note("selection_store:last_unfinished_run", e)
        return None
    finally:
        conn.close()
    if not rows:
        return None
    r = rows[0]
    return {"run_id": r["run_id"], "done": int(r["done"] or 0), "total": int(r["total"] or 0),
            "status": r["status"], "started_at": r["started_at"],
            "country": r["country"], "rank_type": r["rank_type"], "category": r["category"]}


# 决策留痕的阶段名（写库用，界面不依赖这些字符串的具体值）
DECISION_STAGES = ("净利率", "店铺适配", "佣金门槛", "重复", "失败", "售价缺失", "缺字段")


def record_decisions_bulk(run_id: str, platform: str,
                          items: List[Dict[str, Any]]) -> int:
    """一次性把「本轮所有跳过/判定原因」写进 decisions 表，返回写入条数。

    之前跳过第 37 名只在界面日志里留一行，第二天查不到、也没法统计。
    这里用 executemany 批量写，几百条也只是一次事务。
    """
    if not items:
        return 0
    try:
        with _write_conn() as conn:
            now = _now()
            rows = [(
                str(run_id), str(platform), int(it.get("rank") or 0),
                str(it.get("product_key") or ""), str(it.get("title") or ""),
                str(it.get("stage") or ""), str(it.get("reason") or "")[:500],
                json.dumps(it.get("detail") or {}, ensure_ascii=False), now,
            ) for it in items]
            conn.executemany(
                "INSERT INTO decisions(run_id,platform,rank,product_key,title,stage,reason,"
                "detail_json,decided_at) VALUES(?,?,?,?,?,?,?,?,?)", rows)
            return len(rows)
    except Exception as e:
        swallow.note("selection_store:record_decisions_bulk", e)
        return 0


def list_decisions(run_id: str = "", platform: str = "", limit: int = 500) -> List[Dict[str, Any]]:
    """查决策记录：按 run 查「这一轮为什么跳过这些」，或按平台看最近都因为什么被跳过。"""
    out: List[Dict[str, Any]] = []
    try:
        init_db()
        conn = _connect()
        try:
            sql = "SELECT * FROM decisions WHERE 1=1"
            args: List[Any] = []
            if run_id:
                sql += " AND run_id=?"
                args.append(str(run_id))
            if platform:
                sql += " AND platform=?"
                args.append(str(platform))
            sql += " ORDER BY id DESC LIMIT ?"
            args.append(max(1, int(limit)))
            for row in conn.execute(sql, args):
                d = dict(row)
                try:
                    d["detail"] = json.loads(d.get("detail_json") or "{}")
                except Exception:
                    d["detail"] = {}
                out.append(d)
        finally:
            conn.close()
    except Exception as e:
        swallow.note("selection_store:list_decisions", e)
    return out


def decision_stats(run_id: str = "") -> Dict[str, int]:
    """按阶段汇总跳过原因，给收尾摘要用（例如 净利率 12、重复 3）。"""
    stats: Dict[str, int] = {}
    for d in list_decisions(run_id=run_id, limit=5000):
        stage = str(d.get("stage") or "其它")
        stats[stage] = stats.get(stage, 0) + 1
    return stats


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


_PRUNE_STAMP: Optional[str] = None


def auto_prune(keep_days: int = 180) -> Dict[str, int]:
    """启动时自动清一次过期过程数据（观测/运行历史），每进程每天最多一次。

    商品库、跟品清单、回填结果不动；keep_days 由调用方从配置传入。
    """
    global _PRUNE_STAMP
    today = time.strftime("%Y-%m-%d")
    if _PRUNE_STAMP == today:
        return {"observations": 0, "runs": 0}
    try:
        out = prune_old(keep_days)
        _PRUNE_STAMP = today
        if out.get("observations") or out.get("runs"):
            swallow.note("selection_store:auto_prune:keep_days=%s" % keep_days,
                         RuntimeError("清理观测 %s 行 / 运行 %s 行"
                                      % (out.get("observations"), out.get("runs"))))
        return out
    except Exception as e:
        swallow.note("selection_store:auto_prune", e)
        return {"observations": 0, "runs": 0}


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
        self._dirty = False

    def close(self) -> None:
        try:
            self.conn.commit()
        finally:
            self.conn.close()

    def upsert(self, row: Dict[str, Any], commit: bool = True) -> Dict[str, Any]:
        """写入/更新一个商品，返回带“上次值/增量/更新状态”的行。

        commit=False 时把提交权交给调用方（批量采完一次提交），用于把
        「每行一次 fsync」降成「每 N 行一次」；调用方必须保证最终 commit()。
        """
        new = dict(row)
        key = product_key(self.platform, new)
        now = _now()
        # 出处闸门只做标注、不拦截：缺平台/商品ID/采集时间的行照旧写，
        # 但要留一句「出处缺:xxx」，免得以后有人把这条数字当硬数据用。
        gap = data_source.provenance_gap({**new, "平台": new.get("平台") or self.platform,
                                          "采集时间": now})
        if gap:
            blocked = False
            why = ""
            if data_source.strict_gate():
                blocked, why = data_source.should_block(new)
            if blocked:
                app_log.warn("selection-store", "严格模式拦下无出处行：%s" % why)
                return {"平台": new.get("平台") or self.platform, "商品ID": "",
                        "标题": new.get("标题") or "", "采集时间": now,
                        "数据校验": why, "更新状态": "跳过"}
            new["数据校验"] = data_source.stamp_provenance(new, gap)
            app_log.warn("selection-store", "写入缺出处的行：%s（榜单=%s）"
                         % ("/".join(gap), new.get("榜单") or "-"))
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

        old_rank = _i(old["rank"]) if old else None
        old_total = _i(old["total_sales"]) if old else None
        old_gmv = _cents(old["total_gmv"]) if old else None      # 旧库是 REAL，换算成分
        old_sales7 = _i(old["sales7"]) if old else None
        old_gmv7 = _cents(old["gmv7"]) if old else None
        old_price_min = _cents(old["price_min"]) if old else None
        old_price_max = _cents(old["price_max"]) if old else None
        rank = _i(merged.get("排名"))
        total_sales = _i(merged.get("总销量"))
        total_gmv = _cents(merged.get("总销售额"))
        sales7 = _i(merged.get("近7天销量"))
        gmv7 = _cents(merged.get("近7天销售额"))
        price_min = _cents(merged.get("售价下限"))
        price_max = _cents(merged.get("售价上限"))
        commission_bp = _cents(merged.get("佣金比例"))
        creators = _i(merged.get("关联达人"))
        videos = _i(merged.get("视频数"))

        def _delta(now_v, old_v):
            """两边都有真值才算增量；任一缺值就留空，不拿 0 顶。"""
            return (now_v - old_v) if (now_v is not None and old_v is not None) else ""

        merged["上次排名"] = old_rank if old_rank is not None else ""
        merged["排名变化"] = _delta(old_rank, rank) if (old and rank is not None) else ""
        merged["上次总销量"] = old_total if old_total is not None else ""
        merged["总销量增量"] = _delta(total_sales, old_total)
        merged["上次总销售额"] = (old_gmv / 100.0) if old_gmv is not None else ""
        merged["总销售额增量"] = (round((total_gmv - old_gmv) / 100.0, 2)
                                 if (total_gmv is not None and old_gmv is not None) else "")
        merged["上次近7天销量"] = old_sales7 if old_sales7 is not None else ""
        merged["近7天销量增量"] = _delta(sales7, old_sales7)
        merged["上次近7天销售额"] = (old_gmv7 / 100.0) if old_gmv7 is not None else ""
        merged["近7天销售额增量"] = (round((gmv7 - old_gmv7) / 100.0, 2)
                                    if (gmv7 is not None and old_gmv7 is not None) else "")
        merged["上次售价下限"] = (old_price_min / 100.0) if old_price_min is not None else ""
        merged["上次售价上限"] = (old_price_max / 100.0) if old_price_max is not None else ""
        if old_price_min is not None and price_min is not None:
            merged["售价变化"] = round((price_min - old_price_min) / 100.0, 2)
        else:
            merged["售价变化"] = ""

        payload = json.dumps(merged, ensure_ascii=False)
        values = (
            self.platform, key, merged.get("商品ID") or "", merged.get("标题") or "",
            merged.get("店铺") or "", merged.get("类目") or "", merged.get("国家/地区") or "",
            merged.get("榜单") or "", rank, total_sales,
            (total_gmv / 100.0) if total_gmv is not None else None, sales7,
            (gmv7 / 100.0) if gmv7 is not None else None,
            (price_min / 100.0) if price_min is not None else None,
            (price_max / 100.0) if price_max is not None else None,
            (commission_bp / 100.0) if commission_bp is not None else None,
            creators, videos, merged.get("主图") or "",
            merged.get("商品链接") or "", merged.get("采集方式") or "",
            merged["首次采集时间"], now, int(merged["采集次数"]),
            old_rank, old_total,
            (old_gmv / 100.0) if old_gmv is not None else None, old_sales7,
            (old_gmv7 / 100.0) if old_gmv7 is not None else None, payload,
            total_gmv, gmv7, price_min, price_max, commission_bp,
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
            "prev_gmv7=excluded.prev_gmv7, payload_json=excluded.payload_json, "
            "total_gmv_cents=excluded.total_gmv_cents, gmv7_cents=excluded.gmv7_cents, "
            "price_min_cents=excluded.price_min_cents, price_max_cents=excluded.price_max_cents, "
            "commission_bp=excluded.commission_bp"
        ) % (", ".join(_PRODUCT_COLUMNS), ", ".join("?" for _ in _PRODUCT_COLUMNS))
        self.conn.execute(sql, values)
        # 版本快照：只有字段真的变了才追加，避免每轮都给同一个商品灌一行。
        # 采集时间/次数这类元信息每次都会变，比对前先剔掉。
        _volatile = ("采集时间", "最近采集时间", "采集次数", "更新状态", "售价变化", "排名变化")

        def _sig(d):
            """只比对采集到的原始字段；派生列（上次X/增量）随库状态变化，不算变动。"""
            return {k: v for k, v in d.items()
                    if k not in _volatile and not k.startswith("上次")
                    and not k.endswith("增量")}

        sig_new = _sig(merged)
        sig_old = _sig(old_payload)
        if old is None or json.dumps(sig_old, ensure_ascii=False, sort_keys=True) != \
                json.dumps(sig_new, ensure_ascii=False, sort_keys=True):
            self.conn.execute(
                "INSERT INTO product_history(platform, product_key, seen_at, run_id, payload_json) "
                "VALUES(?,?,?,?,?)",
                (self.platform, key, _now_tz(), self.run_id, payload),
            )
        self.conn.execute(
            """INSERT INTO observations
               (run_id, platform, product_key, product_id, observed_at, rank, rank_type,
                country, category, total_sales, total_gmv, sales7, gmv7, price_min,
                price_max, commission, creators, videos, source, payload_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(run_id, platform, product_key) WHERE run_id<>'' DO UPDATE SET
                 product_id=excluded.product_id, observed_at=excluded.observed_at,
                 rank=COALESCE(excluded.rank, observations.rank),
                 rank_type=excluded.rank_type, country=excluded.country,
                 category=excluded.category,
                 total_sales=COALESCE(excluded.total_sales, observations.total_sales),
                 total_gmv=COALESCE(excluded.total_gmv, observations.total_gmv),
                 sales7=COALESCE(excluded.sales7, observations.sales7),
                 gmv7=COALESCE(excluded.gmv7, observations.gmv7),
                 price_min=COALESCE(excluded.price_min, observations.price_min),
                 price_max=COALESCE(excluded.price_max, observations.price_max),
                 commission=COALESCE(excluded.commission, observations.commission),
                 creators=COALESCE(excluded.creators, observations.creators),
                 videos=COALESCE(excluded.videos, observations.videos),
                 source=excluded.source, payload_json=excluded.payload_json""",
            (self.run_id, self.platform, key, merged.get("商品ID") or "", _now_tz(), rank,
             merged.get("榜单") or "", merged.get("国家/地区") or "", merged.get("类目") or "",
             total_sales, (total_gmv / 100.0) if total_gmv is not None else None, sales7,
             (gmv7 / 100.0) if gmv7 is not None else None,
             (price_min / 100.0) if price_min is not None else None,
             (price_max / 100.0) if price_max is not None else None,
             (commission_bp / 100.0) if commission_bp is not None else None,
             creators, videos, merged.get("采集方式") or "", payload),
        )
        if commit:
            self.conn.commit()
        else:
            self._dirty = True
        for k in FIELDS:
            merged.setdefault(k, "")
        return merged

    def commit(self) -> None:
        """把 commit=False 期间攒下的写入一次落盘。"""
        try:
            self.conn.commit()
            self._dirty = False
        except Exception as e:
            swallow.note("selection_store:1280", e, level=swallow.MANUAL)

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


def set_purchase_price(platform: str, key: str, price: float, source: str = "1688手动录入",
                       note: str = "") -> Dict[str, Any]:
    """人工从 1688 拿到真实采购价后回填。

    为什么单独一个入口：链条到你手动以图搜款就结束，采购价只有你能给。
    这个价一进库，利润页的「估算单件净利」才算真账；在此之前它一直是估的。
    只改 payload_json 里的采购价三个字段，不动销量/佣金等平台数据。
    """
    init_db()
    out: Dict[str, Any] = {"ok": False, "reason": "", "商品ID": "", "标题": "",
                           "1688采购价": None, "采购价来源": ""}
    try:
        value = float(price)
    except (TypeError, ValueError):
        out["reason"] = "价格不是数字：%s" % price
        return out
    if value <= 0:
        out["reason"] = "价格必须大于 0"
        return out
    want = str(key or "").strip()
    if not want:
        out["reason"] = "没有给商品ID或商品键"
        return out
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM products WHERE platform=? AND (product_id=? OR product_key=?) "
            "ORDER BY last_seen DESC LIMIT 1", (platform, want, want)).fetchone()
        if row is None:
            out["reason"] = "本机库里没有这个商品（平台=%s，ID=%s）" % (platform, want)
            return out
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except Exception:
            payload = {}
        label = "%s%s" % (source, ("｜" + note) if note else "")
        payload["1688采购价"] = round(value, 2)
        payload["采购价来源"] = label
        payload["采购价录入时间"] = _now()
        # 采购价一改，利润必须当场重算：不然刷新页面看到的还是按成本率假设估的旧值，
        # 等于你把真价填了、界面还在用假的。
        recomputed = estimate_profit(payload)
        for key in ("估算单件净利", "估算净利率", "利润口径", "可估算"):
            if key in recomputed:
                payload[key] = recomputed[key]
        conn.execute("UPDATE products SET payload_json=? WHERE platform=? AND product_key=?",
                     (json.dumps(payload, ensure_ascii=False), platform, row["product_key"]))
        conn.commit()
        out.update({"ok": True, "商品ID": str(row["product_id"] or ""),
                    "标题": str(row["title"] or ""), "1688采购价": round(value, 2),
                    "采购价来源": label})
        return out
    except Exception as exc:
        out["reason"] = "%s: %s" % (type(exc).__name__, exc)
        app_log.warn("selection-store", "回填采购价失败：%s" % out["reason"])
        return out
    finally:
        conn.close()


def _migrate_v6(conn: sqlite3.Connection) -> None:
    """v6：商品删除进回收站。

    起因是真实事故：商品库里 26 条被一次「删除选中」清空，而 products 删了
    就没有第二份完整行（history 只有发生过字段变化的那些），恢复要翻导出文件。
    以后删除先归档整行 payload，后悔了能一键放回去。
    """
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS deleted_products (
            platform TEXT DEFAULT '',
            product_key TEXT DEFAULT '',
            payload_json TEXT DEFAULT '{}',
            deleted_at TEXT DEFAULT '',
            PRIMARY KEY (platform, product_key)
        );
    """)
    conn.execute("PRAGMA user_version=6")


def _migrate_v7(conn: sqlite3.Connection) -> None:
    """v7：选品运营标签与三张新表。

    - products 冗余列：收藏 / 置顶 / 黑名单 / 生命周期 / 风险标签 / 分组标签 /
      评论情感 / 流量结构。冗余列只用于筛选排序，业务字段仍以 payload_json 为准。
    - competitors：竞品店铺追踪，snapshot_json 存每期快照。
    - policies：各平台新政策 / 新费用，每日定时抓取去重入库。
    - festivals：大促与节日备货日历（内置基线 + 联网补充）。
    """
    flag_cols = (("is_favorite", "INTEGER DEFAULT 0"),
                 ("is_pinned", "INTEGER DEFAULT 0"),
                 ("is_blocked", "INTEGER DEFAULT 0"))
    for col, ddl in flag_cols:
        try:
            conn.execute("ALTER TABLE products ADD COLUMN %s %s" % (col, ddl))
        except sqlite3.Error as e:
            swallow.note("selection_store.v7_flag_col", e)
    text_cols = ("lifecycle", "risk_tags", "group_tags", "sentiment", "traffic")
    for col in text_cols:
        try:
            conn.execute("ALTER TABLE products ADD COLUMN %s TEXT DEFAULT ''" % col)
        except sqlite3.Error as e:
            swallow.note("selection_store.v7_text_col", e)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS competitors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT DEFAULT '',
            shop TEXT DEFAULT '',
            country TEXT DEFAULT '',
            url TEXT DEFAULT '',
            note TEXT DEFAULT '',
            active INTEGER DEFAULT 1,
            added_at TEXT DEFAULT '',
            updated_at TEXT DEFAULT '',
            snapshot_json TEXT DEFAULT '{}',
            UNIQUE(platform, shop, country)
        );
        CREATE TABLE IF NOT EXISTS competitor_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            competitor_id INTEGER DEFAULT 0,
            captured_at TEXT DEFAULT '',
            snapshot_json TEXT DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS idx_cs_comp
            ON competitor_snapshots(competitor_id, captured_at);
        CREATE TABLE IF NOT EXISTS policies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT DEFAULT '',
            market TEXT DEFAULT '',
            title TEXT DEFAULT '',
            category TEXT DEFAULT '',
            url TEXT DEFAULT '',
            summary TEXT DEFAULT '',
            body TEXT DEFAULT '',
            source TEXT DEFAULT '',
            published_at TEXT DEFAULT '',
            fetched_at TEXT DEFAULT '',
            read INTEGER DEFAULT 0,
            dedupe TEXT DEFAULT '',
            UNIQUE(dedupe)
        );
        CREATE INDEX IF NOT EXISTS idx_policies_platform
            ON policies(platform, fetched_at);
        CREATE TABLE IF NOT EXISTS festivals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT DEFAULT '',
            market TEXT DEFAULT '',
            country TEXT DEFAULT '',
            start_date TEXT DEFAULT '',
            end_date TEXT DEFAULT '',
            type TEXT DEFAULT '',
            note TEXT DEFAULT '',
            source TEXT DEFAULT '',
            fetched_at TEXT DEFAULT '',
            UNIQUE(name, country, start_date)
        );
        CREATE INDEX IF NOT EXISTS idx_festivals_date
            ON festivals(country, start_date);
    """)
    conn.execute("PRAGMA user_version=7")


def _payload_image(payload_json: str) -> str:
    """从记录 payload_json 取主图本地路径；取不到返回空串。"""
    try:
        d = json.loads(payload_json or "{}")
    except Exception:
        return ""
    if not isinstance(d, dict):
        return ""
    return str(d.get("主图") or d.get("image") or "")


def _image_local_path(raw: Any) -> Optional[Path]:
    """把记录里的图片字段解析成 IMAGE_DIR 内的本地文件 Path。

    http/https/data/虚拟域名之外的本地路径才认；越出图片目录的一律拒绝，
    避免删库时误删别的产物。URL 在线图不落盘，返回 None。
    """
    s = str(raw or "").strip()
    if not s:
        return None
    low = s.lower()
    if low.startswith(("http://", "https://", "data:", "//")):
        return None
    if "xiaoying.img" in low:
        name = s.replace("\\", "/").rstrip("/").split("/")[-1]
        if not name:
            return None
        cand = IMAGE_DIR / name
        return cand if cand.exists() else None
    p = Path(s)
    if not p.is_absolute():
        p = IMAGE_DIR / s
    try:
        p = p.resolve()
        base = IMAGE_DIR.resolve()
    except Exception:
        return None
    if p == base or base in p.parents:
        return p
    return None


def _referenced_image_paths(conn: sqlite3.Connection, include_trash: bool = False) -> set:
    """收集 products（可选回收站 deleted_products）记录正在引用的本地图片路径。"""
    used: set = set()
    tables = ["products"] + (["deleted_products"] if include_trash else [])
    for table in tables:
        try:
            rows = conn.execute(f"SELECT image, payload_json FROM {table}").fetchall()
        except Exception:
            continue
        for image, payload in rows:
            for raw in (image, _payload_image(payload or "")):
                p = _image_local_path(raw)
                if p is not None:
                    used.add(str(p))
    return used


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
        now = _now()
        done: List[Tuple[str, str]] = []
        to_unlink: set = set()
        for p, k in todo:
            row = conn.execute(
                "SELECT image, payload_json FROM products WHERE platform=? AND product_key=?",
                (p, k)).fetchone()
            if not row:
                # 前端缓存里可能留着旧的 product_key（同一商品重采后 key 会变），
                # 用「id:<商品ID>|」前缀再找一次，别让用户点了删除却什么也没发生。
                pid = str(k).split("|")[0]
                if pid:
                    row = conn.execute(
                        "SELECT image, payload_json FROM products WHERE platform=? AND product_key LIKE ?",
                        (p, pid + "|%")).fetchone()
                    if row:
                        k = str(conn.execute(
                            "SELECT product_key FROM products WHERE platform=? AND product_key LIKE ?",
                            (p, pid + "|%")).fetchone()[0])
            if not row:
                continue
            img_raw, payload = row[0], row[1]
            for raw in (img_raw, _payload_image(payload or "")):
                ip = _image_local_path(raw)
                if ip is not None:
                    to_unlink.add(str(ip))
            conn.execute(
                "INSERT INTO deleted_products(platform, product_key, payload_json, deleted_at)"
                " VALUES(?,?,?,?) ON CONFLICT(platform, product_key) DO UPDATE SET"
                " payload_json=excluded.payload_json, deleted_at=excluded.deleted_at",
                (p, k, payload, now))
            done.append((p, k))
        n = 0
        for p, k in done:
            cur = conn.execute(
                "DELETE FROM products WHERE platform=? AND product_key=?", (p, k))
            n += max(0, int(cur.rowcount or 0))
        conn.commit()
        # 立即删图口径：删库后把这些本地图清掉；仍被其它在售商品引用的同图保留，
        # 避免一款多图复用的时候误删还在用的主图。
        still_used = _referenced_image_paths(conn, include_trash=False)
        for ip in to_unlink:
            if ip in still_used:
                continue
            try:
                Path(ip).unlink()
            except Exception as e:
                swallow.note("selection_store.delete_products_image", e)
        # 返回真的删掉几条：executemany 的 rowcount 会把「参数条数」当结果（实测删 0 行也报 1），
        # 所以改成逐条 DELETE 累加，数字必须和库里的变化对得上。
        return n
    finally:
        conn.close()


def cleanup_orphan_images() -> Dict[str, Any]:
    """扫图片目录，删掉没被任何在售商品（含回收站）引用的孤儿图。

    返回 {deleted, mb, orphans}；回收站引用的图保留，撤销还能恢复。
    """
    init_db()
    if not IMAGE_DIR.exists():
        return {"deleted": 0, "mb": 0.0, "orphans": 0}
    conn = _connect()
    try:
        used = _referenced_image_paths(conn, include_trash=True)
    finally:
        conn.close()
    deleted = 0
    freed = 0
    orphans = 0
    for p in IMAGE_DIR.iterdir():
        if not p.is_file():
            continue
        orphans += 1
        try:
            if str(p.resolve()) in used:
                continue
            freed += p.stat().st_size
            p.unlink()
            deleted += 1
        except Exception as e:
            swallow.note("selection_store.cleanup_orphan_images", e)
    return {"deleted": deleted, "mb": round(freed / 1048576.0, 1), "orphans": orphans}


def merge_duplicate(platform: str, keep_key: str, drop_key: str) -> Dict[str, Any]:
    """把重复款 drop 合并到 keep：观测 / 历史挂到 keep 名下，再归档删除 drop。

    返回 {ok, kept, dropped, reason}。合并前校验两行都存在；keep 与 drop 相同则拒绝。
    """
    if not keep_key or not drop_key or keep_key == drop_key:
        return {"ok": False, "reason": "保留款与重复款相同或缺失"}
    init_db()
    conn = _connect()
    try:
        keep = conn.execute("SELECT 1 FROM products WHERE platform=? AND product_key=?",
                            (platform, keep_key)).fetchone()
        drop = conn.execute("SELECT payload_json FROM products WHERE platform=? AND product_key=?",
                            (platform, drop_key)).fetchone()
        if not keep:
            return {"ok": False, "reason": "保留款不在库中"}
        if not drop:
            return {"ok": False, "reason": "重复款不在库中"}
        # 观测与历史改挂到保留款名下，趋势不丢
        conn.execute("UPDATE observations SET product_key=? WHERE platform=? AND product_key=?",
                     (keep_key, platform, drop_key))
        conn.execute("UPDATE product_history SET product_key=? WHERE platform=? AND product_key=?",
                     (keep_key, platform, drop_key))
        conn.execute("UPDATE product_trends SET product_key=? WHERE platform=? AND product_key=?",
                     (keep_key, platform, drop_key))
        # 归档删除（可撤销口径与普通删除一致）
        now = _now()
        conn.execute(
            "INSERT INTO deleted_products(platform, product_key, payload_json, deleted_at)"
            " VALUES(?,?,?,?) ON CONFLICT(platform, product_key) DO UPDATE SET"
            " payload_json=excluded.payload_json, deleted_at=excluded.deleted_at",
            (platform, drop_key, drop["payload_json"], now))
        conn.execute("DELETE FROM products WHERE platform=? AND product_key=?",
                     (platform, drop_key))
        conn.commit()
        return {"ok": True, "kept": keep_key, "dropped": drop_key}
    except sqlite3.Error as e:
        conn.rollback()
        return {"ok": False, "reason": "%s: %s" % (type(e).__name__, e)}
    finally:
        conn.close()


def backup_db(tag: str = "auto") -> str:
    """删之前先备份整库，返回备份路径（失败返回空串）。

    SQLite 在线备份用 backup API，比复制文件安全：复制到一半有写入会拿到半截库。
    """
    import time as _t

    init_db()
    d = Path(__file__).resolve().parent.parent / "runtime" / "selection"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        swallow.note("selection_store:backup_db:mkdir", e)
        return ""
    path = str(d / ("_backup_%s_%s.db" % (tag, _t.strftime("%Y%m%d_%H%M%S"))))
    src = _connect()
    try:
        dst = sqlite3.connect(path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    except Exception as e:  # noqa: BLE001
        swallow.note("selection_store:backup_db", e)
        return ""
    finally:
        src.close()
    return path


def restore_recent(seconds: int = 30) -> int:
    """撤销这一批：把最近 N 秒内删掉的商品放回去，返回恢复条数。

    误删是这台机器上真实发生过 3 次的事故，光「拦」不够，还得能后悔。
    """
    import datetime as _dt

    init_db()
    cut = (_dt.datetime.now() - _dt.timedelta(seconds=int(seconds))).strftime("%Y-%m-%d %H:%M:%S")
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT platform, product_key FROM deleted_products WHERE deleted_at >= ?",
            (cut,)).fetchall()
    finally:
        conn.close()
    if not rows:
        return 0
    todo = [(str(r[0]), str(r[1])) for r in rows]
    n = 0
    conn = _connect()
    try:
        for p, k in todo:
            rec = conn.execute(
                "SELECT payload_json FROM deleted_products WHERE platform=? AND product_key=?",
                (p, k)).fetchone()
            if not rec:
                continue
            try:
                d = json.loads(rec[0] or "{}")
            except ValueError:
                continue
            if not d.get("标题"):
                continue
            d = dict(d)
            d.pop("_key", None)
            try:
                st = SelectionStore(p, "undo-delete")
                try:
                    st.upsert(d, commit=True)
                finally:
                    st.close()
                n += 1
            except Exception as e:  # noqa: BLE001
                swallow.note("selection_store:restore_recent", e)
                continue
        conn.executemany(
            "DELETE FROM deleted_products WHERE platform=? AND product_key=?", todo)
        conn.commit()
    finally:
        conn.close()
    return n


def restore_deleted(limit: int = 0) -> int:
    """把回收站里的商品放回 products，返回恢复条数。

    不用 INSERT 直塞：payload 里的 key 与列值要靠 upsert 重新对齐，
    否则改过 key 规则之后恢复出来的行会跟商品库查询对不上。
    """
    init_db()
    conn = _connect()
    try:
        sql = ("SELECT platform, product_key, payload_json FROM deleted_products"
               " ORDER BY deleted_at DESC")
        if limit and int(limit) > 0:
            sql += " LIMIT %d" % int(limit)
        rows = conn.execute(sql).fetchall()
    finally:
        conn.close()
    if not rows:
        return 0
    by_plat: Dict[str, List[Dict[str, Any]]] = {}
    for p, _k, payload in rows:
        try:
            d = json.loads(payload or "{}")
        except Exception:
            continue
        if not d.get("标题"):
            continue
        by_plat.setdefault(str(p), []).append(d)
    n = 0
    done: List[Tuple[str, str]] = []
    for plat, items in by_plat.items():
        st = SelectionStore(plat, "restore-trash")
        try:
            for d in items:
                d = dict(d)
                d.pop("_key", None)
                try:
                    st.upsert(d, commit=False)
                    n += 1
                    done.append((plat, product_key(plat, d)))
                except Exception as e:
                    swallow.note("selection_store:restore_deleted", e)
            st.commit()
        finally:
            st.close()
    if done:
        conn = _connect()
        try:
            conn.executemany(
                "DELETE FROM deleted_products WHERE platform=? AND product_key=?", done)
            conn.commit()
        finally:
            conn.close()
    return n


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
                # 列上有值才覆盖：列是 NULL 说明这轮没采到，保留 payload 里的历史真值
                mapping = (("排名", "rank"), ("总销量", "total_sales"), ("总销售额", "total_gmv"),
                           ("近7天销量", "sales7"), ("近7天销售额", "gmv7"), ("佣金比例", "commission"),
                           ("售价下限", "price_min"), ("售价上限", "price_max"),
                           ("关联达人", "creators"), ("视频数", "videos"))
                for label, col in mapping:
                    if r[col] is not None:
                        payload[label] = r[col]
                payload.update({
                    "run_id": r["run_id"], "商品ID": r["product_id"] or payload.get("商品ID", ""),
                    "榜单": r["rank_type"], "国家/地区": r["country"],
                    "类目": r["category"], "采集方式": r["source"],
                    "采集时间": r["observed_at"],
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


# ------------------------------------------------------------- v7 运营标记 / 分组

_FLAG_COL = {"favorite": "is_favorite", "pinned": "is_pinned", "blocked": "is_blocked"}
_FLAG_PAYLOAD = {"favorite": "收藏", "pinned": "置顶", "blocked": "黑名单"}
_META_FIELDS = ("lifecycle", "risk_tags", "group_tags", "sentiment", "traffic")


def _row_payload(conn: sqlite3.Connection, platform: str, row: sqlite3.Row) -> Dict[str, Any]:
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except Exception:
        payload = {}
    payload["_key"] = str(row["product_key"] or "")
    payload["_platform_key"] = platform
    for col, label in _FLAG_PAYLOAD.items():
        payload[label] = bool(row[_FLAG_COL[col]])
    for col in _META_FIELDS:
        payload.setdefault(col, str(row[col] or ""))
    return payload


def set_flag(platform: str, key: str, flag: str, value: bool) -> bool:
    """收藏 / 置顶 / 黑名单标记。写冗余列 + payload_json，两处保持一致。"""
    col = _FLAG_COL.get(flag)
    if not col or not key:
        return False
    with _write_conn() as conn:
        row = conn.execute(
            "SELECT payload_json FROM products WHERE platform=? AND product_key=?",
            (platform, key)).fetchone()
        if row is None:
            return False
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except Exception:
            payload = {}
        payload[_FLAG_PAYLOAD[flag]] = bool(value)
        conn.execute(
            "UPDATE products SET %s=?, payload_json=? WHERE platform=? AND product_key=?" % col,
            (1 if value else 0, json.dumps(payload, ensure_ascii=False), platform, key))
        return True


def set_group_tags(platform: str, key: str, tags: List[str]) -> bool:
    """覆盖分组标签（去重、去空、限长）。"""
    if not key:
        return False
    clean = sorted({str(t).strip() for t in (tags or []) if str(t).strip()})[:20]
    with _write_conn() as conn:
        row = conn.execute(
            "SELECT payload_json FROM products WHERE platform=? AND product_key=?",
            (platform, key)).fetchone()
        if row is None:
            return False
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except Exception:
            payload = {}
        payload["分组标签"] = clean
        tags_text = ",".join(clean)
        conn.execute(
            "UPDATE products SET group_tags=?, payload_json=? WHERE platform=? AND product_key=?",
            (tags_text, json.dumps(payload, ensure_ascii=False), platform, key))
        return True


def update_meta(platform: str, key: str, fields: Dict[str, Any]) -> bool:
    """更新生命周期 / 风险标签 / 情感 / 流量结构等元信息（白名单字段）。"""
    if not key or not isinstance(fields, dict):
        return False
    with _write_conn() as conn:
        row = conn.execute(
            "SELECT payload_json FROM products WHERE platform=? AND product_key=?",
            (platform, key)).fetchone()
        if row is None:
            return False
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except Exception:
            payload = {}
        sets: List[str] = []
        params: List[Any] = []
        for col in _META_FIELDS:
            if col not in fields:
                continue
            val = str(fields[col] or "")
            sets.append("%s=?" % col)
            params.append(val)
            payload[col if col != "group_tags" else "分组标签"] = val
        if not sets:
            return False
        params.append(json.dumps(payload, ensure_ascii=False))
        params.extend([platform, key])
        conn.execute("UPDATE products SET %s WHERE platform=? AND product_key=?"
                     % ", ".join(sets), params)
        return True


def list_products(platform: str = "", flag: str = "", group_tag: str = "",
                   keyword: str = "", include_blocked: bool = True,
                   limit: int = 0) -> List[Dict[str, Any]]:
    """商品库通用查询：按平台 / 标记 / 分组标签 / 标题关键词过滤。

    返回结构与 latest_rows 一致（payload dict + _key + _platform_key），
    便于直接复用前端回灌口径。
    """
    init_db()
    sql = "SELECT platform, product_key, payload_json, is_favorite, is_pinned, is_blocked, lifecycle, risk_tags, group_tags, sentiment, traffic FROM products WHERE 1=1"
    args: List[Any] = []
    if platform:
        sql += " AND platform=?"
        args.append(platform)
    col = _FLAG_COL.get(flag or "")
    if col:
        sql += " AND %s=1" % col
    if not include_blocked:
        sql += " AND is_blocked=0"
    if group_tag:
        sql += " AND group_tags LIKE ?"
        args.append("%{0}%".format(group_tag))
    if keyword:
        sql += " AND title LIKE ?"
        args.append("%{0}%".format(keyword))
    sql += " ORDER BY is_pinned DESC, rank ASC, last_seen DESC"
    if limit:
        sql += " LIMIT ?"
        args.append(int(limit))
    conn = _connect()
    try:
        out: List[Dict[str, Any]] = []
        for r in conn.execute(sql, args):
            out.append(_row_payload(conn, r["platform"], r))
        return out
    finally:
        conn.close()


def all_group_tags(platform: str = "") -> List[Dict[str, Any]]:
    """现有分组标签及对应商品数。"""
    init_db()
    conn = _connect()
    try:
        sql = "SELECT group_tags FROM products WHERE group_tags<>''"
        args: List[Any] = []
        if platform:
            sql += " AND platform=?"
            args.append(platform)
        counts: Dict[str, int] = {}
        for (tags_text,) in conn.execute(sql, args):
            for t in str(tags_text or "").split(","):
                t = t.strip()
                if t:
                    counts[t] = counts.get(t, 0) + 1
        return [{"tag": k, "count": v} for k, v in sorted(counts.items(), key=lambda x: -x[1])]
    finally:
        conn.close()


# ------------------------------------------------------------- 竞品店铺追踪

def upsert_competitor(platform: str, shop: str, country: str = "",
                      url: str = "", note: str = "") -> int:
    """新增 / 更新竞品店铺，返回竞品 id。"""
    if not shop:
        return 0
    init_db()
    now = _now()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id FROM competitors WHERE platform=? AND shop=? AND country=?",
            (platform, shop, country)).fetchone()
        if row:
            cid = int(row["id"])
            conn.execute(
                "UPDATE competitors SET url=?, note=?, updated_at=? WHERE id=?",
                (url, note, now, cid))
        else:
            cur = conn.execute(
                "INSERT INTO competitors(platform, shop, country, url, note, active, added_at, updated_at)"
                " VALUES(?,?,?,?,?,1,?,?)",
                (platform, shop, country, url, note, now, now))
            cid = int(cur.lastrowid)
        conn.commit()
        return cid
    finally:
        conn.close()


def list_competitors(active_only: bool = True) -> List[Dict[str, Any]]:
    init_db()
    sql = "SELECT * FROM competitors"
    if active_only:
        sql += " WHERE active=1"
    sql += " ORDER BY updated_at DESC"
    conn = _connect()
    try:
        cur = conn.execute(sql)
        cols = [c[0] for c in cur.description]
        out = [dict(zip(cols, r)) for r in cur.fetchall()]
        for it in out:
            try:
                it["snapshot"] = json.loads(it.get("snapshot_json") or "{}")
            except Exception:
                it["snapshot"] = {}
        return out
    finally:
        conn.close()


def remove_competitor(cid: int) -> bool:
    init_db()
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM competitors WHERE id=?", (int(cid),))
        conn.execute("DELETE FROM competitor_snapshots WHERE competitor_id=?", (int(cid),))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def save_competitor_snapshot(cid: int, snapshot: Dict[str, Any]) -> int:
    """存一期竞品快照；同时刷新竞品表上的最新快照。"""
    if not cid or not isinstance(snapshot, dict):
        return 0
    init_db()
    now = _now()
    conn = _connect()
    try:
        cur = conn.execute(
            "INSERT INTO competitor_snapshots(competitor_id, captured_at, snapshot_json)"
            " VALUES(?,?,?)", (int(cid), now, json.dumps(snapshot, ensure_ascii=False)))
        conn.execute(
            "UPDATE competitors SET snapshot_json=?, updated_at=? WHERE id=?",
            (json.dumps(snapshot, ensure_ascii=False), now, int(cid)))
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def list_competitor_snapshots(cid: int, limit: int = 30) -> List[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT id, captured_at, snapshot_json FROM competitor_snapshots"
            " WHERE competitor_id=? ORDER BY captured_at DESC LIMIT ?",
            (int(cid), max(1, int(limit))))
        out = []
        for r in cur.fetchall():
            try:
                snap = json.loads(r["snapshot_json"] or "{}")
            except Exception:
                snap = {}
            out.append({"id": r["id"], "captured_at": r["captured_at"], "snapshot": snap})
        return out
    finally:
        conn.close()


# ------------------------------------------------------------- 平台新政策 / 费用

def _policy_dedupe(platform: str, title: str, url: str) -> str:
    basis = "|".join([platform, title.strip(), url.strip()])
    return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]


def upsert_policy(platform: str, market: str, title: str, url: str = "",
                  summary: str = "", body: str = "", source: str = "",
                  published_at: str = "", category: str = "") -> Tuple[int, bool]:
    """写入一条平台政策；按 dedupe 去重，重复命中只更新摘要，返回 (id, 是否新增)。"""
    if not title:
        return 0, False
    init_db()
    dedupe = _policy_dedupe(platform, title, url)
    now = _now()
    conn = _connect()
    try:
        row = conn.execute("SELECT id FROM policies WHERE dedupe=?", (dedupe,)).fetchone()
        if row:
            pid = int(row["id"])
            conn.execute(
                "UPDATE policies SET market=?, summary=?, body=?, source=?, category=?, fetched_at=?"
                " WHERE id=?",
                (market, summary, body, source, category, now, pid))
            conn.commit()
            return pid, False
        cur = conn.execute(
            "INSERT INTO policies(platform, market, title, category, url, summary, body, source,"
            " published_at, fetched_at, read, dedupe) VALUES(?,?,?,?,?,?,?,?,?,?,0,?)",
            (platform, market, title, category, url, summary, body, source,
             published_at, now, dedupe))
        conn.commit()
        return int(cur.lastrowid), True
    finally:
        conn.close()


def list_policies(platform: str = "", market: str = "", unread_only: bool = False,
                  limit: int = 200) -> List[Dict[str, Any]]:
    init_db()
    sql = "SELECT * FROM policies WHERE 1=1"
    args: List[Any] = []
    if platform:
        sql += " AND platform=?"
        args.append(platform)
    if market:
        sql += " AND market=?"
        args.append(market)
    if unread_only:
        sql += " AND read=0"
    sql += " ORDER BY fetched_at DESC, id DESC LIMIT ?"
    args.append(max(1, int(limit)))
    conn = _connect()
    try:
        cur = conn.execute(sql, args)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def mark_policy_read(pid: int) -> bool:
    init_db()
    conn = _connect()
    try:
        cur = conn.execute("UPDATE policies SET read=1 WHERE id=?", (int(pid),))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def policy_stats() -> Dict[str, Any]:
    init_db()
    conn = _connect()
    try:
        total = int(conn.execute("SELECT COUNT(*) FROM policies").fetchone()[0] or 0)
        unread = int(conn.execute("SELECT COUNT(*) FROM policies WHERE read=0").fetchone()[0] or 0)
        plats = [r[0] for r in conn.execute("SELECT DISTINCT platform FROM policies WHERE platform<>''")]
        return {"total": total, "unread": unread, "platforms": plats}
    finally:
        conn.close()


# ------------------------------------------------------------- 大促 / 节日备货日历

def upsert_festival(name: str, market: str, country: str, start_date: str,
                    end_date: str = "", type_: str = "", note: str = "",
                    source: str = "") -> int:
    if not name or not start_date:
        return 0
    init_db()
    now = _now()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id FROM festivals WHERE name=? AND country=? AND start_date=?",
            (name, country, start_date)).fetchone()
        if row:
            fid = int(row["id"])
            conn.execute(
                "UPDATE festivals SET market=?, end_date=?, type=?, note=?, source=?, fetched_at=?"
                " WHERE id=?", (market, end_date, type_, note, source, now, fid))
            conn.commit()
            return fid
        cur = conn.execute(
            "INSERT INTO festivals(name, market, country, start_date, end_date, type, note,"
            " source, fetched_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (name, market, country, start_date, end_date, type_, note, source, now))
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def list_festivals(country: str = "", upcoming_only: bool = False,
                   limit: int = 200) -> List[Dict[str, Any]]:
    init_db()
    sql = "SELECT * FROM festivals WHERE 1=1"
    args: List[Any] = []
    if country and country != "全部":
        sql += " AND (country=? OR country='通用')"
        args.append(country)
    today = time.strftime("%Y-%m-%d")
    if upcoming_only:
        sql += " AND (end_date='' OR end_date>=?)"
        args.append(today)
    sql += " ORDER BY start_date ASC LIMIT ?"
    args.append(max(1, int(limit)))
    conn = _connect()
    try:
        cur = conn.execute(sql, args)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()
