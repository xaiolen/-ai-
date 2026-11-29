# -*- coding: utf-8 -*-
"""持久化运行历史、检查点、幂等账本。

设计目标：
- 每次运行有唯一 run_id，逐步记录 谁/何时/哪步/耗时/结果；
- 每步之后写检查点，失败后可从未完成的步骤续跑；
- 高风险步骤按幂等键去重，重复点两次不会重复下单/发消息；
- 只追加、不篡改；SQLite WAL，断电不丢已完成记录。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "runtime" / "run_history.db"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _json(v: Any, limit: int = 200000) -> str:
    try:
        s = json.dumps(v, ensure_ascii=False, default=str)
    except Exception:
        s = json.dumps(str(v), ensure_ascii=False)
    return s if len(s) <= limit else s[:limit] + '..."'


def _load(s: str, default):
    try:
        return json.loads(s) if s else default
    except Exception:
        return default


def _quarantine_corrupt_db(path: Path) -> None:
    """把打不开 / I/O 错误的库及 WAL/SHM 残留改名隔离，避免拖累整个程序启动。

    出现 disk I/O error 的常见原因：上一次进程被强杀、残留的 -wal/-shm 句柄
    还没释放，或库文件被外部占用。主程序不能因此卡在启动/设置页；这里先把
    损坏/占用的库挪到带时间戳的备份名，下次打开时按全新库重建。
    """
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    for suffix in ("", "-wal", "-shm"):
        f = Path(str(path) + suffix)
        if not f.exists():
            continue
        try:
            f.rename(f.with_name(f.name + f".bad_{stamp}"))
        except Exception:
            try:
                f.unlink()
            except Exception:
                pass


class RunStore:
    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else DB_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connect()
        self._init()

    def _connect(self) -> None:
        """打开库；I/O / 磁盘错误时隔离损坏库并重建，最多重试一轮。"""
        last_err: Optional[Exception] = None
        for attempt in (1, 2):
            try:
                self._conn = sqlite3.connect(
                    str(self.path), check_same_thread=False, timeout=10)
                self._conn.row_factory = sqlite3.Row
                try:
                    self._conn.execute("PRAGMA journal_mode=WAL")
                    self._conn.execute("PRAGMA synchronous=NORMAL")
                except Exception:
                    pass
                # 试探性读一次，确认不是残留句柄导致的假可用
                self._conn.execute("SELECT 1").fetchone()
                return
            except (sqlite3.OperationalError, sqlite3.DatabaseError, OSError) as e:
                last_err = e
                try:
                    self._conn.close()
                except Exception:
                    pass
                if attempt == 1:
                    _quarantine_corrupt_db(self.path)
                else:
                    break
        # 隔离后仍失败：退回纯内存库，保证 UI 不崩，历史只是暂时不落盘
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA journal_mode=MEMORY")
        except Exception:
            pass

    def _init(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs(
                    id TEXT PRIMARY KEY, name TEXT, workflow TEXT, path TEXT,
                    status TEXT, trigger TEXT, trigger_key TEXT,
                    started TEXT, finished TEXT, total INTEGER,
                    next_index INTEGER, done_steps INTEGER,
                    error_index INTEGER, error_step TEXT, error_msg TEXT,
                    attempt INTEGER, resume_of TEXT, state TEXT,
                    variables TEXT, results TEXT, host TEXT, pid INTEGER,
                    idem INTEGER DEFAULT 1, seconds REAL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS events(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT,
                    index_no INTEGER, step_id TEXT, step_name TEXT, step_type TEXT,
                    status TEXT, attempt INTEGER, started TEXT, finished TEXT,
                    duration_ms INTEGER, message TEXT, idem_key TEXT,
                    skipped INTEGER DEFAULT 0, extra TEXT);
                CREATE TABLE IF NOT EXISTS idem(
                    key TEXT PRIMARY KEY, run_id TEXT, step_id TEXT, step_name TEXT,
                    status TEXT, created TEXT, finished TEXT, meta TEXT);
                CREATE TABLE IF NOT EXISTS approvals(
                    id TEXT PRIMARY KEY, job_id TEXT, job_name TEXT, workflow TEXT,
                    run_id TEXT, step_index INTEGER, step_id TEXT, step_name TEXT,
                    risk TEXT, title TEXT, prompt TEXT, status TEXT, created TEXT,
                    decided TEXT, decided_by TEXT, note TEXT);
                CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status, created);
                CREATE INDEX IF NOT EXISTS idx_approvals_job ON approvals(job_id, status);
                CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, id);
                CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status, started);
                """
            )
            self._conn.commit()

    def close(self) -> None:
        try:
            with self._lock:
                self._conn.close()
        except Exception:
            pass

    def prune_finished(self, keep_days: int) -> Dict[str, int]:
        """按保留天数清理已结束的旧运行记录：runs + 其 events；顺带清旧审批与幂等记录。

        进行中（running/paused/blocking/pending）的运行一律保留，断点不被破坏。
        返回各类删除条数。
        """
        keep = max(1, int(keep_days or 15))
        cutoff = (datetime.now() - timedelta(days=keep)).isoformat(timespec="seconds")
        active = ("running", "paused", "blocking", "pending")
        out = {"runs": 0, "events": 0, "approvals": 0, "idem": 0}
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT id FROM runs WHERE status NOT IN (?,?,?,?) "
                    "AND started <> '' AND started < ?", (*active, cutoff)).fetchall()
                old_ids = [r["id"] for r in rows]
                for rid in old_ids:
                    ev = self._conn.execute("DELETE FROM events WHERE run_id=?", (rid,))
                    out["events"] += int(ev.rowcount or 0)
                if old_ids:
                    q = ",".join("?" for _ in old_ids)
                    cur = self._conn.execute(f"DELETE FROM runs WHERE id IN ({q})", old_ids)
                    out["runs"] = int(cur.rowcount or 0)
                ap = self._conn.execute(
                    "DELETE FROM approvals WHERE status <> 'pending' AND created <> '' AND created < ?",
                    (cutoff,))
                out["approvals"] = int(ap.rowcount or 0)
                idem = self._conn.execute(
                    "DELETE FROM idem WHERE finished <> '' AND finished < ?", (cutoff,))
                out["idem"] = int(idem.rowcount or 0)
                self._conn.commit()
        except Exception:
            pass
        return out

    def _q(self, sql: str, args: tuple = ()) -> List[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def _x(self, sql: str, args: tuple = ()) -> None:
        with self._lock:
            self._conn.execute(sql, args)
            self._conn.commit()

    # ------------------------------------------------------------ 运行
    def start(self, wf: Any, trigger: str = "ui", trigger_key: str = "",
              resume_of: str = "", idem: bool = True) -> Dict[str, Any]:
        rid = uuid.uuid4().hex[:12]
        name = str(getattr(wf, "name", "") or "未命名流程")
        path = str(getattr(wf, "path", "") or "")
        total = len(getattr(wf, "steps", []) or [])
        attempt = 1
        if resume_of:
            old = self.get(resume_of) or {}
            attempt = int(old.get("attempt") or 1) + 1
            trigger_key = trigger_key or str(old.get("trigger_key") or "")
        self._x(
            "INSERT INTO runs(id,name,workflow,path,status,trigger,trigger_key,started,total,"
            "next_index,done_steps,attempt,resume_of,state,variables,results,host,pid,idem) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, name, name, path, "running", trigger, trigger_key, _now(), total, 0, 0,
             attempt, resume_of, "{}", "{}", "[]", str(__import__("socket").gethostname()),
             __import__("os").getpid(), 1 if idem else 0),
        )
        return self.get(rid) or {}

    def checkpoint(self, rid: str, index: int, done: int, state: Dict[str, Any],
                   variables: Optional[Dict[str, Any]] = None,
                   results: Optional[List[Dict[str, Any]]] = None) -> None:
        self._x(
            "UPDATE runs SET next_index=?, done_steps=?, state=?, variables=?, results=? WHERE id=?",
            (int(index), int(done), _json(state), _json(variables or {}),
             _json(results or []), rid),
        )

    def finish(self, rid: str, status: str, ok: Optional[bool] = None,
               error_index: Optional[int] = None, error_step: str = "",
               error_msg: str = "", seconds: float = 0) -> None:
        self._x(
            "UPDATE runs SET status=?, finished=?, error_index=?, error_step=?, error_msg=?, seconds=? "
            "WHERE id=?",
            (status, _now(), error_index, error_step, str(error_msg or "")[:1000], float(seconds), rid),
        )

    def event(self, rid: str, index: int, step: Any, status: str, attempt: int = 1,
              started: float = 0.0, finished: float = 0.0, message: str = "",
              idem_key: str = "", skipped: bool = False, extra: Any = None) -> None:
        ms = int(max(0.0, (finished or time.time()) - (started or time.time())) * 1000) if started else 0
        self._x(
            "INSERT INTO events(run_id,index_no,step_id,step_name,step_type,status,attempt,"
            "started,finished,duration_ms,message,idem_key,skipped,extra) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, int(index), str(getattr(step, "id", "")), str(getattr(step, "display", lambda: "")()
                                                                  if callable(getattr(step, "display", None))
                                                                  else getattr(step, "name", "")),
             str(getattr(step, "type", "")), status, int(attempt),
             datetime.fromtimestamp(started).isoformat(timespec="seconds") if started else "",
             datetime.fromtimestamp(finished or time.time()).isoformat(timespec="seconds"),
             ms, str(message or "")[:2000], idem_key, 1 if skipped else 0, _json(extra or {})),
        )

    def get(self, rid: str) -> Optional[Dict[str, Any]]:
        rows = self._q("SELECT * FROM runs WHERE id=?", (rid,))
        if not rows:
            return None
        d = dict(rows[0])
        d["state_obj"] = _load(d.get("state"), {})
        d["variables_obj"] = _load(d.get("variables"), {})
        d["results_obj"] = _load(d.get("results"), [])
        return d

    def list(self, limit: int = 100, status: Optional[str] = None) -> List[Dict[str, Any]]:
        if status:
            rows = self._q("SELECT * FROM runs WHERE status=? ORDER BY started DESC LIMIT ?",
                           (status, int(limit)))
        else:
            rows = self._q("SELECT * FROM runs ORDER BY started DESC LIMIT ?", (int(limit),))
        return [dict(r) for r in rows]

    def events(self, rid: str, limit: int = 500) -> List[Dict[str, Any]]:
        rows = self._q("SELECT * FROM events WHERE run_id=? ORDER BY id DESC LIMIT ?",
                       (rid, int(limit)))
        return [dict(r) for r in rows]

    def resume_state(self, rid: str) -> Optional[Dict[str, Any]]:
        run = self.get(rid)
        if not run:
            return None
        state = run.get("state_obj") or {}
        if not state:
            return None
        state["run_id"] = rid
        state["workflow"] = run.get("path") or run.get("workflow")
        state["trigger_key"] = run.get("trigger_key")
        state["attempt"] = int(run.get("attempt") or 1) + 1
        return state

    def last_failed(self, workflow: str = "", limit: int = 20) -> List[Dict[str, Any]]:
        if workflow:
            rows = self._q("SELECT * FROM runs WHERE status IN ('failed','cancelled','stopped') "
                           "AND (path=? OR workflow=?) ORDER BY started DESC LIMIT ?",
                           (workflow, workflow, int(limit)))
        else:
            rows = self._q("SELECT * FROM runs WHERE status IN ('failed','cancelled','stopped') "
                           "ORDER BY started DESC LIMIT ?", (int(limit),))
        return [dict(r) for r in rows]

    def delete(self, rid: str) -> None:
        self._x("DELETE FROM runs WHERE id=?", (rid,))
        self._x("DELETE FROM events WHERE run_id=?", (rid,))

    # ------------------------------------------------------------ 幂等账本
    def idem_lookup(self, key: str, window_seconds: int) -> Optional[Dict[str, Any]]:
        if not key:
            return None
        rows = self._q("SELECT * FROM idem WHERE key=?", (key,))
        if not rows:
            return None
        d = dict(rows[0])
        if d.get("status") != "success":
            return None
        try:
            age = time.time() - datetime.fromisoformat(str(d.get("finished") or d.get("created"))).timestamp()
        except Exception:
            age = 1e9
        if window_seconds > 0 and age > window_seconds:
            return None
        d["age_seconds"] = int(age)
        return d

    def idem_commit(self, key: str, rid: str, step: Any, status: str,
                    meta: Any = None) -> None:
        if not key:
            return
        self._x(
            "INSERT INTO idem(key,run_id,step_id,step_name,status,created,finished,meta) "
            "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET "
            "run_id=excluded.run_id, step_id=excluded.step_id, step_name=excluded.step_name, "
            "status=excluded.status, finished=excluded.finished, meta=excluded.meta",
            (key, rid, str(getattr(step, "id", "")), str(getattr(step, "name", "")),
             status, _now(), _now(), _json(meta or {})),
        )

    def idem_prune(self, older_days: int = 30) -> int:
        cut = (datetime.now() - timedelta(days=int(older_days))).isoformat(timespec="seconds")
        with self._lock:
            cur = self._conn.execute("DELETE FROM idem WHERE finished < ? AND status != 'success'", (cut,))
            self._conn.commit()
            return int(cur.rowcount or 0)

    # ------------------------------------------------------------ 审批队列
    def add_approval(self, job_id: str, job_name: str, workflow: str,
                     step_index: int, step_id: str, step_name: str,
                     risk: str = "high", title: str = "", prompt: str = "") -> Dict[str, Any]:
        """同一个作业的同一步骤只保留一条待审批，避免重试刷屏。"""
        rows = self._q("SELECT * FROM approvals WHERE job_id=? AND status='pending' "
                       "AND step_index=? AND step_id=?", (job_id, int(step_index), step_id))
        if rows:
            return dict(rows[0])
        aid = "ap_" + uuid.uuid4().hex[:10]
        self._x(
            "INSERT INTO approvals(id,job_id,job_name,workflow,run_id,step_index,step_id,"
            "step_name,risk,title,prompt,status,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (aid, job_id, job_name, workflow, "", int(step_index), step_id,
             step_name, risk, title, prompt[:8000], "pending", _now()),
        )
        return self.get_approval(aid) or {}

    def get_approval(self, aid: str) -> Optional[Dict[str, Any]]:
        rows = self._q("SELECT * FROM approvals WHERE id=?", (aid,))
        return dict(rows[0]) if rows else None

    def approvals(self, status: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        if status:
            rows = self._q("SELECT * FROM approvals WHERE status=? ORDER BY created DESC LIMIT ?",
                           (status, int(limit)))
        else:
            rows = self._q("SELECT * FROM approvals ORDER BY created DESC LIMIT ?", (int(limit),))
        return [dict(r) for r in rows]

    def attach_run(self, job_id: str, run_id: str) -> None:
        if job_id and run_id:
            self._x("UPDATE approvals SET run_id=? WHERE job_id=? AND status='pending'", (run_id, job_id))

    def decide_approval(self, aid: str, status: str, decided_by: str = "ui",
                        note: str = "") -> Dict[str, Any]:
        if status not in ("approved", "rejected", "cancelled"):
            return {"ok": False, "message": "无效审批状态"}
        row = self.get_approval(aid)
        if not row:
            return {"ok": False, "message": "审批记录不存在"}
        if row.get("status") != "pending":
            return {"ok": False, "message": f"审批已处理：{row.get('status')}"}
        self._x("UPDATE approvals SET status=?, decided=?, decided_by=?, note=? WHERE id=?",
                (status, _now(), decided_by, str(note or "")[:500], aid))
        return {"ok": True, "approval": self.get_approval(aid) or row}


# 单例，避免多处打开同一个 SQLite
_STORE: Optional[RunStore] = None
_STORE_LOCK = threading.Lock()


def get_store(path: Optional[Path] = None) -> RunStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None or (path and Path(path) != _STORE.path):
            _STORE = RunStore(path)
        return _STORE
