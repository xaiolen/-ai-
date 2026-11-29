# -*- coding: utf-8 -*-
"""执行节点路由：本地 / 云端 GitHub Actions / 自建 Windows 节点。

设计原则（解决 A+B 冲突）：
1. 一条流程只选一个执行后端，绝不在 A、B 同时跑同一条流程；
2. 含桌面/Office/AI 看屏的流程强制走 Windows 节点；
3 纯数据/文件/HTTP 流程才允许走云端；
4. Windows 节点用本地文件锁串行化，避免两个任务抢同一桌面；
5. 节点不可用时按配置回退本地，并明确告警，不伪造成功。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / "runtime"

# 依赖真实桌面/Office 的指令前缀（必须走 Windows）
DESKTOP_PREFIXES = (
    "win32.", "ai.operation_screen.", "ocr.", "image.", "mouse.", "keyboard.",
    "dialog.", "hotkey.", "system.run_or_open",
)
OFFICE_PREFIXES = ("excel.", "word.")
BROWSER_PREFIXES = ("web.",)
CLOUD_PREFIXES = (
    "file.", "dir.", "text.", "list.", "dictionary.", "json.", "base64.", "csv.",
    "xzip.", "datetime.", "database.", "programing.databook.", "system.run_dos_command",
    "process.", "workqueue.", "http.", "web_service.",
)

# 小莹原生步骤类型（非 yingdao_run）
DESKTOP_OPS = {
    "click_at", "move_mouse", "mouse_pos", "scroll", "type_text", "hotkey",
    "screenshot", "image_click", "ocr_region", "activate_window", "close_window",
    "read_excel", "write_excel", "fill_form", "extract_data", "captcha", "pick_date",
    "run_program", "read_clipboard", "write_clipboard", "click_text", "input_text",
}
CLOUD_OPS = {"browser_open", "browser_eval", "browser_close", "open_url", "table_from_json"}


def defaults() -> Dict[str, Any]:
    return {
        "mode": "local",              # local | auto | windows | cloud
        "fallback_local": True,
        "windows": {
            "enabled": False,
            "url": "",
            "token": "",
            "timeout": 1800,
            "poll_interval": 1.0,
            "require_signature": True,
            "tls_verify": True,
            "tls_ca": "",
        },
        "github": {
            "enabled": False,
            "repo": "",               # owner/repo
            "workflow": "xiaoying-task.yml",
            "ref": "main",
            "token": "",
            "timeout": 1800,
            "artifact": "xiaoying-result",
        },
        "concurrency": {
            "single_windows_task": True,
            "lock_dir": "runtime/execution_locks",
            "stale_seconds": 7200,
        },
    }


def merged(cfg: Dict[str, Any]) -> Dict[str, Any]:
    base = defaults()
    user = cfg.get("execution") or {}
    for k, v in user.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            base[k] = {**base[k], **v}
        else:
            base[k] = v
    return base


@dataclass
class Route:
    backend: str                      # local | windows | cloud
    reason: str
    counts: Dict[str, int] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    fallback: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _step_block(step: Any) -> str:
    try:
        if getattr(step, "type", "") == "yingdao_run":
            return str((getattr(step, "params", {}) or {}).get("block") or "")
        return str(getattr(step, "type", "") or "")
    except Exception:
        return ""


def classify_step(step: Any) -> str:
    """返回 windows / cloud / pure。"""
    block = _step_block(step)
    stype = str(getattr(step, "type", "") or "")
    if stype != "yingdao_run" and stype in DESKTOP_OPS:
        return "windows"
    if stype == "yingdao_run":
        if block.startswith(DESKTOP_PREFIXES) or block.startswith(OFFICE_PREFIXES):
            return "windows"
        if block.startswith(BROWSER_PREFIXES):
            return "cloud"
        if block.startswith(CLOUD_PREFIXES):
            return "pure"
        return "windows"  # 未知指令按最保守处理
    if stype in CLOUD_OPS:
        return "cloud"
    return "pure"


def route_workflow(wf: Any, cfg: Dict[str, Any], force: Optional[str] = None) -> Route:
    ec = merged(cfg)
    mode = str(force or ec.get("mode") or "local").lower()
    counts = {"windows": 0, "cloud": 0, "pure": 0}
    for s in getattr(wf, "steps", []) or []:
        counts[classify_step(s)] += 1
    win_on = bool(ec["windows"].get("enabled"))
    gh_on = bool(ec["github"].get("enabled"))
    warnings: List[str] = []

    if mode == "local":
        return Route("local", "手动指定本地执行", counts)

    need_windows = counts["windows"] > 0
    if mode == "windows" or (mode == "auto" and need_windows):
        if win_on and ec["windows"].get("url"):
            why = "含桌面/Office/看屏步骤，必须走 Windows 节点" if need_windows else "手动指定 Windows 节点"
            return Route("windows", why, counts)
        msg = "流程需要 Windows 节点，但未配置可用节点"
        if ec.get("fallback_local", True):
            warnings.append(msg + "，已回退本地")
            return Route("local", msg, counts, warnings, fallback=True)
        warnings.append(msg)
        return Route("windows", msg, counts, warnings)

    if mode == "cloud" or mode == "auto":
        if need_windows:
            msg = "流程含桌面/Office 步骤，不能走云端"
            warnings.append(msg)
            if win_on and ec["windows"].get("url"):
                return Route("windows", msg + "，已强制改走 Windows 节点", counts, warnings)
            if ec.get("fallback_local", True):
                warnings.append("未配置 Windows 节点，已回退本地（云端模式不生效）")
                return Route("local", msg + "，已回退本地", counts, warnings, fallback=True)
            return Route("windows", msg + "，且未配置 Windows 节点", counts, warnings)
        if gh_on and ec["github"].get("repo"):
            return Route("cloud", "纯数据/网页流程，走 GitHub Actions 云端", counts)
        msg = "未配置 GitHub Actions，纯任务仍走本地"
        if ec.get("fallback_local", True):
            warnings.append(msg)
            return Route("local", msg, counts, warnings, fallback=True)
        return Route("cloud", msg, counts, warnings)

    return Route("local", f"未知模式 {mode}，回退本地", counts)


def _node_key(url: str) -> str:
    return hashlib.sha1(url.rstrip("/").encode("utf-8")).hexdigest()[:12]


class NodeLock:
    """跨进程文件锁：同一个 Windows 节点同时只允许一个任务。"""

    def __init__(self, cfg: Dict[str, Any], node_url: str, task_id: str):
        ec = merged(cfg)
        d = Path(ec["concurrency"].get("lock_dir") or "runtime/execution_locks")
        if not d.is_absolute():
            d = ROOT / d
        self.dir = d
        self.path = d / f"win-{_node_key(node_url)}.lock"
        self.task_id = task_id
        self.stale = int(ec["concurrency"].get("stale_seconds") or 7200)
        self.token = uuid.uuid4().hex
        self._stop = threading.Event()
        self._hb: Optional[threading.Thread] = None

    def acquire(self) -> Tuple[bool, str]:
        self.dir.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                old = json.loads(self.path.read_text(encoding="utf-8"))
                age = time.time() - float(old.get("ts") or 0)
                if age < self.stale:
                    return False, f"Windows 节点忙：{old.get('task_id')} 已占用 {int(age)}s"
            except Exception:
                pass
            try:
                self.path.unlink()
            except Exception:
                return False, "旧锁无法清理，请检查 " + str(self.path)
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, json.dumps({"task_id": self.task_id, "pid": os.getpid(),
                                     "token": self.token, "ts": time.time()},
                                    ensure_ascii=False).encode("utf-8"))
            os.close(fd)
            self.start_heartbeat()
            return True, "ok"
        except FileExistsError:
            return False, "Windows 节点忙（锁竞争）"
        except Exception as e:
            return False, f"加锁失败：{e}"

    def start_heartbeat(self) -> None:
        if self._hb and self._hb.is_alive():
            return
        self._stop.clear()
        self._hb = threading.Thread(target=self._heartbeat_loop, daemon=True,
                                    name="xiaoying-node-lock-hb")
        self._hb.start()

    def _heartbeat_loop(self) -> None:
        interval = max(5, min(60, self.stale // 3))
        while not self._stop.wait(interval):
            try:
                cur = json.loads(self.path.read_text(encoding="utf-8"))
                if cur.get("token") != self.token:
                    return
                cur["ts"] = time.time()
                self.path.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
            except Exception:
                return

    def release(self) -> None:
        self._stop.set()
        try:
            if self.path.exists():
                cur = json.loads(self.path.read_text(encoding="utf-8"))
                if cur.get("token") == self.token:
                    self.path.unlink()
        except Exception:
            pass


class NodeError(RuntimeError):
    pass


def _requests():
    try:
        import requests
        return requests
    except Exception as e:
        raise NodeError(f"缺少 requests：{e}")


def _node_headers(node: Dict[str, Any], method: str, path: str, body: bytes = b"") -> Dict[str, str]:
    from . import node_security as ns
    token = str(node.get("token") or "")
    headers = {"Authorization": "Bearer " + token}
    if token and bool(node.get("require_signature", True)):
        headers.update(ns.sign_headers(token, method, path, body))
    return headers


def _node_verify(node: Dict[str, Any]):
    from . import node_security as ns
    return ns.make_client_ssl(bool(node.get("tls_verify", True)), str(node.get("tls_ca") or ""))


def check_windows_node(cfg: Dict[str, Any], timeout: int = 6) -> Dict[str, Any]:
    ec = merged(cfg)["windows"]
    url = str(ec.get("url") or "").rstrip("/")
    if not url:
        return {"ok": False, "message": "未配置 Windows 节点 URL"}
    try:
        r = _requests().get(url + "/health", timeout=timeout,
                            headers=_node_headers(ec, "GET", "/health", b""),
                            verify=_node_verify(ec))
        data = r.json() if "json" in str(r.headers.get("content-type", "")) else {}
        return {"ok": r.ok, "status": r.status_code, "data": data}
    except Exception as e:
        return {"ok": False, "message": str(e)}


def check_github(cfg: Dict[str, Any], timeout: int = 10) -> Dict[str, Any]:
    ec = merged(cfg)["github"]
    repo = str(ec.get("repo") or "")
    token = str(ec.get("token") or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "")
    if not repo or "/" not in repo:
        return {"ok": False, "message": "repo 需为 owner/repo"}
    if not token:
        return {"ok": False, "message": "未配置 GitHub Token"}
    try:
        r = _requests().get(f"https://api.github.com/repos/{repo}/actions/workflows",
                            headers={"Authorization": "Bearer " + token,
                                     "Accept": "application/vnd.github+json"}, timeout=timeout)
        if not r.ok:
            return {"ok": False, "status": r.status_code, "message": r.text[:200]}
        return {"ok": True, "workflows": [w.get("name") for w in (r.json().get("workflows") or [])]}
    except Exception as e:
        return {"ok": False, "message": str(e)}


def _poll_windows(url: str, node: Dict[str, Any], job_id: str, timeout: int, interval: float,
                  log=None) -> Dict[str, Any]:
    req = _requests()
    deadline = time.time() + timeout
    path = f"/runs/{job_id}"
    while time.time() < deadline:
        r = req.get(f"{url}{path}",
                    headers=_node_headers(node, "GET", path, b""),
                    verify=_node_verify(node), timeout=15)
        if not r.ok:
            raise NodeError(f"查询任务失败 HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
        status = str(data.get("status") or "")
        if log:
            log(f"Windows 节点任务 {job_id}：{status}")
        if status in ("done", "failed", "cancelled"):
            return data
        time.sleep(interval)
    raise NodeError(f"Windows 节点任务超时（{timeout}s）")


def submit_windows(cfg: Dict[str, Any], wf: Any, variables: Dict[str, Any],
                   log=None) -> Dict[str, Any]:
    ec = merged(cfg)
    node = ec["windows"]
    url = str(node.get("url") or "").rstrip("/")
    token = str(node.get("token") or "")
    if not url:
        raise NodeError("未配置 Windows 节点 URL")
    task_id = "xy-" + uuid.uuid4().hex[:12]
    lock = NodeLock(cfg, url, task_id)
    if ec["concurrency"].get("single_windows_task", True):
        ok, msg = lock.acquire()
        if not ok:
            raise NodeError(msg)
    try:
        if log:
            log(f"提交 Windows 节点：{task_id}")
        payload = {
            "task_id": task_id,
            "workflow": wf.to_dict(),
            "variables": _safe_vars(variables),
        }
        try:
            from .selector_store import get_store
            payload["selectors"] = get_store().bundle()
        except Exception:
            pass
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = _node_headers(node, "POST", "/run", raw)
        headers["Content-Type"] = "application/json; charset=utf-8"
        r = _requests().post(url + "/run", data=raw, headers=headers,
                             verify=_node_verify(node), timeout=30)
        if not r.ok:
            raise NodeError(f"提交失败 HTTP {r.status_code}: {r.text[:300]}")
        job_id = str((r.json() or {}).get("job_id") or task_id)
        data = _poll_windows(url, node, job_id, int(node.get("timeout") or 1800),
                             float(node.get("poll_interval") or 1.0), log)
        data["task_id"] = task_id
        data.setdefault("results", (data.get("result") or {}).get("results") or [])
        try:
            bundle = data.get("selectors") or (data.get("result") or {}).get("selectors")
            if bundle:
                from .selector_store import get_store
                m = get_store().merge_bundle(bundle)
                if log and (m.get("merged") or m.get("added")):
                    log(f"选择器回传合并：更新 {m.get('merged', 0)}，新增 {m.get('added', 0)}")
        except Exception as e:
            if log:
                log(f"选择器回传合并失败：{e}")
        if not data.get("ok") and not data.get("error"):
            data["error"] = (data.get("result") or {}).get("error") or data.get("status") or "节点执行失败"
        return data
    finally:
        if ec["concurrency"].get("single_windows_task", True):
            lock.release()


def submit_github(cfg: Dict[str, Any], wf: Any, variables: Dict[str, Any],
                  log=None) -> Dict[str, Any]:
    ec = merged(cfg)
    gh = ec["github"]
    repo = str(gh.get("repo") or "")
    token = str(gh.get("token") or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "")
    if not repo or not token:
        raise NodeError("GitHub Actions 未配置 repo/token")
    task_id = "xy-" + uuid.uuid4().hex[:10]
    payload = {
        "task_id": task_id,
        "workflow": wf.to_dict(),
        "variables": _safe_vars(variables),
    }
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(raw) > 40000:
        raise NodeError("流程 payload 超过 40KB（base64 后接近 GitHub 输入上限），请拆分流程或改用 Windows 节点")
    req = _requests()
    headers = {"Authorization": "Bearer " + token,
               "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    started = time.time()
    r = req.post(
        f"https://api.github.com/repos/{repo}/actions/workflows/{gh.get('workflow')}/dispatches",
        json={"ref": gh.get("ref") or "main",
              "inputs": {"task_id": task_id, "payload_b64": base64.b64encode(raw).decode()}},
        headers=headers, timeout=30)
    if not r.ok:
        raise NodeError(f"触发 GitHub Actions 失败 HTTP {r.status_code}: {r.text[:300]}")
    if log:
        log(f"已触发 GitHub Actions：{task_id}，等待运行…")

    run = None
    deadline = time.time() + int(gh.get("timeout") or 1800)
    while time.time() < deadline:
        rr = req.get(f"https://api.github.com/repos/{repo}/actions/runs",
                     params={"per_page": 20, "event": "workflow_dispatch"}, headers=headers, timeout=30)
        if not rr.ok:
            raise NodeError(f"查询 runs 失败 HTTP {rr.status_code}: {rr.text[:200]}")
        for item in (rr.json().get("runs") or []):
            title = str(item.get("display_title") or item.get("name") or "")
            created = str(item.get("created_at") or "")
            if task_id in title or (created and _iso_ts(created) >= started - 5):
                run = item
                break
        if run:
            break
        time.sleep(2)
    if not run:
        raise NodeError("GitHub Actions 未找到本次运行（检查 workflow 是否支持 workflow_dispatch）")

    run_id = int(run.get("id"))
    while time.time() < deadline:
        rr = req.get(f"https://api.github.com/repos/{repo}/actions/runs/{run_id}",
                     headers=headers, timeout=30)
        if rr.ok:
            run = rr.json()
            if run.get("status") == "completed":
                break
            if log:
                log(f"GitHub Actions：{run.get('status')}")
        time.sleep(3)
    conclusion = str((run or {}).get("conclusion") or "")
    artifacts = req.get(f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/artifacts",
                        headers=headers, timeout=30)
    result = {"task_id": task_id, "status": "done" if conclusion == "success" else "failed",
              "ok": conclusion == "success", "run_url": (run or {}).get("html_url"),
              "conclusion": conclusion, "backend": "cloud", "rows": [], "results": []}
    if artifacts.ok:
        want = str(gh.get("artifact") or "xiaoying-result")
        for a in (artifacts.json().get("artifacts") or []):
            if a.get("name") == want:
                z = req.get(a.get("archive_download_url"), headers=headers, timeout=60)
                if z.ok:
                    result["artifact"] = _extract_zip(z.content, task_id)
                    data = _load_result_json(result["artifact"])
                    if data:
                        result.update({k: data[k] for k in ("rows", "results", "variables", "ok") if k in data})
                break
    return result


def _iso_ts(s: str) -> float:
    try:
        from datetime import datetime
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _extract_zip(content: bytes, task_id: str) -> str:
    import zipfile
    import io
    out = RUNTIME / "remote" / task_id
    out.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        z.extractall(out)
    return str(out)


def _load_result_json(folder: str) -> Dict[str, Any]:
    p = Path(folder)
    for f in p.rglob("result.json"):
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _safe_vars(v: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k, val in (v or {}).items():
        if k.startswith("__"):
            continue
        try:
            json.dumps(val, ensure_ascii=False)
            out[k] = val
        except Exception:
            out[k] = str(val)
    return out


def dispatch(cfg: Dict[str, Any], wf: Any, variables: Dict[str, Any],
             log=None, force: Optional[str] = None) -> Dict[str, Any]:
    """按路由提交任务；本地返回 {'backend':'local'} 由调用方自己跑。"""
    route = route_workflow(wf, cfg, force=force)
    if log:
        for w in route.warnings:
            log("路由告警：" + w, "warn")
        log(f"执行节点：{route.backend}（{route.reason}）")
    if route.backend == "local":
        return {"backend": "local", "ok": True, "route": route.to_dict()}
    if route.backend == "windows":
        r = submit_windows(cfg, wf, variables, log)
        r.setdefault("backend", "windows")
    else:
        r = submit_github(cfg, wf, variables, log)
        r.setdefault("backend", "cloud")
    r["route"] = route.to_dict()
    return r
