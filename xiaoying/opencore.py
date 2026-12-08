# -*- coding: utf-8 -*-
"""OpenCore 调度中心（自托管、零依赖）。

- robots     机器人注册表
- jobs       作业队列（SQLite 持久化，断电不丢）
- schedules  定时计划
- HTTP API    http://127.0.0.1:8765/api/...
- worker      本地单机执行器，串行领取作业并跑流程

v3.8.2 新增：作业取消 / 失败自动重试 / 计划编辑启停 / 运行历史 / 统计 / 告警。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

from .config import ROOT
from .ops import Ctx
from .run_state import RunStore
from .workflow import Runner, Workflow

DB_PATH = ROOT / "runtime" / "opencore.db"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _workflow_path(workflow: str) -> Path:
    p = Path(workflow)
    if p.is_absolute():
        return p
    for base in (ROOT, ROOT / "workflows"):
        cand = base / workflow
        if cand.exists():
            return cand
    return ROOT / workflow


def _next_daily_run(hhmm: str, now: Optional[datetime] = None) -> datetime:
    """算下一个每日固定时刻（HH:MM）；格式非法时退回 60 秒后。"""
    now = now or datetime.now()
    hhmm = str(hhmm or "").strip()
    try:
        hh, mm = hhmm.split(":")
        target = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        return target
    except (ValueError, TypeError, IndexError):
        return now + timedelta(minutes=1)


class OpenCore:
    def __init__(self, cfg: Dict[str, Any], make_ctx: Callable[[], Ctx], db_path: Optional[Path] = None):
        self.cfg = cfg
        self.make_ctx = make_ctx
        self.db_path = Path(db_path) if db_path else DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._stop = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._scheduler: Optional[threading.Thread] = None
        self._http: Optional[ThreadingHTTPServer] = None
        self._aborts: Dict[str, threading.Event] = {}
        self._active: Optional[str] = None
        self._last_tick = ""
        self.log: Callable[[str, str], None] = lambda m, l="info": None
        self.history = RunStore()
        self._init_db()

    # ------------------------------------------------------------ 存储
    def _init_db(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS robots(
                    id TEXT PRIMARY KEY, name TEXT, tags TEXT, status TEXT,
                    last_seen TEXT, created TEXT);
                CREATE TABLE IF NOT EXISTS jobs(
                    id TEXT PRIMARY KEY, name TEXT, workflow TEXT, params TEXT,
                    state TEXT, robot TEXT, result TEXT, created TEXT,
                    started TEXT, finished TEXT, attempt INTEGER DEFAULT 1,
                    retries INTEGER DEFAULT 0, alert TEXT DEFAULT '');
                CREATE TABLE IF NOT EXISTS schedules(
                    id TEXT PRIMARY KEY, workflow TEXT, every_minutes INTEGER,
                    next_run TEXT, enabled INTEGER, created TEXT,
                    name TEXT DEFAULT '', params TEXT DEFAULT '{}',
                    retries INTEGER DEFAULT 0, last_run TEXT DEFAULT '',
                    last_state TEXT DEFAULT '', alert TEXT DEFAULT '');
                """
            )
            self._ensure_cols("jobs",
                              [("attempt", "INTEGER DEFAULT 1"),
                               ("retries", "INTEGER DEFAULT 0"),
                               ("alert", "TEXT DEFAULT ''"),
                               ("finished", "TEXT"),
                               ("started", "TEXT")])
            self._ensure_cols("schedules",
                              [("name", "TEXT DEFAULT ''"),
                               ("params", "TEXT DEFAULT '{}'"),
                               ("retries", "INTEGER DEFAULT 0"),
                               ("last_run", "TEXT DEFAULT ''"),
                               ("last_state", "TEXT DEFAULT ''"),
                               ("alert", "TEXT DEFAULT ''"),
                               ("daily_time", "TEXT DEFAULT ''")])
            self._conn.commit()

    def _ensure_cols(self, table: str, cols: List[tuple]) -> None:
        have = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, ddl in cols:
            if name not in have:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    def _q(self, sql: str, args: tuple = ()) -> List[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def _x(self, sql: str, args: tuple = ()) -> None:
        with self._lock:
            self._conn.execute(sql, args)
            self._conn.commit()

    # ------------------------------------------------------------ 机器人
    def register_robot(self, name: str = "小莹-01", tags: str = "local,cua") -> str:
        rid = uuid.uuid4().hex[:8]
        self._x(
            "INSERT INTO robots(id,name,tags,status,last_seen,created) VALUES(?,?,?,?,?,?)",
            (rid, name, tags, "idle", _now(), _now()),
        )
        return rid

    def robots(self) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._q("SELECT * FROM robots ORDER BY created DESC")]

    # ------------------------------------------------------------ 作业
    def enqueue(self, workflow: str, name: str = "", params: Optional[Dict[str, Any]] = None,
                retries: Optional[int] = None, attempt: int = 1) -> str:
        jid = uuid.uuid4().hex[:10]
        retries = int(self.cfg.get("opencore", {}).get("retries", 0) if retries is None else retries)
        self._x(
            "INSERT INTO jobs(id,name,workflow,params,state,robot,result,created,attempt,retries,alert) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (jid, name or Path(workflow).stem, workflow, json.dumps(params or {}, ensure_ascii=False),
             "pending", "", "", _now(), int(attempt), retries, ""),
        )
        self.log(f"作业入队：{name or Path(workflow).stem} ({jid})", "ok")
        return jid

    def jobs(self, limit: int = 100, state: Optional[str] = None) -> List[Dict[str, Any]]:
        if state:
            rows = self._q("SELECT * FROM jobs WHERE state=? ORDER BY created DESC LIMIT ?", (state, limit))
        else:
            rows = self._q("SELECT * FROM jobs ORDER BY created DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def job(self, jid: str) -> Optional[Dict[str, Any]]:
        rows = self._q("SELECT * FROM jobs WHERE id=?", (jid,))
        return dict(rows[0]) if rows else None

    def stats(self) -> Dict[str, int]:
        out = {"pending": 0, "running": 0, "done": 0, "failed": 0,
               "cancelled": 0, "cancelling": 0, "total": 0}
        for r in self._q("SELECT state, COUNT(*) AS n FROM jobs GROUP BY state"):
            out[str(r["state"] or "unknown")] = int(r["n"])
            out["total"] += int(r["n"])
        out["worker"] = 1 if self.worker_alive else 0
        return out

    @property
    def worker_alive(self) -> bool:
        return bool(self._worker and self._worker.is_alive())

    def cancel_job(self, jid: str) -> Dict[str, Any]:
        job = self.job(jid)
        if not job:
            return {"ok": False, "message": "作业不存在"}
        state = job["state"]
        if state in ("done", "failed", "cancelled"):
            return {"ok": False, "message": f"作业已结束（{state}）"}
        ev = self._aborts.get(jid)
        if ev:
            ev.set()
        if state == "pending":
            self._x("UPDATE jobs SET state='cancelled', finished=?, alert=? WHERE id=?",
                    (_now(), "用户取消（未执行）", jid))
        else:
            self._x("UPDATE jobs SET state='cancelling', alert=? WHERE id=?", ("正在取消…", jid))
        self.log(f"取消作业 {job['name']} ({jid})", "warn")
        return {"ok": True, "message": "已请求取消"}

    def retry_job(self, jid: str) -> Dict[str, Any]:
        job = self.job(jid)
        if not job:
            return {"ok": False, "message": "作业不存在"}
        if job["state"] in ("pending", "running", "cancelling"):
            return {"ok": False, "message": "作业仍在队列/运行中"}
        new_id = self.enqueue(job["workflow"], f"{job['name']}（重试）",
                              json.loads(job.get("params") or "{}"),
                              retries=int(job.get("retries") or 0), attempt=int(job.get("attempt") or 1) + 1)
        return {"ok": True, "message": new_id, "job_id": new_id}

    # ------------------------------------------------------------ 高风险审批
    def approvals(self, status: Optional[str] = "pending", limit: int = 100) -> List[Dict[str, Any]]:
        return self.history.approvals(status, limit)

    def approve(self, aid: str, decided_by: str = "ui") -> Dict[str, Any]:
        ap = self.history.get_approval(aid)
        if not ap:
            return {"ok": False, "message": "审批记录不存在"}
        if ap.get("status") != "pending":
            return {"ok": False, "message": f"审批已处理：{ap.get('status')}"}
        job = self.job(str(ap.get("job_id") or ""))
        if not job:
            return {"ok": False, "message": "关联作业已不存在，审批作废"}
        if job.get("state") in ("running", "cancelling", "pending"):
            return {"ok": False, "message": "作业仍在运行/排队，等它结束后再批准"}
        params = json.loads(job.get("params") or "{}")
        key = f"{ap.get('step_index')}:{ap.get('step_id')}"
        approved = [str(x) for x in (params.get("approved_steps") or [])]
        if key not in approved:
            approved.append(key)
        params["approved_steps"] = approved
        params["approval_id"] = aid
        try:
            result = json.loads(job.get("result") or "{}")
        except Exception:
            result = {}
        run_id = result.get("run_id") or ap.get("run_id")
        if run_id:
            params["resume_run_id"] = run_id
        new_id = self.enqueue(job["workflow"], f"{job.get('name')}（审批重跑）", params,
                              retries=int(job.get("retries") or 0),
                              attempt=int(job.get("attempt") or 1) + 1)
        self.history.decide_approval(aid, "approved", decided_by,
                                     f"已批准并重新入队 {new_id}")
        self.log(f"审批通过 {aid}：{job.get('name')} 第 {ap.get('step_index')} 步 "
                 f"{ap.get('step_name')} -> 新作业 {new_id}", "ok")
        return {"ok": True, "message": new_id, "job_id": new_id, "approval": aid}

    def reject(self, aid: str, note: str = "", decided_by: str = "ui") -> Dict[str, Any]:
        r = self.history.decide_approval(aid, "rejected", decided_by, note or "人工拒绝")
        if r.get("ok"):
            self.log(f"审批拒绝 {aid}：{note or '人工拒绝'}", "warn")
        return r

    def delete_job(self, jid: str) -> Dict[str, Any]:
        job = self.job(jid)
        if not job:
            return {"ok": False, "message": "作业不存在"}
        if job["state"] in ("running", "cancelling"):
            return {"ok": False, "message": "运行中的作业不能删除，请先取消"}
        self._x("DELETE FROM jobs WHERE id=?", (jid,))
        return {"ok": True}

    def _set_job(self, jid: str, **fields) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self._x(f"UPDATE jobs SET {cols} WHERE id=?", tuple(fields.values()) + (jid,))

    # ------------------------------------------------------------ 执行
    def _claim(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM jobs WHERE state='pending' ORDER BY created LIMIT 1"
            ).fetchone()
            if not row:
                return None
            self._conn.execute(
                "UPDATE jobs SET state='running', started=? WHERE id=?",
                (_now(), row["id"]),
            )
            self._conn.commit()
            return dict(row)

    def _run_builtin(self, job: Dict[str, Any]) -> Dict[str, Any]:
        """执行内置动作（不走 workflow 文件）。

        workflow 形如 ``builtin:policy_watch:run_daily``。内置动作是本地只读 /
        入库型任务，不触发高风险审批；失败如实返回，不抛到 worker 线程外。
        """
        action = str(job["workflow"])[len("builtin:"):].strip()
        try:
            if action == "policy_watch:run_daily":
                from . import policy_watch
                res = policy_watch.run_daily()
                return {"ok": True, "result": res}
            return {"ok": False, "error": f"未知内置动作：{action}"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    def ensure_policy_schedule(self, daily_time: str = "08:00") -> str:
        """确保存在一条「平台新政策日报」定时计划；已存在则返回原 id。"""
        rows = self._q("SELECT id FROM schedules WHERE workflow=?",
                        ("builtin:policy_watch:run_daily",))
        if rows:
            return str(rows[0]["id"])
        return self.add_schedule("builtin:policy_watch:run_daily",
                                 name="平台新政策日报", daily_time=daily_time)

    def run_job(self, job: Dict[str, Any]) -> Dict[str, Any]:
        if str(job["workflow"]).startswith("builtin:"):
            return self._run_builtin(job)
        wf_path = _workflow_path(str(job["workflow"]))
        try:
            wf = Workflow.load(wf_path)
        except Exception as e:
            return {"ok": False, "error": f"读取流程失败：{e}", "workflow": str(wf_path)}
        ctx = self.make_ctx()
        # 每个作业独立中止事件，避免主界面“停止”误伤调度作业
        ctx.abort = threading.Event()
        raw_params = job.get("params") or "{}"
        try:
            job_params = json.loads(raw_params) if isinstance(raw_params, str) else dict(raw_params or {})
        except Exception:
            job_params = {}
        allow_high = bool(job_params.get("allow_high_risk"))
        approved = [str(x) for x in (job_params.get("approved_steps") or [])]
        # 调度作业默认不直接执行高风险动作：进入审批队列；
        # allow_high_risk 表示整条作业被明确授权；approved_steps 表示仅放行已审批的具体步骤。
        def _sched_confirm(title: str, prompt: str) -> bool:
            cur = dict(getattr(ctx, "current_step", {}) or {})
            key = f"{cur.get('index')}:{cur.get('step_id')}"
            if allow_high:
                return True
            if key in approved or str(cur.get("index")) in approved:
                return True
            try:
                ap = self.history.add_approval(
                    job_id=str(job["id"]), job_name=str(job.get("name") or ""),
                    workflow=str(job.get("workflow") or ""),
                    step_index=int(cur.get("index") or 0), step_id=str(cur.get("step_id") or ""),
                    step_name=str(cur.get("step_name") or ""), risk=str(cur.get("risk") or "high"),
                    title=title, prompt=prompt)
                self.log(f"高风险步骤已进入审批队列：{ap.get('id')} · 作业 {job.get('name')} · "
                         f"第 {cur.get('index')} 步 {cur.get('step_name')}", "warn")
            except Exception as e:
                self.log(f"创建审批记录失败：{e}", "error")
            return False

        ctx._confirm = _sched_confirm
        self._aborts[job["id"]] = ctx.abort
        self._active = job["id"]
        self._set_job(job["id"], robot="小莹-调度器")
        try:
            from . import execution_nodes as enodes
            route = enodes.route_workflow(wf, self.cfg)
            if route.backend != "local" and not route.fallback:
                for w in route.warnings:
                    self.log("路由告警：" + w, "warn")
                res = enodes.dispatch(self.cfg, wf, ctx.vars, log=self.log)
                if res.get("backend") != "local":
                    return res
            resume_id = str(job_params.get("resume_run_id") or "")
            resume_state = self.history.resume_state(resume_id) if resume_id else None
            res = Runner(ctx, store=self.history,
                         run_key=f"job:{job.get('workflow')}:{job.get('name')}",
                         trigger="scheduler",
                         idem=bool(job_params.get("idempotency",
                                                  (self.cfg.get("execution") or {}).get("idempotency", True)))).run(
                             wf, resume_state=resume_state)
            try:
                if res.get("run_id"):
                    self.history.attach_run(str(job["id"]), str(res.get("run_id")))
            except Exception:
                pass
        finally:
            self._active = None
            self._aborts.pop(job["id"], None)
        if ctx.abort.is_set():
            res = dict(res or {})
            res["ok"] = False
            res["cancelled"] = True
            res["error"] = "用户取消"
        return res

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            job = self._claim()
            if not job:
                # 空闲退避到 2s 扫一次库；用停止事件等待，置位后能立即退出，不空睡满。
                self._stop.wait(2.0)
                continue
            self.log(f"开始执行作业 {job['name']}（第 {job.get('attempt') or 1} 次）", "ok")
            state, result = "failed", {}
            try:
                result = self.run_job(job)
                if result.get("cancelled"):
                    state = "cancelled"
                elif result.get("ok"):
                    state = "done"
                else:
                    state = "failed"
            except Exception as e:
                result = {"ok": False, "error": str(e)}
                state = "failed"
            payload = json.dumps(result, ensure_ascii=False, default=str)[:20000]
            attempt = int(job.get("attempt") or 1)
            retries = int(job.get("retries") or 0)
            if state == "failed" and attempt <= retries:
                self._set_job(job["id"], state="pending", result=payload, attempt=attempt + 1,
                              finished=_now(), alert=f"第 {attempt} 次失败，自动重试")
                self.log(f"作业 {job['name']} 失败，将在 3 秒后重试（{attempt}/{retries}）", "warn")
                self._stop.wait(3)
                continue
            alert = ""
            if state == "failed":
                alert = str(result.get("error") or result.get("message") or "执行失败")[:300]
            elif state == "cancelled":
                alert = "已取消"
            self._set_job(job["id"], state=state, result=payload, finished=_now(), alert=alert)
            self.log(f"作业 {job['name']} -> {state}", "ok" if state == "done" else "error")

    # ------------------------------------------------------------ 定时计划
    def add_schedule(self, workflow: str, every_minutes: int = 60, name: str = "",
                     params: Optional[Dict[str, Any]] = None, retries: int = 0,
                     daily_time: str = "") -> str:
        sid = uuid.uuid4().hex[:8]
        daily_time = str(daily_time or "").strip()
        if daily_time:
            every_minutes = 0
            nxt = _next_daily_run(daily_time).isoformat(timespec="seconds")
        else:
            every_minutes = max(1, int(every_minutes))
            nxt = (datetime.now() + timedelta(minutes=every_minutes)).isoformat(timespec="seconds")
        self._x(
            "INSERT INTO schedules(id,workflow,every_minutes,next_run,enabled,created,name,params,retries,last_run,last_state,alert,daily_time) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, workflow, every_minutes, nxt, 1, _now(), name or Path(workflow).stem,
             json.dumps(params or {}, ensure_ascii=False), int(retries), "", "", "", daily_time),
        )
        self.log(f"新增定时计划：{name or Path(workflow).stem}，"
                 f"{'每日 ' + daily_time if daily_time else f'每 {every_minutes} 分钟'}", "ok")
        return sid

    def schedules(self) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._q("SELECT * FROM schedules ORDER BY created DESC")]

    def schedule(self, sid: str) -> Optional[Dict[str, Any]]:
        rows = self._q("SELECT * FROM schedules WHERE id=?", (sid,))
        return dict(rows[0]) if rows else None

    def update_schedule(self, sid: str, every_minutes: Optional[int] = None,
                        enabled: Optional[bool] = None, name: Optional[str] = None,
                        retries: Optional[int] = None,
                        params: Optional[Dict[str, Any]] = None,
                        daily_time: Optional[str] = None) -> Dict[str, Any]:
        s = self.schedule(sid)
        if not s:
            return {"ok": False, "message": "计划不存在"}
        fields: Dict[str, Any] = {}
        if daily_time is not None:
            fields["daily_time"] = str(daily_time or "").strip()
            if fields["daily_time"]:
                fields["every_minutes"] = 0
                fields["next_run"] = _next_daily_run(fields["daily_time"]).isoformat(timespec="seconds")
        if every_minutes is not None:
            fields["every_minutes"] = max(1, int(every_minutes))
            fields["next_run"] = (datetime.now() + timedelta(minutes=max(1, int(every_minutes)))).isoformat(timespec="seconds")
        if enabled is not None:
            fields["enabled"] = 1 if enabled else 0
        if name is not None:
            fields["name"] = name
        if retries is not None:
            fields["retries"] = max(0, int(retries))
        if params is not None:
            fields["params"] = json.dumps(params, ensure_ascii=False)
        if fields:
            cols = ", ".join(f"{k}=?" for k in fields)
            self._x(f"UPDATE schedules SET {cols} WHERE id=?", tuple(fields.values()) + (sid,))
        return {"ok": True}

    def delete_schedule(self, sid: str) -> Dict[str, Any]:
        if not self.schedule(sid):
            return {"ok": False, "message": "计划不存在"}
        self._x("DELETE FROM schedules WHERE id=?", (sid,))
        return {"ok": True}

    def run_schedule_now(self, sid: str) -> Dict[str, Any]:
        s = self.schedule(sid)
        if not s:
            return {"ok": False, "message": "计划不存在"}
        jid = self.enqueue(s["workflow"], f"手动-{s.get('name') or Path(s['workflow']).stem}",
                           json.loads(s.get("params") or "{}"), retries=int(s.get("retries") or 0))
        self._x("UPDATE schedules SET last_run=?, last_state=? WHERE id=?", (_now(), "queued", sid))
        return {"ok": True, "job_id": jid}

    def _scheduler_loop(self) -> None:
        while not self._stop.is_set():
            self._last_tick = _now()
            try:
                now = datetime.now()
                for s in self.schedules():
                    if not s.get("enabled"):
                        continue
                    try:
                        nxt = datetime.fromisoformat(str(s["next_run"]))
                    except Exception:
                        nxt = now
                    if nxt <= now:
                        daily_time = str(s.get("daily_time") or "").strip()
                        try:
                            self.enqueue(s["workflow"], f"定时-{s.get('name') or Path(s['workflow']).stem}",
                                         json.loads(s.get("params") or "{}"),
                                         retries=int(s.get("retries") or 0))
                            last_state = "queued"
                        except Exception as e:
                            last_state = f"入队失败：{e}"
                        if daily_time:
                            nxt2 = _next_daily_run(daily_time, now).isoformat(timespec="seconds")
                        else:
                            every = max(1, int(s.get("every_minutes") or 60))
                            nxt2 = (now + timedelta(minutes=every)).isoformat(timespec="seconds")
                        self._x("UPDATE schedules SET next_run=?, last_run=?, last_state=? WHERE id=?",
                                (nxt2, _now(), last_state, s["id"]))
            except Exception:
                pass
            self._stop.wait(15)

    # ------------------------------------------------------------ 生命周期
    def start_worker(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._stop.clear()
        self._worker = threading.Thread(target=self._worker_loop, name="opencore-worker", daemon=True)
        self._worker.start()
        if not (self._scheduler and self._scheduler.is_alive()):
            self._scheduler = threading.Thread(target=self._scheduler_loop, name="opencore-scheduler", daemon=True)
            self._scheduler.start()

    def stop_worker(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------ HTTP
    def start_http(self) -> str:
        if self._http:
            return self.url
        host = str(self.cfg.get("opencore", {}).get("host", "127.0.0.1"))
        port = int(self.cfg.get("opencore", {}).get("port", 8765))
        core = self

        class Handler(BaseHTTPRequestHandler):
            def _json(self, obj: Any, code: int = 200) -> None:
                body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

            def _parts(self):
                return [p for p in urlparse(self.path).path.split("/") if p]

            def do_GET(self):
                parts = self._parts()
                if self.path in ("/api/health", "/health"):
                    return self._json({"status": "ok", "engine": "OpenCore", "time": _now(),
                                       "stats": core.stats()})
                if parts == ["api", "stats"]:
                    return self._json(core.stats())
                if parts == ["api", "robots"]:
                    return self._json(core.robots())
                if parts == ["api", "jobs"]:
                    return self._json(core.jobs(100))
                if len(parts) == 3 and parts[:2] == ["api", "jobs"]:
                    j = core.job(parts[2])
                    return self._json(j or {"error": "not found"}, 200 if j else 404)
                if parts == ["api", "schedules"]:
                    return self._json(core.schedules())
                if len(parts) == 3 and parts[:2] == ["api", "schedules"]:
                    j = core.schedule(parts[2])
                    return self._json(j or {"error": "not found"}, 200 if j else 404)
                return self._json({"error": "unknown endpoint"}, 404)

            def _body(self) -> Dict[str, Any]:
                try:
                    length = int(self.headers.get("Content-Length", 0))
                    return json.loads(self.rfile.read(length) or b"{}")
                except Exception:
                    return {}

            def do_POST(self):
                parts = self._parts()
                body = self._body()
                if parts == ["api", "jobs"]:
                    wf = body.get("workflow") or ""
                    if not wf:
                        return self._json({"error": "workflow 必填"}, 400)
                    jid = core.enqueue(wf, body.get("name", ""), body.get("params") or {},
                                       retries=body.get("retries"))
                    return self._json({"job_id": jid})
                if len(parts) == 4 and parts[:2] == ["api", "jobs"]:
                    action = parts[3]
                    if action == "cancel":
                        return self._json(core.cancel_job(parts[2]))
                    if action == "retry":
                        return self._json(core.retry_job(parts[2]))
                if parts == ["api", "schedules"]:
                    wf = body.get("workflow") or ""
                    if not wf:
                        return self._json({"error": "workflow 必填"}, 400)
                    sid = core.add_schedule(wf, int(body.get("every_minutes", 60)),
                                            body.get("name", ""), body.get("params") or {},
                                            int(body.get("retries", 0)))
                    return self._json({"schedule_id": sid})
                if len(parts) == 3 and parts[:2] == ["api", "schedules"]:
                    return self._json(core.update_schedule(
                        parts[2], every_minutes=body.get("every_minutes"),
                        enabled=body.get("enabled"), name=body.get("name"),
                        retries=body.get("retries")))
                if len(parts) == 4 and parts[:2] == ["api", "schedules"] and parts[3] == "run":
                    return self._json(core.run_schedule_now(parts[2]))
                return self._json({"error": "unknown endpoint"}, 404)

            def do_DELETE(self):
                parts = self._parts()
                if len(parts) == 3 and parts[:2] == ["api", "jobs"]:
                    return self._json(core.delete_job(parts[2]))
                if len(parts) == 3 and parts[:2] == ["api", "schedules"]:
                    return self._json(core.delete_schedule(parts[2]))
                return self._json({"error": "unknown endpoint"}, 404)

        try:
            self._http = ThreadingHTTPServer((host, port), Handler)
        except OSError as e:
            self.log(f"OpenCore 端口占用：{e}", "warn")
            return ""
        threading.Thread(target=self._http.serve_forever, name="opencore-http", daemon=True).start()
        self.log(f"OpenCore API 已启动：{self.url}/api/health", "ok")
        return self.url

    @property
    def url(self) -> str:
        host = str(self.cfg.get("opencore", {}).get("host", "127.0.0.1"))
        port = int(self.cfg.get("opencore", {}).get("port", 8765))
        return f"http://{host}:{port}"

    def close(self) -> None:
        self._stop.set()
        if self._http:
            try:
                self._http.shutdown()
                self._http.server_close()
            except Exception:
                pass
            self._http = None
        # 收口后台线程：join 带超时，正在跑的作业由 daemon 线程随进程退出兜底，不阻塞关闭。
        for t in (self._worker, self._scheduler):
            try:
                if t and t.is_alive():
                    t.join(timeout=2.0)
            except Exception:
                pass
        try:
            self.history.close()
        except Exception:
            pass
        try:
            self._conn.close()
        except Exception:
            pass
