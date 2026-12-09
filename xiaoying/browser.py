# -*- coding: utf-8 -*-
"""小莹内置浏览器服务（对 xiaoying_browser_host.py 的本地控制封装）。

特点：
- 不依赖 Chrome / Edge 外部窗口，使用 Windows 自带 WebView2；
- 登录 Cookie 持久化在 runtime/browser_data，登录一次后续复用；
- 主程序 / 网关 / 流程节点都通过本类操作浏览器；
- 指令走 runtime/browser_cmd.json / browser_resp.json，避免端口和线程冲突。
"""
from __future__ import annotations

import contextlib
import json
import hashlib
import hmac
import os
import re
import secrets
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Optional

from .config import ROOT
from . import secret_vault
from . import swallow
from .browser_js import (
    STATE_JS, TEXT_JS, ROWS_JS, CLICK_JS, XPATH_CLICK_JS, XPATH_INPUT_JS,
    INPUT_JS, PRESS_JS, PICK_JS, DOCK_JS)

RUNTIME = ROOT / "runtime"
INFO_PATH = RUNTIME / "browser_host.json"
CMD_PATH = RUNTIME / "browser_cmd.json"
RESP_PATH = RUNTIME / "browser_resp.json"
CANCEL_PATH = RUNTIME / "browser_cancel.json"
LOCK_PATH = RUNTIME / "browser_cmd.lock"
TOKEN_PATH = RUNTIME / "browser_token.txt"
HOST_SCRIPT = ROOT / "xiaoying_browser_host.py"
PANEL_HTML = ROOT / "docs" / "fastmoss_api_panel.html"
DEFAULT_URL = "xy://home"
HOME_URL = "xy://home"


def _safe_profile(name: str) -> str:
    """净化 profile 名为安全目录名；非法字符剔除，过长截断。"""
    s = re.sub(r"[^\w\-一-龥]", "", str(name or "").strip(), flags=re.UNICODE)
    return s[:32]


def profile_storage(profile: str) -> Path:
    """按账号/profile 名派生独立 UserData 目录，做登录态隔离；空 profile 用默认目录。"""
    base = RUNTIME / "browser_data"
    name = _safe_profile(profile)
    return base / name if name else base


def proxy_arg(proxy: str) -> Optional[str]:
    """派生 WebView2/Chromium 代理启动参数；空或非法返回 None（直连）。

    接受 ``host:port`` 或 ``http://host:port``；端口越界判非法。
    """
    proxy = str(proxy or "").strip()
    if not proxy:
        return None
    m = re.match(r"^(?:https?://)?([^:/\s]+):(\d{1,5})$", proxy)
    if not m:
        return None
    host, port = m.group(1), int(m.group(2))
    if not host or not (1 <= port <= 65535):
        return None
    return f"--proxy-server={host}:{port}"


def _to_timeout(raw: Any, default: float) -> float:
    try:
        v = float(str(raw).strip())
    except Exception as e:
        swallow.note("browser:_to_timeout:75", e)
        return default
    return max(5.0, min(v, 120.0))


