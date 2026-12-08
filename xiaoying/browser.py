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
    _inst: Optional["BrowserService"] = None

    def __init__(self) -> None:
        self._last_id = 0
        self._proc: Optional[subprocess.Popen] = None
        self._call_lock = threading.RLock()

    @classmethod
    def get(cls) -> "BrowserService":
        if cls._inst is None:
            cls._inst = BrowserService()
        return cls._inst

    # ------------------------------------------------------------ 生命周期
    def info(self) -> Dict[str, Any]:
        return _read_json(INFO_PATH) or {}

    def running(self) -> bool:
        info = self.info()
        return bool(info.get("ready")) and _pid_alive(int(info.get("pid") or 0))

    def start(self, url: str = DEFAULT_URL, timeout: float = 30.0) -> Dict[str, Any]:
        if self.running():
            return {"ok": True, "already": True, **self.info()}
        RUNTIME.mkdir(parents=True, exist_ok=True)
        # 先终止上一轮残留的浏览器宿主（可能已崩溃但 json 仍标 ready），
        # 避免旧进程持有命令文件句柄导致新一轮写 tmp 被拒（WinError 5）。
        old_pid = int(self.info().get("pid") or 0)
        if old_pid and _pid_alive(old_pid):
            try:
                subprocess.run(["taskkill", "/PID", str(old_pid), "/F"],
                               capture_output=True, timeout=8,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception as e:
                swallow.note("browser:start:353", e)
        for p in (CMD_PATH, RESP_PATH, INFO_PATH, LOCK_PATH, CANCEL_PATH,
                  CMD_PATH.with_suffix(".json.tmp"), RESP_PATH.with_suffix(".json.tmp"),
                  INFO_PATH.with_suffix(".json.tmp")):
            # 旧宿主刚被 taskkill，句柄可能还没释放：WinError 32/5 等一下再删，
            # 这是启动时的常态，不该记进异常账本（以前每次重启都刷一条 PermissionError）。
            for attempt in range(3):
                try:
                    p.unlink()
                    break
                except FileNotFoundError:
                    break
                except PermissionError:
                    if attempt >= 2:
                        break
                    time.sleep(0.15 * (attempt + 1))
                except Exception as e:
                    swallow.note("browser:start:360", e)
                    break
        py = ROOT / "py" / "pythonw.exe"
        if not py.exists():
            py = ROOT / "py" / "python.exe"
        if not py.exists():
            py = Path("pythonw.exe")
        token = _ensure_token()
        if not token:
            return {"ok": False, "error": "浏览器命令 token 生成失败，拒绝启动无鉴权浏览器"}
        # 浏览器配置：账号 profile → 独立存储目录；代理 host:port（非法/为空直连）。
        try:
            from . import config as _cfgmod
            _bcfg = (_cfgmod.load_config().get("browser") or {})
        except Exception:
            _bcfg = {}
        storage = profile_storage(_bcfg.get("profile") or "")
        proxy = str(_bcfg.get("proxy") or "").strip()
        ua = str(_bcfg.get("user_agent") or "").strip()
        cmd = [str(py), str(HOST_SCRIPT), "--url", url,
               "--storage", str(storage),
               "--token", token]
        if proxy_arg(proxy):
            cmd.extend(["--proxy", proxy])
        if ua:
            cmd.extend(["--user-agent", ua])
        # 运行时目录选错会让建标签直接抛 E_UNEXPECTED（详见 pick_webview2_runtime）
        _rt = pick_webview2_runtime(ROOT)
        if _rt:
            cmd.extend(["--webview2-runtime", _rt])
        self._proc = subprocess.Popen(
            cmd, cwd=str(ROOT),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        deadline = time.time() + timeout
        while time.time() < deadline:
            info = self.info()
            if info.get("ready") and _pid_alive(int(info.get("pid") or 0)):
                return {"ok": True, **info}
            if info.get("error"):
                return {"ok": False, "error": describe_startup_error(info["error"])}
            time.sleep(0.4)
        return {"ok": False, "error": "内置浏览器启动超时", "pid": getattr(self._proc, "pid", 0)}

    def ensure(self, url: str = DEFAULT_URL, timeout: float = 30.0) -> Dict[str, Any]:
        if self.running():
            return {"ok": True, "already": True, **self.info()}
        return self.start(url, timeout)

    def close(self) -> Dict[str, Any]:
        if not self.running():
            return {"ok": True, "running": False}
        try:
            self.call("close", {}, timeout=8, auto_start=False)
        except Exception as e:
            swallow.note("browser:close:415", e)
        pid = int(self.info().get("pid") or 0)
        if pid and _pid_alive(pid):
            try:
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=8)
            except Exception as e:
                swallow.note("browser:close:421", e)
        # 收尾清掉命令/响应/取消残留，避免下次冷启动读到上一轮的脏响应。
        for p in (CMD_PATH, RESP_PATH, CANCEL_PATH):
            try:
                p.unlink()
            except Exception as e:
                swallow.note("browser:close:427", e)
        return {"ok": True, "running": False}

    def show(self) -> Dict[str, Any]:
        return self.call("show", {}, timeout=10)

    # ------------------------------------------------------------ 指令通道
    def _default_timeout(self) -> float:
        """IPC 默认超时：取 config.browser.call_timeout，区间 5..120，失败兜底 20s。"""
        try:
            from . import config as _cfgmod
            b = (_cfgmod.load_config().get("browser") or {})
            return _to_timeout(b.get("call_timeout"), 20.0)
        except Exception as e:
            swallow.note("browser:_default_timeout:441", e)
            return 20.0

    def call(self, cmd: str, args: Optional[Dict[str, Any]] = None,
             timeout: Optional[float] = None, auto_start: bool = True) -> Dict[str, Any]:
        if timeout is None:
            timeout = self._default_timeout()
        timeout = float(timeout)
        with self._call_lock:
            try:
                with _cross_process_lock(LOCK_PATH, timeout=max(5.0, min(timeout, 30.0))):
                    return self._call_locked(cmd, args, timeout, auto_start)
            except TimeoutError as exc:
                return {"ok": False, "error": str(exc), "cmd": cmd}

    def _call_locked(self, cmd: str, args: Optional[Dict[str, Any]] = None,
                     timeout: float = 20.0, auto_start: bool = True) -> Dict[str, Any]:
        if auto_start and not self.running():
            st = self.ensure()
            if not st.get("ok"):
                return st
        token = _ensure_token()
        if not token:
            return {"ok": False, "error": "浏览器命令 token 不可用"}
        self._last_id = max(self._last_id + 1, int(time.time() * 1000) % 2147483647)
        cid = self._last_id
        # 没有取消文件是常态（每次调用都先清一次），不能当异常记：
        # 一轮 500 条会写几百条假异常，把真正的故障淹掉。
        with contextlib.suppress(FileNotFoundError, PermissionError):
            CANCEL_PATH.unlink()
        _write_json(CMD_PATH, {"id": cid, "cmd": cmd, "args": args or {},
                               "ts": time.time(), "sig": _cmd_sig(token, cid, cmd, args or {})})
        deadline = time.time() + timeout
        while time.time() < deadline:
            data = _read_json(RESP_PATH)
            if data and int(data.get("id", -2)) == cid:
                return data
            if data is None:
                # 没响应文件是常态（宿主还没写），不算异常：_read_json 无文件/权限/
                # 半截 JSON 都返回 None，这里清掉残留即可，不再进异常账本
                # （以前每条商品都要刷几十条假异常，把真正的错误埋掉）。
                with contextlib.suppress(FileNotFoundError, PermissionError):
                    RESP_PATH.unlink()
            if not self.running():
                return {"ok": False, "error": "内置浏览器进程已退出"}
            time.sleep(0.12)
        # 只取消“还没开始执行”的命令；已经在执行的命令由宿主自己收尾。
        try:
            _write_json(CANCEL_PATH, {"id": cid, "ts": time.time()})
        except Exception as e:
            swallow.note("browser:_call_locked:490", e)
        return {"ok": False, "error": f"内置浏览器指令超时：{cmd}", "id": cid}

    # ------------------------------------------------------------ 页面操作
    def open(self, url: str, wait: float = 25.0) -> Dict[str, Any]:
        if url not in (HOME_URL, "about:home"):
            if not url.startswith(("http://", "https://", "file:///", "xy://")):
                url = "https://" + url
        st = self.ensure(url)
        if not st.get("ok"):
            return st
        r = self.call("open", {"url": url}, timeout=12)
        if not r.get("ok"):
            return r
        deadline = time.time() + max(2.0, float(wait))
        last = {}
        while time.time() < deadline:
            time.sleep(0.5)
            last = self.state()
            w = last.get("window") or {}
            if w.get("ready") == "complete" and (w.get("textLength") or 0) > 50:
                try:
                    self.call("inject", {}, timeout=8)
                except Exception as e:
                    swallow.note("browser:open:514", e)
                return {"ok": True, "url": w.get("url"), "title": w.get("title"), **last}
        return {"ok": False, "error": "页面加载超时", "state": last}

    def clear_cache(self) -> Dict[str, Any]:
        """只清理网页 DiskCache / CacheStorage，保留 Cookie 和登录态。

        浏览器未打开时不自动拉起，交给设置页直接清理磁盘缓存。
        """
        if not self.running():
            return {"ok": False, "error": "内置浏览器未打开"}
        return self.call("clear_cache", {}, timeout=60, auto_start=False)

    def cookies(self, url: str = "") -> Dict[str, Any]:
        """读取当前页（或指定 URL）的 Cookie 列表。"""
        return self.call("cookies", {"url": url}, timeout=15)

    def upload_files(self, files) -> Dict[str, Any]:
        """暂存待上传文件，下次文件选择框弹出时自动注入。"""
        if isinstance(files, str):
            files = [files]
        return self.call("upload_files", {"files": list(files or [])}, timeout=15)

    def downloads(self) -> Dict[str, Any]:
        """读取最近下载记录（路径 / URL / 文件名）。"""
        return self.call("downloads", {}, timeout=10)

    def panel(self, timeout: float = 20.0) -> Dict[str, Any]:
        """在新建标签页里打开本机 FastMoss API 控制台。"""
        uri = str(PANEL_HTML)
        st = self.ensure(uri)
        if not st.get("ok"):
            return st
        r = self.call("panel", {}, timeout=15)
        if not r.get("ok"):
            return r
        deadline = time.time() + max(2.0, float(timeout))
        last = {}
        while time.time() < deadline:
            time.sleep(0.4)
            last = self.state()
            w = last.get("window") or {}
            if w.get("ready") == "complete" and (w.get("textLength") or 0) > 20:
                return {"ok": True, "url": w.get("url"), "title": w.get("title"), **last}
        return {"ok": False, "error": "API 控制台加载超时", "state": last}

    # ------------------------------------------------------------ 标签页 / 主页
    def home(self) -> Dict[str, Any]:
        self.ensure(HOME_URL)
        return self.call("home", {}, timeout=15)

    def new_tab(self, url: str = HOME_URL, activate: bool = True) -> Dict[str, Any]:
        self.ensure(HOME_URL)
        return self.call("new_tab", {"url": url, "activate": bool(activate)}, timeout=25)

    def close_tab(self, tab_id: Optional[int] = None) -> Dict[str, Any]:
        return self.call("close_tab", {"id": tab_id} if tab_id is not None else {}, timeout=15)

    def switch_tab(self, tab_id: Optional[int] = None, index: Optional[int] = None) -> Dict[str, Any]:
        args: Dict[str, Any] = {}
        if tab_id is not None:
            args["id"] = tab_id
        if index is not None:
            args["index"] = index
        return self.call("switch_tab", args, timeout=15)

    def tabs(self) -> Dict[str, Any]:
        return self.call("tabs", {}, timeout=10)

    def state(self) -> Dict[str, Any]:
        r = self.call("state", {}, timeout=10)
        return r

    def click(self, text: str = "", selector: str = "", index: int = 0,
              timeout: Optional[float] = 12.0) -> Dict[str, Any]:
        return self.call("click", {"text": text, "selector": selector, "index": index}, timeout=timeout)

    def click_xpath(self, xpath: str, index: int = 0) -> Dict[str, Any]:
        return self.call("click_xpath", {"xpath": xpath, "index": index}, timeout=15)

    def input_xpath(self, xpath: str, value: str, clear: bool = True,
                    submit: bool = False) -> Dict[str, Any]:
        return self.call("input_xpath", {"xpath": xpath, "value": value,
                                         "clear": clear, "submit": submit}, timeout=18)

    # ------------------------------------------------------------ 网页拾取
    def pick_element(self, timeout: float = 120.0) -> Dict[str, Any]:
        """在内置浏览器里点选一个元素，返回 CSS/XPath/属性描述。"""
        st = self.ensure()
        if not st.get("ok"):
            return st
        try:
            self.show()
        except Exception as e:
            swallow.note("browser:pick_element:607", e)
        r = self.call("pick_start", {}, timeout=12)
        if not r.get("ok"):
            return r
        deadline = time.time() + max(5.0, float(timeout))
        while time.time() < deadline:
            time.sleep(0.35)
            s = self.call("pick_state", {}, timeout=8)
            if s.get("picked"):
                return {"ok": True, **(s.get("picked") or {})}
            if s.get("error") == "cancelled":
                return {"ok": False, "error": "已取消网页拾取"}
            if not self.running():
                return {"ok": False, "error": "内置浏览器已退出"}
        return {"ok": False, "error": "网页拾取超时"}

    def input(self, label: str, value: str, selector: str = "",
              clear: bool = True, submit: bool = False) -> Dict[str, Any]:
        return self.call("input", {"label": label, "value": value, "selector": selector,
                                   "clear": clear, "submit": submit}, timeout=15)

    def press(self, key: str = "enter") -> Dict[str, Any]:
        return self.call("press", {"key": key}, timeout=10)

    def eval(self, js: str) -> Dict[str, Any]:
        return self.call("eval", {"js": js}, timeout=20)

    def text(self, selector: str = "body", limit: int = 20000) -> Dict[str, Any]:
        return self.call("text", {"selector": selector, "limit": int(limit)}, timeout=20)

    def rows(self, max_rows: int = 50) -> Dict[str, Any]:
        return self.call("rows", {"max": int(max_rows)}, timeout=20)

    def wait_for(self, text: Any = "", selector: Any = "",
                 timeout: float = 20.0) -> Dict[str, Any]:
        """等待元素 / 文案出现。

        selector / text 既接受单个字符串，也接受候选列表：任一命中即过。
        文案匹配做归一化（去空白、小写），降低平台改版 / 多语言导致的文案偏差。
        超时返回结构化缺口信息，供上层判空与台账记账。
        """
        sels = [selector] if isinstance(selector, str) and selector else list(selector or [])
        texts = [text] if isinstance(text, str) and text else list(text or [])
        deadline = time.time() + max(1.0, timeout)
        last = None
        while time.time() < deadline:
            hit = False
            if sels:
                js = ("(()=>{const S=" + json.dumps(sels, ensure_ascii=False) +
                      ";return S.some(s=>!!document.querySelector(s));})()")
                r = self.eval(js)
                last = bool(r.get("result"))
                hit = last
            elif texts:
                js = ("(()=>{const n=s=>(s||'').replace(/\\s+/g,'').toLowerCase();"
                      "const b=document.body?n(document.body.innerText):'';"
                      "const T=" + json.dumps(texts, ensure_ascii=False) +
                      ".map(n);return T.some(t=>b.includes(t));})()")
                r = self.eval(js)
                last = bool(r.get("result"))
                hit = last
            if hit:
                return {"ok": True, "found": True}
            time.sleep(0.45)
        return {"ok": False, "found": False, "error": "等待超时", "last": last,
                "selector": selector or None, "text": text or None}

    def screenshot(self, path: str = "") -> Dict[str, Any]:
        p = Path(path) if path else (RUNTIME / "browser_shot.png")
        if not p.is_absolute():
            p = RUNTIME / p
        if p.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            p = p.with_suffix(".png")
        return self.call("screenshot", {"path": str(p)}, timeout=20)

    def back(self) -> Dict[str, Any]:
        return self.call("back", {}, timeout=10)

    def reload(self) -> Dict[str, Any]:
        return self.call("reload", {}, timeout=10)


def browser() -> BrowserService:
    return BrowserService.get()
