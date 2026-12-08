# -*- coding: utf-8 -*-
"""小莹本地 JSON 网关（纯标准库，无需 FastAPI）。

默认 127.0.0.1:8766，给 SDK / Robot Framework / 外部 RPA 调用：
  GET  /api/health
  GET  /api/profiles
  POST /api/profiles/activate
  POST /api/profiles/test
  POST /api/cua/ground
  POST /api/cua/extract
  POST /api/cua/decide
  POST /api/cua/action
  POST /api/cua/run
  POST /api/nodes/run
  POST /api/workflows/run
  POST /api/ocr

安全边界：
- 只绑定 127.0.0.1；
- 执行桌面动作的接口需要 gateway.allow_desktop_actions=True；
- 如果 runtime/gateway_token.txt 存在，请求头必须带 X-Xiaoying-Token；
- 不在响应里回传 API Key。
"""
from __future__ import annotations

import base64
import io
import json
import os
import secrets
import subprocess
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from PIL import Image

from .action_protocol import parse as parse_action, validate as validate_action, execute as execute_action
from .config import ROOT
from . import __version__
from . import swallow
from .ops import Ctx, run_op
from .screen import Shot, capture
from .vision import LLM, OCR
from . import secret_vault

MAX_STEPS = 50


def _mask_key(v: str) -> str:
    s = str(v or "")
    if not s:
        return ""
    if len(s) <= 4:
        return "***"
    return s[:2] + "***" + s[-2:]


def _profile_public(prof: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in prof.items() if k not in ("api_key", "endpoints")}
    endpoints = {}
    for task, ep in (prof.get("endpoints") or {}).items():
        endpoints[task] = {
            "base_url": ep.get("base_url"),
            "model": ep.get("model"),
            "timeout": ep.get("timeout"),
            "api_key": _mask_key(str(ep.get("api_key", ""))),
        }
    out["endpoints"] = endpoints
    return out


class ImageCtx(Ctx):
    """用一张传入图片代替实时截屏，供提取/定位接口使用。"""

    def __init__(self, cfg: Dict[str, Any], image: Image.Image, log=None):
        super().__init__(cfg, log=log)
        self._image = image

    def shot(self, region=None) -> Shot:
        return Shot(self._image, 0, 0, self._image.width, self._image.height)


def _decode_image(body: Dict[str, Any]) -> Image.Image:
    b64 = body.get("image_b64") or body.get("image")
    if b64:
        s = str(b64)
        if "," in s and s.strip().lower().startswith("data:"):
            s = s.split(",", 1)[1]
        raw = base64.b64decode(s)
        return Image.open(io.BytesIO(raw)).convert("RGB")
    path = body.get("image_path")
    if path:
        p = Path(str(path)).resolve()
        if ROOT.resolve() not in p.parents and p != ROOT.resolve():
            raise ValueError("image_path 只能指向程序目录内的文件")
        return Image.open(p).convert("RGB")
    raise ValueError("需要 image_b64 或 image_path")


def _strict_bool(v: Any) -> bool:
    """危险开关严格解析：只有明确真值才开，脏字符串/空值一律按关处理。

    不能用 bool()：配置里写成字符串 "false" 时 bool("false")=True，会把危险动作
    静默打开。这里只认布尔 / 非零数值 / true|1|on|yes|开。
    """
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    return str(v or "").strip().lower() in ("true", "1", "on", "yes", "开")