def normalize_browser_cfg(raw: Optional[Dict[str, Any]],
                          defaults: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """规整浏览器配置：代理非法回落空直连；profile 净化为安全目录名；UA 截断；超时 clamp。

    纯本地、无外部副作用；供设置弹窗保存与自检复用。
    """
    raw = raw or {}
    defaults = defaults or {}
    proxy = str(raw.get("proxy") or "").strip()
    proxy = proxy if proxy_arg(proxy) else ""
    profile = _safe_profile(raw.get("profile") or "")
    ua = str(raw.get("user_agent") or "").strip()[:512]
    ct = _to_timeout(raw.get("call_timeout"), _to_timeout(defaults.get("call_timeout"), 20.0))
    return {"proxy": proxy, "profile": profile, "user_agent": ua,
            "call_timeout": f"{ct:g}"}


# ---------------------------------------------------------------- WebView2 运行时选择
_VERSION_DIR = re.compile(r"^\d+(\.\d+){3}$")


def evergreen_runtime() -> str:
    """系统 Edge WebView2 Evergreen 是否可用；可用返回版本目录，否则空串。"""
    for base in (r"C:\Program Files (x86)\Microsoft\EdgeWebView\Application",
                 r"C:\Program Files\Microsoft\EdgeWebView\Application"):
        try:
            for ver in sorted(Path(base).glob("*"), key=lambda p: p.name, reverse=True):
                if _VERSION_DIR.match(ver.name) and (ver / "msedgewebview2.exe").exists():
                    return str(ver)
        except Exception as e:
            swallow.note("browser:evergreen_runtime:109", e)
            continue
    return ""


def fixed_runtime_path(folder: Path) -> str:
    """把「固定版本运行时」整理成 WebView2 认的目录结构，返回可传给 CreateAsync 的路径。

    WebView2 要求 browserExecutableFolder 下再套一层版本目录：
    <folder>/158.0.4370.33/msedgewebview2.exe。很多安装包里是平铺的，这里就地整形
    （同卷 rename，不复制数据），整不动就返回空串让上层回落系统运行时。
    """
    try:
        folder = Path(folder)
        if not folder.exists():
            return ""
        # 已经是正确结构
        for ver in sorted(folder.glob("*"), key=lambda p: p.name, reverse=True):
            try:
                if _VERSION_DIR.match(ver.name) and (ver / "msedgewebview2.exe").exists():
                    return str(folder)
            except Exception as e:
                swallow.note("browser:fixed_runtime_path:130", e)
                continue
        if not (folder / "msedgewebview2.exe").exists():
            return ""
        # 平铺：用根目录下的 <版本>.manifest 反推版本号
        ver_name = ""
        for mf in folder.glob("*.manifest"):
            if _VERSION_DIR.match(mf.stem):
                ver_name = mf.stem
                break
        if not ver_name:
            try:
                ver_name = str((folder / "msedgewebview2.exe").version_info.file_version) or ""
            except Exception:
                ver_name = ""
        if not _VERSION_DIR.match(ver_name):
            return ""
        target = folder / ver_name
        target.mkdir(parents=True, exist_ok=True)
        moved = 0
        for item in list(folder.iterdir()):
            # 版本目录本身、以及 EBWebView 这类用户数据目录都不搬
            if item == target or item.name.lower() == "ebwebview":
                continue
            try:
                os.replace(str(item), str(target / item.name))
                moved += 1
            except Exception as e:
                swallow.note("browser:fixed_runtime_path:157", e)
        if (target / "msedgewebview2.exe").exists() and moved:
            return str(folder)
        return ""
    except Exception as e:
        swallow.note("browser:fixed_runtime_path:162", e)
        return ""


def pick_webview2_runtime(root: Path) -> str:
    """给内置浏览器挑一个能用的运行时目录；返回空串表示用系统 Evergreen。

    系统 Evergreen 优先（会自动更新，网页层用的就是它）；只有本机没装 Evergreen
    时才退回随包的固定版本，并且先修目录结构，修不好干脆不传，让报错可读。
    """
    try:
        if evergreen_runtime():
            return ""
        return fixed_runtime_path(Path(root) / "runtime" / "webview2_fixed")
    except Exception as e:
        swallow.note("browser:pick_webview2_runtime:176", e)
        return ""


def describe_startup_error(err: Any) -> str:
    """把宿主启动异常归类成人话；无法识别时原样返回。纯本地、无外部副作用。"""
    e = str(err or "")
    if not e:
        return e
    low = e.lower()
    runtime_hint = any(k in low for k in (
        "runtime is not installed", "could not find", "0x80070002",
        "找不到", "未安装"))
    if "webview2" in low and runtime_hint:
        return ("未检测到可用的 WebView2 运行时：请安装 Microsoft Edge WebView2 Runtime（Evergreen x64），"
                "或将固定运行时放到 runtime/webview2_fixed 后重启浏览器。原始错误：" + e)
    if "webview2" in low and ("could not load file or assembly" in low or "未能加载文件" in low):
        return "浏览器组件缺失（WebView2 托管 DLL 未随包安装），建议重新安装小莹。原始错误：" + e
    if "0x8000ffff" in low or "e_unexpected" in low or "灾难性故障" in e:
        return ("WebView2 运行时不可用或被占用，内置浏览器打不开页面。"
                "本机请安装/修复 Microsoft Edge WebView2 Runtime（Evergreen x64）；\n"
                "若已安装，可在设置里点「运行自检」或重新安装小莹。原始错误：" + e)
    return e


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    # 先清掉上一轮崩溃残留的临时文件，避免旧句柄/只读属性导致替换被拒
    try:
        if tmp.exists():
            tmp.unlink()
    except Exception as e:
        swallow.note("browser:_write_json:208", e)
    last_err: Optional[Exception] = None
    for attempt in range(3):
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
            return
        except (PermissionError, OSError) as e:
            last_err = e
            time.sleep(0.15 * (attempt + 1))
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception as e:
                swallow.note("browser:_write_json:222", e)
    raise BrowserError(f"写入 {path.name} 被占用或拒绝访问：{last_err}")


def _cmd_sig(token: str, cid: int, cmd: str, args: Dict[str, Any]) -> str:
    msg = f"{cid}|{cmd}|" + json.dumps(args or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hmac.new(token.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    """读一个 JSON 文件；还没生成 / 正被写 / 半截 JSON 一律返回 None。

    这类"文件暂时读不到"是命令协议的常态（调用方每 120ms 轮询一次），
    不当异常记账：一条商品几十次轮询，记账只会把真故障淹掉。
    """
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, PermissionError, json.JSONDecodeError):
        return None
    except Exception as e:
        swallow.note("browser:_read_json:235", e)
        return None


def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        code = wintypes.DWORD()
        k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return code.value == 259
    except Exception as e:
        swallow.note("browser:_pid_alive:253", e)
        return False


@contextmanager
def _cross_process_lock(path: Path, timeout: float = 30.0):
    """同一台机器上的多个进程串行下发浏览器命令。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+b")
    try:
        try:
            fh.write(b"0")
            fh.flush()
        except Exception as e:
            swallow.note("browser:_cross_process_lock:266", e)
        end = time.time() + max(1.0, float(timeout))
        if os.name == "nt":
            import msvcrt
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.time() >= end:
                        raise TimeoutError("等待浏览器命令锁超时")
                    time.sleep(0.05)
            try:
                yield
            finally:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except Exception as e:
                    swallow.note("browser:_cross_process_lock:286", e)
        else:
            yield
    finally:
        fh.close()


def _ensure_token() -> str:
    try:
        if TOKEN_PATH.exists():
            raw = TOKEN_PATH.read_text(encoding="utf-8").strip()
            if raw:
                if secret_vault.is_sealed(raw):
                    try:
                        return secret_vault.unseal_text(raw)
                    except Exception as exc:
                        # 换机器 / 换 Windows 账户后，旧密文用当前账户的 DPAPI 解不开
                        # （实测 err=0）。令牌只是本机进程间的一次性口令，解不开就重签，
                        # 不能因此让浏览器永久起不来。
                        swallow.note("browser.token_unseal", exc)
                else:
                    token = raw
                    TOKEN_PATH.write_text(secret_vault.seal_text(token), encoding="utf-8")
                    return token
        token = secrets.token_urlsafe(24)
        sealed = secret_vault.seal_text(token)
        tmp = TOKEN_PATH.with_suffix(".tmp")
        tmp.write_text(sealed, encoding="utf-8")
        os.replace(tmp, TOKEN_PATH)
        return token
    except Exception:
        # 不能退回无 token；没有 token 就让调用方明确失败。
        return ""


class BrowserError(RuntimeError):
    pass


class BrowserService:
    """内嵌浏览器服务：指令改驱侧边栏第二实例（WebHost），不再拉起独立进程。

    对外方法签名与旧独立进程封装保持兼容；底层命令走第二实例的命令队列与
    求值回传通道。第二实例由 web_shell 懒起、内嵌在右侧主区，不另起窗口。
    """

    _inst: Optional["BrowserService"] = None

    def __init__(self) -> None:
        self._call_lock = threading.RLock()

    @classmethod
    def get(cls) -> "BrowserService":
        if cls._inst is None:
            cls._inst = BrowserService()
        return cls._inst

    # ------------------------------------------------------------ 后端取件
    @staticmethod
    def _ui():
        from . import web_shell
        return web_shell.current_ui()

    @staticmethod
    def _bh():
        from . import web_shell
        return web_shell.current_bhost()

    @staticmethod
    def _st():
        from . import web_shell
        return web_shell._state(web_shell.current_ui())

    # ------------------------------------------------------------ 生命周期
    def info(self) -> Dict[str, Any]:
        st = self._st() or {}
        return {"ready": bool(st.get("bready")), "pid": os.getpid()}

    def running(self) -> bool:
        st = self._st()
        return bool(st and st.get("bhost") is not None and st.get("bready"))

    def start(self, url: str = DEFAULT_URL, timeout: float = 30.0) -> Dict[str, Any]:
        """起身第二实例（内嵌，不弹独立窗）；网页壳未就绪则明确失败，不回退旧进程。"""
        ui = self._ui()
        if ui is None:
            return {"ok": False, "error": "网页壳未就绪，内嵌浏览器不可用"}
        from . import web_shell
        if not web_shell.open_browser(ui):
            return {"ok": False, "error": "内嵌浏览器起身失败"}
        deadline = time.time() + max(2.0, float(timeout))
        while time.time() < deadline:
            st = self._st() or {}
            if st.get("bready"):
                return {"ok": True, **self.info()}
            time.sleep(0.2)
        return {"ok": False, "error": "内嵌浏览器启动超时"}

    def ensure(self, url: str = DEFAULT_URL, timeout: float = 30.0) -> Dict[str, Any]:
        if self.running():
            return {"ok": True, "already": True, **self.info()}
        return self.start(url, timeout)

    def close(self) -> Dict[str, Any]:
        """藏起第二实例；不杀进程、不删登录态。"""
        bh = self._bh()
        if bh is not None:
            with contextlib.suppress(Exception):
                bh.hide()
        return {"ok": True, "running": False}

    def show(self) -> Dict[str, Any]:
        bh = self._bh()
        if bh is None:
            return {"ok": False, "error": "内嵌浏览器未就绪"}
        with contextlib.suppress(Exception):
            bh.show()
        return {"ok": True}

    # ------------------------------------------------------------ 求值通道
    def _default_timeout(self) -> float:
        """IPC 默认超时：取 config.browser.call_timeout，区间 5..120，失败兜底 20s。"""
        try:
            from . import config as _cfgmod
            b = (_cfgmod.load_config().get("browser") or {})
            return _to_timeout(b.get("call_timeout"), 20.0)
        except Exception as e:
            swallow.note("browser:_default_timeout", e)
            return 20.0

    def _eval(self, js: str, timeout: Optional[float] = None) -> Dict[str, Any]:
        bh = self._bh()
        if bh is None:
            return {"ok": False, "error": "内嵌浏览器未就绪"}
        try:
            return bh.eval_script_sync(js, timeout=max(2.0, float(timeout or 10.0)))
        except Exception as e:
            swallow.note("browser._eval", e)
            return {"ok": False, "error": repr(e)[:200]}

    def eval(self, js: str) -> Dict[str, Any]:
        return self._eval(js, self._default_timeout())

    # ------------------------------------------------------------ 指令分发（兼容旧 call 协议）
    def call(self, cmd: str, args: Optional[Dict[str, Any]] = None,
             timeout: Optional[float] = None, auto_start: bool = True) -> Dict[str, Any]:
        args = args or {}
        if auto_start and not self.running():
            st = self.ensure()
            if not st.get("ok"):
                return st
        try:
            return self._dispatch(cmd, args, timeout)
        except Exception as e:
            swallow.note("browser.call", e)
            return {"ok": False, "error": repr(e)[:200], "cmd": cmd}

    def _dispatch(self, cmd: str, args: Dict[str, Any],
                  timeout: Optional[float]) -> Dict[str, Any]:
        t = timeout if timeout is not None else self._default_timeout()
        if cmd == "state":
            return self.state()
        if cmd == "open":
            return self.open(str(args.get("url") or ""), wait=t)
        if cmd == "home":
            return self.home()
        if cmd == "panel":
            return self.panel(timeout=t)
        if cmd == "clear_cache":
            return self.clear_cache()
        if cmd == "new_tab":
            return self.new_tab(str(args.get("url") or HOME_URL), bool(args.get("activate", True)))
        if cmd == "close_tab":
            return self.close_tab(args.get("id"))
        if cmd == "switch_tab":
            return self.switch_tab(args.get("id"), args.get("index"))
        if cmd == "tabs":
            return self.tabs()
        if cmd == "inject":
            return self.inject()
        if cmd == "eval":
            return self.eval(str(args.get("js") or "null"))
        if cmd == "click_xpath":
            return self._do_click_xpath(str(args.get("xpath") or ""), int(args.get("index", 0) or 0), t)
        if cmd == "input_xpath":
            return self._do_input_xpath(str(args.get("xpath") or ""), str(args.get("value") or ""),
                                        bool(args.get("clear", True)), bool(args.get("submit", False)), t)
        if cmd == "click":
            return self._do_click(str(args.get("text") or ""), str(args.get("selector") or ""),
                                  int(args.get("index", 0) or 0), t)
        if cmd == "input":
            return self._do_input(str(args.get("label") or ""), str(args.get("value") or ""),
                                  str(args.get("selector") or ""), bool(args.get("clear", True)),
                                  bool(args.get("submit", False)), t)
        if cmd == "press":
            return self._do_press(str(args.get("key") or "enter"), t)
        if cmd == "text":
            return self.text(str(args.get("selector") or "body"), int(args.get("limit", 20000) or 20000))
        if cmd == "rows":
            return self.rows(int(args.get("max", 50) or 50))
        if cmd == "screenshot":
            return self.screenshot(str(args.get("path") or ""))
        if cmd == "cookies":
            return self.cookies(str(args.get("url") or ""))
        if cmd == "upload_files":
            return self.upload_files(args.get("files") or [])
        if cmd == "downloads":
            return self.downloads()
        if cmd == "back":
            return self.back()
        if cmd == "forward":
            return self.forward()
        if cmd == "reload":
            return self.reload()
        if cmd == "pick_start":
            return self._pick_start()
        if cmd == "pick_state":
            return self._pick_state()
        return {"ok": False, "error": f"未知浏览器指令：{cmd}", "cmd": cmd}

    # ------------------------------------------------------------ 页面读取
    @staticmethod
    def _normalize(url: str) -> str:
        s = str(url or "").strip()
        if s and not s.startswith(("http://", "https://", "file:///", "xy://")):
            s = "https://" + s
        return s

    def state(self) -> Dict[str, Any]:
        r = self._eval(STATE_JS, timeout=10.0)
        w = r.get("result") if r.get("ok") else None
        if not isinstance(w, dict):
            w = {"ok": False, "url": "", "title": "", "ready": "error",
                 "error": r.get("error") or "页面状态读取失败"}
        tabs = [{"id": 1, "title": w.get("title") or "新标签页",
                 "url": w.get("url") or "", "active": True}]
        return {"ok": True, "window": w, "tabs": tabs, "active": 1, "count": 1, "max": 1}

    def text(self, selector: str = "body", limit: int = 20000) -> Dict[str, Any]:
        js = ("const __xy_selector=%s; const __xy_limit=%d; "
              % (json.dumps(selector, ensure_ascii=False), int(limit))) + TEXT_JS
        r = self._eval(js, timeout=20.0)
        res = r.get("result") if r.get("ok") else None
        if not isinstance(res, dict):
            return {"ok": False, "error": r.get("error") or "读取文本失败", "text": "", "length": 0}
        return {"ok": True, "text": res.get("text", ""), "length": res.get("length", 0)}

    def rows(self, max_rows: int = 50) -> Dict[str, Any]:
        js = "const __xy_max=%d; " % int(max_rows) + ROWS_JS
        r = self._eval(js, timeout=20.0)
        res = r.get("result") if r.get("ok") else None
        if not isinstance(res, dict):
            return {"ok": False, "error": r.get("error") or "读取表格失败", "rows": [], "count": 0}
        return {"ok": True, "rows": res.get("rows", []), "count": res.get("count", 0)}

    # ------------------------------------------------------------ 点击 / 输入 / 按键
    def click(self, text: str = "", selector: str = "", index: int = 0,
              timeout: Optional[float] = 12.0) -> Dict[str, Any]:
        return self.call("click", {"text": text, "selector": selector, "index": index}, timeout)

    def _do_click(self, text: str, selector: str, index: int,
                  timeout: float) -> Dict[str, Any]:
        js = ("const __xy_target=%s; const __xy_selector=%s; const __xy_index=%d; "
              % (json.dumps(text, ensure_ascii=False),
                 json.dumps(selector, ensure_ascii=False), int(index))) + CLICK_JS
        return self._act(js, timeout)

    def click_xpath(self, xpath: str, index: int = 0) -> Dict[str, Any]:
        return self.call("click_xpath", {"xpath": xpath, "index": index})

    def _do_click_xpath(self, xpath: str, index: int, timeout: float) -> Dict[str, Any]:
        js = ("const __xy_xpath=%s; const __xy_index=%d; "
              % (json.dumps(xpath, ensure_ascii=False), int(index))) + XPATH_CLICK_JS
        return self._act(js, 15.0)

    def input_xpath(self, xpath: str, value: str, clear: bool = True,
                    submit: bool = False) -> Dict[str, Any]:
        return self.call("input_xpath", {"xpath": xpath, "value": value, "clear": clear,
                                         "submit": submit})

    def _do_input_xpath(self, xpath: str, value: str, clear: bool,
                        submit: bool, timeout: float) -> Dict[str, Any]:
        js = ("const __xy_xpath=%s; const __xy_value=%s; const __xy_clear=%s; const __xy_submit=%s; "
              % (json.dumps(xpath, ensure_ascii=False), json.dumps(value, ensure_ascii=False),
                 str(bool(clear)).lower(), str(bool(submit)).lower())) + XPATH_INPUT_JS
        return self._act(js, 18.0)

    def input(self, label: str, value: str, selector: str = "",
              clear: bool = True, submit: bool = False) -> Dict[str, Any]:
        return self.call("input", {"label": label, "value": value, "selector": selector,
                                  "clear": clear, "submit": submit})

    def _do_input(self, label: str, value: str, selector: str, clear: bool,
                  submit: bool, timeout: float) -> Dict[str, Any]:
        js = ("const __xy_target=%s; const __xy_selector=%s; const __xy_value=%s; "
              "const __xy_clear=%s; const __xy_submit=%s; "
              % (json.dumps(label, ensure_ascii=False), json.dumps(selector, ensure_ascii=False),
                 json.dumps(value, ensure_ascii=False), str(bool(clear)).lower(),
                 str(bool(submit)).lower())) + INPUT_JS
        return self._act(js, 15.0)

    def press(self, key: str = "enter") -> Dict[str, Any]:
        return self.call("press", {"key": key})

    def _do_press(self, key: str, timeout: float) -> Dict[str, Any]:
        js = "const __xy_key=%s; " % json.dumps(str(key or "enter"), ensure_ascii=False) + PRESS_JS
        return self._act(js, 10.0)

    def _act(self, js: str, timeout: float) -> Dict[str, Any]:
        r = self._eval(js, timeout=timeout)
        if r.get("ok"):
            res = r.get("result")
            if isinstance(res, dict):
                return {"ok": True, **res}
            return {"ok": True, "result": res}
        return {"ok": False, "error": r.get("error") or "操作失败", "result": r.get("result")}

    # ------------------------------------------------------------ 等待
    def wait_for(self, text: Any = "", selector: Any = "",
                 timeout: float = 20.0) -> Dict[str, Any]:
        """等待元素 / 文案出现。selector / text 既接受单个字符串，也接受候选列表。"""
        sels = [selector] if isinstance(selector, str) and selector else list(selector or [])
        texts = [text] if isinstance(text, str) and text else list(text or [])
        deadline = time.time() + max(1.0, timeout)
        last = None
        while time.time() < deadline:
            hit = False
            if sels:
                js = ("(()=>{const S=" + json.dumps(sels, ensure_ascii=False) +
                      ";return S.some(s=>!!document.querySelector(s));})()")
                r = self.call("eval", {"js": js}, timeout=8.0)
                last = bool(r.get("result"))
                hit = last
            elif texts:
                js = ("(()=>{const n=s=>(s||'').replace(/\\s+/g,'').toLowerCase();"
                      "const b=document.body?n(document.body.innerText):'';"
                      "const T=" + json.dumps(texts, ensure_ascii=False) +
                      ".map(n);return T.some(t=>b.includes(t));})()")
                r = self.call("eval", {"js": js}, timeout=8.0)
                last = bool(r.get("result"))
                hit = last
            if hit:
                return {"ok": True, "found": True}
            time.sleep(0.45)
        return {"ok": False, "found": False, "error": "等待超时", "last": last,
                "selector": selector or None, "text": text or None}

    # ------------------------------------------------------------ 导航 / 历史
    def _home_url(self) -> str:
        bh = self._bh()
        if bh is None:
            return HOME_URL
        return f"https://{bh.vhost}/{bh.entry}"

    def open(self, url: str, wait: float = 25.0) -> Dict[str, Any]:
        url = self._normalize(url)
        st = self.ensure(url)
        if not st.get("ok"):
            return st
        bh = self._bh()
        bh.navigate(url)
        deadline = time.time() + max(2.0, float(wait))
        last: Dict[str, Any] = {}
        while time.time() < deadline:
            time.sleep(0.5)
            last = self.state()
            w = last.get("window") or {}
            if w.get("ready") == "complete" and (w.get("textLength") or 0) > 50:
                try:
                    self.inject()
                except Exception as e:
                    swallow.note("browser.open.inject", e)
                return {"ok": True, "url": w.get("url"), "title": w.get("title"), **last}
        return {"ok": False, "error": "页面加载超时", "state": last}

    def home(self) -> Dict[str, Any]:
        self.ensure(HOME_URL)
        bh = self._bh()
        if bh is not None:
            bh.navigate(self._home_url())
        return self.state()

    def panel(self, timeout: float = 20.0) -> Dict[str, Any]:
        self.ensure()
        bh = self._bh()
        if bh is None:
            return {"ok": False, "error": "内嵌浏览器未就绪"}
        bh.navigate(f"https://{bh.vhost}/fastmoss_api_panel.html")
        deadline = time.time() + max(2.0, float(timeout))
        last: Dict[str, Any] = {}
        while time.time() < deadline:
            time.sleep(0.4)
            last = self.state()
            w = last.get("window") or {}
            if w.get("ready") == "complete" and (w.get("textLength") or 0) > 20:
                return {"ok": True, "url": w.get("url"), "title": w.get("title"), **last}
        return {"ok": False, "error": "API 控制台加载超时", "state": last}

    def back(self) -> Dict[str, Any]:
        bh = self._bh()
        if bh is None:
            return {"ok": False, "error": "内嵌浏览器未就绪"}
        bh.back()
        return {"ok": True}

    def forward(self) -> Dict[str, Any]:
        bh = self._bh()
        if bh is None:
            return {"ok": False, "error": "内嵌浏览器未就绪"}
        bh.forward()
        return {"ok": True}

    def reload(self) -> Dict[str, Any]:
        bh = self._bh()
        if bh is None:
            return {"ok": False, "error": "内嵌浏览器未就绪"}
        bh.reload()
        return {"ok": True}

    # ------------------------------------------------------------ 标签页（第二实例单标签语义）
    def tabs(self) -> Dict[str, Any]:
        st = self.state()
        return {"ok": True, "tabs": st.get("tabs"), "active": st.get("active"),
                "count": st.get("count"), "max": 1}

    def new_tab(self, url: str = HOME_URL, activate: bool = True) -> Dict[str, Any]:
        st = self.ensure(HOME_URL)
        if not st.get("ok"):
            return st
        bh = self._bh()
        bh.navigate(self._normalize(url))
        return self.state()

    def close_tab(self, tab_id: Optional[int] = None) -> Dict[str, Any]:
        # 第二实例阶段一单标签：无可关闭的其它标签，返回当前状态。
        return self.state()

    def switch_tab(self, tab_id: Optional[int] = None, index: Optional[int] = None) -> Dict[str, Any]:
        return self.state()

    # ------------------------------------------------------------ 缓存 / Cookie / 上传 / 下载
    def clear_cache(self) -> Dict[str, Any]:
        """只清网页 DiskCache / CacheStorage，保留 Cookie 和登录态。"""
        if not self.running():
            return {"ok": False, "error": "内嵌浏览器未打开"}
        from . import cache_cleaner
        return cache_cleaner.clean_browser_cache()

    def screenshot(self, path: str) -> Dict[str, Any]:
        bh = self._bh()
        if bh is None:
            return {"ok": False, "error": "内嵌浏览器未就绪"}
        return bh.screenshot(str(path or ""))

    def cookies(self, url: str = "") -> Dict[str, Any]:
        bh = self._bh()
        if bh is None:
            return {"ok": False, "error": "内嵌浏览器未就绪"}
        return bh.cookies(url)

    def upload_files(self, files) -> Dict[str, Any]:
        bh = self._bh()
        if bh is None:
            return {"ok": False, "error": "内嵌浏览器未就绪"}
        if isinstance(files, str):
            files = [files]
        files = [str(f) for f in (files or []) if str(f or "").strip()]
        bh.set_uploads(files)
        return {"ok": True, "pending": len(files), "files": files}

    def downloads(self) -> Dict[str, Any]:
        bh = self._bh()
        if bh is None:
            return {"ok": False, "downloads": []}
        return {"ok": True, "downloads": bh.downloads()}

    # ------------------------------------------------------------ 网页拾取
    def inject(self) -> Dict[str, Any]:
        return self._eval(DOCK_JS, timeout=8.0)

    def _pick_start(self) -> Dict[str, Any]:
        return self._eval(PICK_JS, timeout=12.0)

    def _pick_state(self) -> Dict[str, Any]:
        picked = self._eval("return window.__xy_picked;", timeout=8.0).get("result")
        err = self._eval("return window.__xy_pick_error || null;", timeout=8.0).get("result")
        return {"ok": True, "picked": picked, "error": err}

    def pick_element(self, timeout: float = 120.0) -> Dict[str, Any]:
        st = self.ensure()
        if not st.get("ok"):
            return st
        r = self._pick_start()
        if not r.get("ok"):
            return r
        deadline = time.time() + max(5.0, float(timeout))
        while time.time() < deadline:
            time.sleep(0.35)
            s = self._pick_state()
            if s.get("picked"):
                return {"ok": True, **(s.get("picked") or {})}
            if s.get("error") == "cancelled":
                return {"ok": False, "error": "已取消网页拾取"}
            if not self.running():
                return {"ok": False, "error": "内嵌浏览器已退出"}
        return {"ok": False, "error": "网页拾取超时"}


def browser() -> BrowserService:
    return BrowserService.get()
