# -*- coding: utf-8 -*-
"""小莹执行节点（Windows 版）。

在需要跑桌面/Office 的 Windows 机器上运行：

    py\\python.exe scripts\\xiaoying_node_agent.py --port 8790 --token 你的令牌

注意：必须用“已登录桌面用户”的身份启动，不能装成 Session 0 的系统服务，
否则 UIA / Office COM / 截屏都会失败。

接口：
    GET  /health
    POST /run       {task_id, workflow, variables}
    GET  /runs/<id>
    POST /cancel/<id>
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import sys
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from xiaoying.config import load_config
from xiaoying.ops import Ctx
from xiaoying.workflow import Runner, Workflow
from xiaoying import node_security as ns

JOBS = {}
JOBS_LOCK = threading.Lock()
TOKEN = ""
ALLOW = ns.IPAllowList()
NONCES = ns.NonceCache()
REQUIRE_SIG = True
TLS_ENABLED = False


def _jsonable(v, depth=0):
    if depth > 4:
        return str(v)
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, dict):
        return {str(k): _jsonable(x, depth + 1) for k, x in list(v.items())[:200]}
    if isinstance(v, (list, tuple, set)):
        return [_jsonable(x, depth + 1) for x in list(v)[:500]]
    return str(v)


def _run_job(job_id: str, wf_dict: dict, variables: dict, selectors: dict = None):
    ctx = Ctx(load_config(), log=lambda m, lv="info": _log(job_id, m, lv))
    ctx.vars.update(variables or {})
    if selectors:
        try:
            from xiaoying.selector_store import get_store
            n = get_store().replace_bundle(selectors)
            _log(job_id, f"已载入主控选择器包：{n} 条")
        except Exception as e:
            _log(job_id, f"选择器包载入失败：{e}", "warn")
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        job["status"] = "running"
        job["started_at"] = time.time()
        job["ctx"] = ctx
    try:
        wf = Workflow(name=wf_dict.get("name") or "远程任务")
        from xiaoying.workflow import Step
        wf.steps = [Step.from_dict(s) for s in (wf_dict.get("steps") or [])]
        result = Runner(ctx, on_step=lambda i, s, r: _log(job_id, f"{s.display()} → {r.message}",
                                                          "ok" if r.ok else "error")).run(wf)
        rows = []
        for v in ctx.vars.values():
            if isinstance(v, list) and v and isinstance(v[0], dict) and len(v) > 1:
                rows = v
                break
        with JOBS_LOCK:
            job = JOBS[job_id]
            job["status"] = "done"
            job["ok"] = bool(result.get("ok"))
            job["result"] = result
            job["rows"] = _jsonable(rows)
            job["variables"] = _jsonable(ctx.vars)
            job["finished_at"] = time.time()
            try:
                from xiaoying.selector_store import get_store
                job["selectors"] = get_store().bundle()
            except Exception:
                pass
    except Exception:
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if job:
                job["status"] = "failed"
                job["ok"] = False
                job["error"] = traceback.format_exc(limit=4)
                job["finished_at"] = time.time()


def _log(job_id: str, msg: str, level: str = "info"):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is not None:
            job["logs"].append({"t": time.time(), "level": level, "msg": msg})
            job["logs"] = job["logs"][-500:]


def _start(task_id: str, wf_dict: dict, variables: dict, selectors: dict = None) -> str:
    with JOBS_LOCK:
        if any(j["status"] in ("running", "queued") for j in JOBS.values()):
            raise RuntimeError("节点忙：已有任务在运行，本节点串行执行")
        jid = task_id or ("job-" + uuid.uuid4().hex[:10])
        if jid in JOBS and JOBS[jid].get("status") in ("running", "queued"):
            raise RuntimeError(f"任务 {jid} 已在运行，拒绝重复提交")
        JOBS[jid] = {"task_id": jid, "status": "queued", "ok": None,
                     "logs": [], "created_at": time.time()}
    threading.Thread(target=_run_job, args=(jid, wf_dict, variables, selectors),
                     daemon=True).start()
    return jid


def _snapshot(job: dict) -> dict:
    out = {k: v for k, v in job.items() if k != "ctx"}
    out["logs"] = list(job.get("logs") or [])[-80:]
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "XiaoyingNode/1.1"
    _raw_body = b""

    def log_message(self, fmt, *args):
        sys.stderr.write("[node] " + (fmt % args) + "\n")

    def _client_ip(self) -> str:
        return str((self.client_address or ("", 0))[0])

    def _auth(self, body: bytes = b"") -> bool:
        ip = self._client_ip()
        if not ALLOW.allowed(ip):
            self._send(403, {"ok": False, "error": f"IP {ip} 不在白名单"})
            return False
        ok, msg = ns.verify_request(self.headers, self.command, self.path, body, TOKEN,
                                    NONCES, require_signature=REQUIRE_SIG)
        if not ok:
            self._send(401, {"ok": False, "error": msg})
            return False
        return True

    def _send(self, code: int, data: dict):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 20 * 1024 * 1024:
            raise ValueError("body too large")
        return self.rfile.read(n) if n else b""

    def _body(self) -> dict:
        return json.loads(self._raw_body.decode("utf-8") or "{}")

    def do_GET(self):
        if not self._auth(b""):
            return
        if self.path == "/health":
            return self._send(200, {
                "ok": True, "host": socket.gethostname(), "platform": platform.platform(),
                "python": sys.version.split()[0], "pid": os.getpid(),
                "jobs": len(JOBS), "busy": any(j["status"] in ("running", "queued") for j in JOBS.values()),
                "tls": TLS_ENABLED, "signature": "required" if (TOKEN and REQUIRE_SIG) else "off",
                "allow": ALLOW.describe(),
                "hint": "桌面节点需以登录用户身份运行，勿装成 Session 0 服务",
            })
        if self.path.startswith("/runs/"):
            jid = self.path.split("/runs/", 1)[1].split("?")[0]
            with JOBS_LOCK:
                job = JOBS.get(jid)
                if not job:
                    return self._send(404, {"ok": False, "error": "job not found"})
                return self._send(200, _snapshot(job))
        return self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        try:
            self._raw_body = self._read_body()
        except Exception as e:
            return self._send(400, {"ok": False, "error": str(e)})
        if not self._auth(self._raw_body):
            return
        if self.path == "/run":
            try:
                body = self._body()
                wf = body.get("workflow") or {}
                if not wf.get("steps"):
                    return self._send(400, {"ok": False, "error": "workflow.steps 为空"})
                jid = _start(str(body.get("task_id") or ""), wf, body.get("variables") or {},
                             body.get("selectors") or {})
                return self._send(200, {"ok": True, "job_id": jid, "status": "queued"})
            except Exception as e:
                return self._send(400, {"ok": False, "error": str(e)})
        if self.path.startswith("/cancel/"):
            jid = self.path.split("/cancel/", 1)[1].split("?")[0]
            with JOBS_LOCK:
                job = JOBS.get(jid)
                if not job:
                    return self._send(404, {"ok": False, "error": "job not found"})
                ctx = job.get("ctx")
                if ctx is not None:
                    ctx.abort.set()
                job["status"] = "cancelled"
                job["ok"] = False
            return self._send(200, {"ok": True, "job_id": jid})
        return self._send(404, {"ok": False, "error": "not found"})


def main():
    global TOKEN, ALLOW, REQUIRE_SIG, TLS_ENABLED
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8790)
    p.add_argument("--token", default=os.environ.get("XIAOYING_NODE_TOKEN") or "")
    p.add_argument("--allow-ip", action="append", default=[],
                   help="允许的 IP/CIDR，可重复；默认仅本机 + 同 token 客户端")
    p.add_argument("--allow-local", action="store_true", default=True)
    p.add_argument("--no-signature", action="store_true",
                   help="关闭 HMAC 请求签名（不推荐；仅兼容老客户端）")
    p.add_argument("--tls-cert", default="", help="TLS 证书 PEM 路径（可选）")
    p.add_argument("--tls-key", default="", help="TLS 私钥 PEM 路径（可选）")
    p.add_argument("--allow-insecure", action="store_true",
                   help="允许无 token 绑定非本机地址（强烈不推荐）")
    args = p.parse_args()
    TOKEN = args.token
    REQUIRE_SIG = not args.no_signature
    ALLOW = ns.IPAllowList(args.allow_ip, allow_local=args.allow_local)
    if not TOKEN:
        if not args.allow_insecure and str(args.host) not in ("127.0.0.1", "localhost", "::1"):
            print("[error] 绑定非本机地址必须设置 --token；如确需无 token，加 --allow-insecure")
            sys.exit(2)
        print("[warn] 未设置 --token；仅允许本机访问，局域网不可用")
    if bool(args.tls_cert) != bool(args.tls_key):
        print("[error] --tls-cert 与 --tls-key 必须同时提供")
        sys.exit(2)
    ctx = None
    if args.tls_cert and args.tls_key:
        try:
            ctx = ns.make_server_ssl(args.tls_cert, args.tls_key)
            TLS_ENABLED = True
        except Exception as e:
            print(f"[error] TLS 证书加载失败：{e}")
            sys.exit(2)

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    if ctx is not None:
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    scheme = "https" if TLS_ENABLED else "http"
    print(f"[node] 小莹执行节点已启动 {scheme}://{args.host}:{args.port}  "
          f"token={'有' if TOKEN else '无'}  签名={'开' if REQUIRE_SIG and TOKEN else '关'}")
    print(f"[node] IP 白名单：{ALLOW.describe()}")
    print("[node] 桌面自动化请用登录用户会话启动；不要装成 Session 0 服务")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[node] 停止")


if __name__ == "__main__":
    main()