class GatewayServer:
    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg
        gw = cfg.get("gateway") or {}
        self.host = str(gw.get("host") or "127.0.0.1")
        self.port = int(gw.get("port") or 8766)
        self.allow_actions = _strict_bool(gw.get("allow_desktop_actions", False))
        # 浏览器 eval 默认关闭：它等于「拿到 token 就能在本机浏览器里执行任意脚本」，
        # 同源可以读页面里的一切。只在明确需要调试时开，且必须带 token。
        self.allow_eval = _strict_bool(gw.get("allow_browser_eval", False))
        self.max_body = int(gw.get("max_body_mb", 12)) * 1024 * 1024
        token_file = Path(cfg.get("_path", ROOT / "config.json")).parent / str(
            gw.get("token_file") or "runtime/gateway_token.txt")
        self.token_file = token_file
        self.token = ""
        self.httpd: Optional[ThreadingHTTPServer] = None
        self.thread: Optional[threading.Thread] = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> str:
        if self.httpd:
            return self.url
        # token 始终存在；allow_actions 只控制桌面动作，不控制鉴权。
        self.token = self._load_or_create_token()
        if not self.token:
            self.allow_actions = False
        gateway = self

        class Handler(_Handler):
            server_ref = gateway

        # 首选端口被占用时，向后顺延最多 5 个端口；都绑不上再抛可读错误。
        last_err: Optional[Exception] = None
        for offset in range(6):
            candidate = self.port + offset
            try:
                self.httpd = ThreadingHTTPServer((self.host, candidate), Handler)
                self.port = candidate
                break
            except OSError as exc:
                last_err = exc
                self.httpd = None
        if self.httpd is None:
            raise RuntimeError(
                "网关端口 %d 绑定失败（可能被占用）：%s" % (self.port, last_err))
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       name="xiaoying-gateway", daemon=True)
        self.thread.start()
        # 绑定成功后再记日志，端口顺延情况下写真实端口。
        try:
            from . import app_log
            if self.allow_actions:
                app_log.record("warn", "gateway", None,
                               "gateway.allow_desktop_actions 已开启：任何持有 token 的本机程序"
                               "都能让电脑点鼠标、敲键盘。用完请关掉。")
            if self.allow_eval:
                app_log.record("warn", "gateway", None,
                               "gateway.allow_browser_eval 已开启：/api/browser/eval 可以执行任意脚本。")
            app_log.record("info", "gateway", None,
                           f"网关 {self.url} 已启动 · token 文件 {self.token_file}")
        except Exception as e:
            swallow.note("gateway:145", e, level=swallow.MANUAL)
        return self.url

    def stop(self) -> None:
        if self.httpd:
            try:
                self.httpd.shutdown()
                self.httpd.server_close()
            except Exception as e:
                swallow.note("gateway:163", e, level=swallow.MANUAL)
            self.httpd = None
            self.thread = None

    def _load_or_create_token(self) -> str:
        try:
            self.token_file.parent.mkdir(parents=True, exist_ok=True)
            if self.token_file.exists():
                raw = self.token_file.read_text(encoding="utf-8").strip()
                if raw:
                    if secret_vault.is_sealed(raw):
                        try:
                            token = secret_vault.unseal_text(raw)
                        except Exception:
                            token = ""
                    else:
                        token = raw
                    if token:
                        if not secret_vault.is_sealed(raw):
                            self.token_file.write_text(
                                secret_vault.seal_text(token), encoding="utf-8")
                            self._harden_acl()
                        else:
                            self._harden_acl()
                        return token
            t = secrets.token_urlsafe(24)
            sealed = secret_vault.seal_text(t)
            tmp = self.token_file.with_suffix(".tmp")
            tmp.write_text(sealed, encoding="utf-8")
            os.replace(tmp, self.token_file)
            self._harden_acl()
            return t
        except Exception:
            return ""

    def _harden_acl(self) -> None:
        """把 token 文件 ACL 收紧到当前用户；失败不阻断启动。

        每次启动都跑 whoami + icacls 两个子进程要 60ms 左右，而 ACL 收紧过
        的文件下次不需要再收紧。这里用一个 .acl 戳记把 token 文件的 mtime
        记下来：戳记和当前 mtime 一致就跳过，省掉启动路径上一次同步阻塞。
        """
        if os.name != "nt":
            return
        stamp = self.token_file.with_suffix(".acl")
        try:
            mtime = str(int(self.token_file.stat().st_mtime))
            if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == mtime:
                return
        except Exception:
            mtime = ""
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            user = subprocess.run(["whoami"], capture_output=True, text=True,
                                   encoding="utf-8", errors="replace",
                                   timeout=5, creationflags=flags).stdout.strip()
            if not user:
                user = os.environ.get("USERNAME", "")
            if not user:
                return
            subprocess.run(
                ["icacls", str(self.token_file), "/inheritance:r", "/grant:r", f"{user}:F"],
                capture_output=True, timeout=10, check=False, creationflags=flags,
            )
            if mtime:
                try:
                    stamp.write_text(mtime, encoding="utf-8")
                except Exception as e:
                    swallow.note("gateway:231", e, level=swallow.MANUAL)
        except Exception as e:
            swallow.note("gateway:233", e, level=swallow.MANUAL)


class _Handler(BaseHTTPRequestHandler):
    server_ref: GatewayServer
    server_version = "XiaoyingGateway/2.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        # 本地网关每请求都打控制台会刷屏；默认静默，需要排查时由配置打开。
        if os.environ.get("XY_GATEWAY_LOG") == "1":
            print(f"[gateway] {self.address_string()} {fmt % args}")

    # ------------------------------------------------------------ HTTP
    def _token_ok(self) -> bool:
        gw = self.server_ref
        # 所有 POST 都必须带 token；allow_actions 只决定动作接口是否开放。
        if not gw.token:
            return False
        return self.headers.get("X-Xiaoying-Token", "") == gw.token

    def _json(self, code: int, data: Any) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Access-Control-Allow-Origin", "http://127.0.0.1")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Xiaoying-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        self.wfile.write(raw)

    def _err(self, code: int, msg: str, **extra: Any) -> None:
        self._json(code, {"ok": False, "error": msg, **extra})

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "http://127.0.0.1")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Xiaoying-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def do_GET(self) -> None:
        try:
            path = urlparse(self.path).path
            if path in ("/api/health", "/api/status"):
                self._json(200, self._health())
            elif path == "/api/profiles":
                # 档位里有各端点的 base_url（含本机端口/路径），不再匿名可读。
                if not self._token_ok():
                    self._err(401, "缺少或错误的 X-Xiaoying-Token")
                    return
                self._json(200, self._profiles())
            elif path == "/api/capabilities":
                self._json(200, self._capabilities())
            elif path == "/api/browser/state":
                self._json(200, self._browser_state())
            elif path == "/api/fastmoss/status":
                self._json(200, self._fastmoss_status())
            elif path == "/api/openapi.json":
                self._json(200, self._openapi())
            else:
                self._err(404, f"未知路径：{path}")
        except Exception as e:
            self._err(500, f"{type(e).__name__}: {e}", trace=traceback.format_exc()[-800:])

    def do_POST(self) -> None:
        try:
            path = urlparse(self.path).path
            if not self._token_ok():
                self._err(401, "缺少或错误的 X-Xiaoying-Token")
                return
            body = self._read_json()
            # 高风险动作留审计：谁、调了哪个接口、是不是空跑。
            # 出事时不用再猜「刚才那一下是谁点的」。
            self._audit(path, body)
            if path.startswith("/api/browser/"):
                self._json(200, self._browser_api(path.rsplit("/", 1)[-1], body))
            elif path.startswith("/api/fastmoss/"):
                self._json(200, self._fastmoss_api(path.rsplit("/", 1)[-1], body))
            elif path == "/api/profiles/activate":
                self._json(200, self._activate(body))
            elif path == "/api/profiles/test":
                self._json(200, self._test(body))
            elif path == "/api/profiles/update":
                self._json(200, self._update(body))
            elif path == "/api/cua/ground":
                self._json(200, self._ground(body))
            elif path == "/api/cua/extract":
                self._json(200, self._extract(body))
            elif path == "/api/cua/decide":
                self._json(200, self._decide(body))
            elif path == "/api/cua/action":
                self._json(200, self._action(body))
            elif path == "/api/cua/run":
                self._json(200, self._cua_run(body))
            elif path == "/api/nodes/run":
                self._json(200, self._node(body))
            elif path == "/api/workflows/run":
                self._json(200, self._workflow(body))
            elif path == "/api/ocr":
                self._json(200, self._ocr(body))
            else:
                self._err(404, f"未知路径：{path}")
        except ValueError as e:
            self._err(400, str(e))
        except PermissionError as e:
            self._err(403, str(e))
        except Exception as e:
            self._err(500, f"{type(e).__name__}: {e}", trace=traceback.format_exc()[-800:])

    def _audit(self, path: str, body: Dict[str, Any]) -> None:
        """只记真正会动电脑/动数据的接口，查询类不记，免得日志被刷满。"""
        risky = ("/api/cua/action", "/api/cua/run", "/api/nodes/run",
                 "/api/workflows/run", "/api/browser/eval")
        if path not in risky:
            return
        try:
            from . import app_log
            hint = ""
            if path.endswith("/eval"):
                hint = f" js={len(str(body.get('js') or ''))}字符"
            elif path.endswith(("/action", "/run")):
                name = body.get("type") or body.get("name") or body.get("workflow") or ""
                hint = f" 目标={name} 空跑={bool(body.get('dry_run', False))}"
            app_log.record("warn", "gateway.audit", None,
                           f"{path} 来自 {self.client_address[0]}{hint}")
        except Exception as e:
            swallow.note("gateway:360", e, level=swallow.MANUAL)

    def _read_json(self) -> Dict[str, Any]:
        n = int(self.headers.get("Content-Length", "0") or 0)
        if n > self.server_ref.max_body:
            raise ValueError(f"请求体超过 {self.server_ref.max_body // 1024 // 1024} MB")
        raw = self.rfile.read(n) if n else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise ValueError(f"JSON 解析失败：{e}")
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    # ------------------------------------------------------------ 路由实现
    def _browser_state(self) -> Dict[str, Any]:
        from .browser import browser
        return browser().state()

    def _browser_api(self, action: str, body: Dict[str, Any]) -> Dict[str, Any]:
        from .browser import browser
        b = browser()
        if action == "start":
            return b.start(str(body.get("url") or ""))
        if action == "open":
            return b.open(str(body.get("url") or ""), float(body.get("wait", 25) or 25))
        if action == "close":
            return b.close()
        if action == "show":
            return b.show()
        if action == "state":
            return b.state()
        if action == "click":
            return b.click(str(body.get("text") or ""), str(body.get("selector") or ""),
                           int(body.get("index", 0) or 0))
        if action == "input":
            return b.input(str(body.get("label") or ""), str(body.get("value") or ""),
                           str(body.get("selector") or ""), bool(body.get("clear", True)),
                           bool(body.get("submit", False)))
        if action == "text":
            return b.text(str(body.get("selector") or "body"), int(body.get("limit", 20000) or 20000))
        if action == "rows":
            return b.rows(int(body.get("max", 50) or 50))
        if action == "eval":
            if not self.server_ref.allow_eval:
                raise PermissionError(
                    "浏览器 eval 未开启：这条接口能执行任意脚本，默认关闭。"
                    "确实需要调试时在 config.json 的 gateway 段设 allow_browser_eval=true，"
                    "用完改回 false。")
            try:
                from . import app_log
                app_log.record("warn", "gateway.eval", None,
                               f"执行了浏览器脚本（{len(str(body.get('js') or ''))} 字符）")
            except Exception as e:
                swallow.note("gateway:415", e, level=swallow.MANUAL)
            return b.eval(str(body.get("js") or "null"))
        if action == "press":
            return b.press(str(body.get("key") or "enter"))
        if action == "wait":
            return b.wait_for(str(body.get("text") or ""), str(body.get("selector") or ""),
                              float(body.get("timeout", 20) or 20))
        if action == "screenshot":
            return b.screenshot(str(body.get("path") or ""))
        if action == "back":
            return b.back()
        if action == "reload":
            return b.reload()
        raise ValueError(f"未知浏览器动作：{action}")

    def _fastmoss_status(self) -> Dict[str, Any]:
        from . import fastmoss_api
        return fastmoss_api.status()

    def _fastmoss_api(self, action: str, body: Dict[str, Any]) -> Dict[str, Any]:
        from . import fastmoss_api
        try:
            if action == "status":
                return fastmoss_api.status()
            if action == "key":
                if bool(body.get("clear")):
                    return fastmoss_api.clear_key()
                return fastmoss_api.save_key(str(body.get("key") or ""))
            if action == "test":
                return fastmoss_api.test_key(str(body.get("key") or ""))
            if action == "search":
                return fastmoss_api.search_products(
                    str(body.get("keywords") or ""),
                    region=str(body.get("region") or "MY"),
                    pagesize=int(body.get("pagesize", 10) or 10),
                    orderby=str(body.get("orderby") or "day7_units_sold"),
                    page=int(body.get("page", 1) or 1),
                )
            if action == "panel":
                from .browser import browser
                return browser().panel()
            raise ValueError(f"未知 FastMoss API 动作：{action}")
        except Exception as e:
            return {"ok": False, "error": str(e), "action": action}

    def _health(self) -> Dict[str, Any]:
        cfg = self.server_ref.cfg
        llm = LLM(cfg)
        ocr = OCR(cfg)
        if not getattr(ocr, "_checked", False):
            ocr_info = {"available": None, "engine": "未初始化（首次 OCR 时加载）", "error": ""}
        else:
            ocr_info = {"available": ocr._ok, "engine": "RapidOCR" if ocr._rapid else ("Tesseract" if ocr._ok else "none"),
                        "error": ocr._err}
        return {
            "ok": True,
            "app": "小莹智能工作台",
            "version": __version__,
            "active_profile": cfg.get("active_profile"),
            "profile_label": (cfg.get("llm") or {}).get("_profile_label"),
            "llm": llm.describe(),
            "ocr": ocr_info,
            "gateway": {"url": self.server_ref.url,
                        "allow_desktop_actions": self.server_ref.allow_actions,
                        "allow_browser_eval": self.server_ref.allow_eval,
                        "token_required": bool(self.server_ref.token),
                        "token_file": str(self.server_ref.token_file)},
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def _profiles(self) -> Dict[str, Any]:
        cfg = self.server_ref.cfg
        return {
            "ok": True,
            "active": cfg.get("active_profile"),
            "profiles": {k: _profile_public(v) for k, v in (cfg.get("model_profiles") or {}).items()},
        }

    def _capabilities(self) -> Dict[str, Any]:
        caps = {"gateway": True, "workflow": True, "cua_nodes": 5, "sdk": True,
                "builtin_browser": True, "browser_engine": "WebView2",
                "browser_actions": (["open", "click", "input", "text", "rows", "press", "wait",
                                     "screenshot", "show", "close", "panel"]
                                    + (["eval"] if self.server_ref.allow_eval else [])),
                "fastmoss_api": True, "fastmoss_api_base": "https://openapi.fastmoss.com",
                "fastmoss_actions": ["status", "key", "test", "search", "panel"]}
        try:
            from .rpa_engine import HybridDesktopEngine
            caps.update(HybridDesktopEngine().capabilities())
        except Exception as e:
            swallow.note("gateway:505", e, level=swallow.MANUAL)
        return {"ok": True, "capabilities": caps, "gateway": self.server_ref.url}

    def _activate(self, body: Dict[str, Any]) -> Dict[str, Any]:
        from . import model_profiles
        name = str(body.get("name") or body.get("profile") or "").strip()
        if not name:
            raise ValueError("缺少 name")
        out = model_profiles.activate(self.server_ref.cfg, name, persist=bool(body.get("persist", True)))
        return {"ok": True, **out, "profile": _profile_public(model_profiles.get(self.server_ref.cfg, name))}

    def _test(self, body: Dict[str, Any]) -> Dict[str, Any]:
        from . import model_profiles
        name = str(body.get("name") or body.get("profile") or self.server_ref.cfg.get("active_profile") or "A")
        return model_profiles.test_profile(self.server_ref.cfg, name, timeout=float(body.get("timeout", 4.0)))

    def _update(self, body: Dict[str, Any]) -> Dict[str, Any]:
        from . import model_profiles
        name = str(body.get("name") or body.get("profile") or "").strip()
        patch = body.get("patch") or {}
        if not name or not isinstance(patch, dict):
            raise ValueError("需要 name 和 patch")
        out = model_profiles.update(self.server_ref.cfg, name, patch, persist=bool(body.get("persist", True)))
        return {"ok": True, "profile": _profile_public(out), "active": self.server_ref.cfg.get("active_profile")}

    def _ground(self, body: Dict[str, Any]) -> Dict[str, Any]:
        img = _decode_image(body)
        target = str(body.get("target") or "").strip()
        if not target:
            raise ValueError("缺少 target")
        llm = LLM(self.server_ref.cfg)
        g = llm.ground(img, target, str(body.get("hint") or ""))
        return {"ok": bool(g.get("found")), "target": target, "box": g,
                "profile": llm.profile, "model": llm.endpoint("ground")["model"]}

    def _extract(self, body: Dict[str, Any]) -> Dict[str, Any]:
        img = _decode_image(body)
        ctx = ImageCtx(self.server_ref.cfg, img)
        p = {
            "instruction": body.get("instruction") or "提取屏幕上的结构化数据",
            "keys": body.get("keys") or "",
            "region": "full",
        }
        r = run_op("extract_data", ctx, p)
        return {"ok": r.ok, "message": r.message, "data": r.data,
                "profile": ctx.llm.profile, "model": ctx.llm.endpoint("vision")["model"]}

    def _decide(self, body: Dict[str, Any]) -> Dict[str, Any]:
        img = _decode_image(body)
        instruction = str(body.get("instruction") or "").strip()
        if not instruction:
            raise ValueError("缺少 instruction")
        llm = LLM(self.server_ref.cfg)
        history = body.get("history") or []
        trail = "\n".join(str(x)[:120] for x in history[-8:]) or "（还没有动作）"
        try:
            from . import memory_store
            _mem = memory_store.get_memory().preference_segment()
        except Exception:
            _mem = ""
        prompt = ((_mem + "\n\n" if _mem else "") +
                  f"用户任务：{instruction}\n\n最近动作记录：\n{trail}\n\n"
                  "请输出下一个动作 JSON。只输出 JSON，不要 Markdown。")
        from .ai_agent_xiaoying import EXEC_SYSTEM
        raw = llm.vision(img, prompt, system=EXEC_SYSTEM, max_tokens=600)
        act = parse_action(raw)
        errs = validate_action(act)
        return {"ok": not errs, "action": act, "errors": errs,
                "profile": llm.profile, "model": llm.endpoint("vision")["model"]}

    def _action(self, body: Dict[str, Any]) -> Dict[str, Any]:
        if not self.server_ref.allow_actions:
            raise PermissionError("桌面动作接口未开启：config.json -> gateway.allow_desktop_actions")
        act = body.get("action") or body
        if not isinstance(act, dict):
            raise ValueError("缺少 action")
        act = parse_action(json.dumps(act, ensure_ascii=False)) if "params" not in act and "action" in act else act
        errs = validate_action(act)
        if errs:
            return {"ok": False, "errors": errs, "action": act}
        from .rpa_engine import HybridDesktopEngine
        shot = capture()
        out = execute_action(act, HybridDesktopEngine(log=lambda m, l="info": None), shot,
                             dry_run=bool(body.get("dry_run", False)))
        return {"ok": out.get("status") in ("success", "ask"), "result": out, "action": act}

    def _cua_run(self, body: Dict[str, Any]) -> Dict[str, Any]:
        if not self.server_ref.allow_actions:
            raise PermissionError("CUA 运行接口未开启：config.json -> gateway.allow_desktop_actions")
        instruction = str(body.get("instruction") or "").strip()
        if not instruction:
            raise ValueError("缺少 instruction")
        try:
            steps = max(1, min(MAX_STEPS, int(body.get("max_steps", 10))))
        except Exception:
            steps = 10
        from .ai_agent_xiaoying import XiaoYingScreenAgent
        ctx = Ctx(self.server_ref.cfg)
        agent = XiaoYingScreenAgent(ctx)
        out = agent.run_custom_ai_task(instruction, max_steps=steps)
        return {"ok": bool(out.get("success")), **out}

    def _node(self, body: Dict[str, Any]) -> Dict[str, Any]:
        ntype = str(body.get("type") or "").strip()
        if not ntype:
            raise ValueError("缺少 type")
        params = body.get("params") or {}
        if not isinstance(params, dict):
            raise ValueError("params 必须是对象")
        dry = bool(body.get("dry_run", False))
        if not self.server_ref.allow_actions and not dry:
            raise PermissionError("节点执行接口未开启：gateway.allow_desktop_actions；可先 dry_run=true")
        if dry:
            from .ops import OP_MAP
            meta = OP_MAP.get(ntype, {})
            return {"ok": True, "dry_run": True, "type": ntype, "name": meta.get("name", ntype),
                    "params": params, "fields": meta.get("fields", []),
                    "hint": "dry_run 只校验参数，不操作屏幕"}
        img_b64 = body.get("image_b64")
        ctx = ImageCtx(self.server_ref.cfg, _decode_image(body)) if img_b64 else Ctx(self.server_ref.cfg)
        r = run_op(ntype, ctx, params)
        return {"ok": r.ok, "type": ntype, "message": r.message, "data": r.data,
                "profile": ctx.llm.profile, "model": ctx.llm.endpoint("vision")["model"]}

    def _workflow(self, body: Dict[str, Any]) -> Dict[str, Any]:
        if not self.server_ref.allow_actions and not bool(body.get("dry_run", False)):
            raise PermissionError("流程执行接口未开启：gateway.allow_desktop_actions；可先 dry_run=true")
        from .workflow import Runner, Workflow
        name = str(body.get("workflow") or body.get("name") or "").strip()
        if not name:
            raise ValueError("缺少 workflow")
        p = Path(name)
        if not p.is_absolute():
            p = ROOT / "workflows" / p
        p = p.resolve()
        if p != (ROOT / "workflows").resolve() and (ROOT / "workflows").resolve() not in p.parents:
            raise PermissionError("workflow 只能指向 workflows/ 目录内")
        if not p.exists():
            raise FileNotFoundError(f"流程不存在：{p}")
        wf = Workflow.load(p)
        if bool(body.get("dry_run", False)):
            return {"ok": True, "dry_run": True, "workflow": str(p), "steps": [s.to_dict() for s in wf.steps]}
        ctx = Ctx(self.server_ref.cfg)
        res = Runner(ctx).run(wf)
        return {"ok": bool(res.get("ok")), **res, "workflow": str(p)}

    def _ocr(self, body: Dict[str, Any]) -> Dict[str, Any]:
        img = _decode_image(body)
        ocr = OCR(self.server_ref.cfg)
        words = ocr.read(img)
        return {"ok": ocr.available, "engine": ocr.engine, "text": "\n".join(w.text for w in words),
                "words": [{"text": w.text, "left": w.left, "top": w.top, "width": w.width,
                           "height": w.height, "conf": w.conf} for w in words[:300]],
                "error": ocr.error}

    def _openapi(self) -> Dict[str, Any]:
        return {
            "openapi": "3.0.0",
            "info": {"title": "小莹智能工作台 v3.23.0 Gateway", "version": "3.23.0"},
            "paths": {p: {"post": {"summary": p}} for p in (
                "/api/profiles/activate", "/api/profiles/test", "/api/profiles/update",
                "/api/cua/ground", "/api/cua/extract", "/api/cua/decide", "/api/cua/action",
                "/api/cua/run", "/api/nodes/run", "/api/workflows/run", "/api/ocr")},
        }




