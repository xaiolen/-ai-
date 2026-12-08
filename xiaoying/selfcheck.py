# -*- coding: utf-8 -*-
"""一键自检 + 自动修复。

目标：新机器跑起来后，模型、Ollama、端口、WebView2、核心文件任一不对，
不需要看懂日志，也不会直接闪退；这个脚本会：
1) 检查配置、核心文件、Python/运行库、显卡驱动、Ollama、模型、端口、磁盘、WebView2；
2) 能自动修的当场修：缺配置→重建；Ollama 没起→拉起；模型没下→自动拉；
   A 档 8081 拒绝连接 / 无 N 卡 / 显存不足→自动切 B8（Ollama 11434）；GPU 坏输出→CPU 兜底；
3) 修不了的核心文件缺失→直接报告缺哪些文件，提示从仓库重新拉取；
4) 结果写 runtime/selfcheck/latest.json + latest.txt，设置页/启动页可直接展示。
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import config as cfg_mod
from . import endpoints
from . import __version__
from .config import ROOT, apply_active_profile, load_config, save_config

REPORT_DIR = ROOT / "runtime" / "selfcheck"
WEBVIEW_SETUP = [
    ROOT / "runtime" / "webview2" / "MicrosoftEdgeWebView2Setup.exe",
    ROOT / "repair" / "MicrosoftEdgeWebView2Setup.exe",
]
# 缺任何一个，新机器上就是"双击没反应"的死包（v3.24.2 真踩过：漏 18 个根文件，
# 包体从 38MB 掉到 25.8MB，本机因卸载残留看不出来）。根目录启动件必须逐项盯住。
REQUIRED_FILES = [
    "run.py",
    "启动.bat",
    "安装依赖.bat",
    "自检修复.bat",
    "补取运行资源.bat",
    "启动.sh",
    "doctor.py",
    "selfcheck_run.py",
    "fetch_assets.py",
    "run_autopilot.py",
    "run_gateway.py",
    "xiaoying_browser_host.py",
    "config.example.json",
    "requirements.txt",
    "README.md",
    "xiaoying/app.py",
    "xiaoying/vision.py",
    "xiaoying/assistant.py",
    "xiaoying/config.py",
    "xiaoying/selection_ui.py",
    "xiaoying/chat_float.py",
    "xiaoying/playwright_fetch.py",
    "xiaoying/selfcheck.py",
    "xiaoying/pace.py",
    "xiaoying/browser.py",
    "xiaoying/web_host.py",
    "xiaoying/diag_pack.py",
    "xiaoying/web_shell.py",
    "docs/pages/pick.html",
    "docs/pages/lib.html",
    "docs/pages/profit.html",
    "docs/js/echarts.min.js",
]


def _url_ok(url: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            r.read(256)
        return True
    except Exception:
        return False


def _json(url: str, timeout: float = 3.0) -> Dict[str, Any]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "ignore"))
            return data if isinstance(data, dict) else {}
    except Exception as e:
        return {"_error": str(e)}


def _run(cmd: List[str], timeout: int = 30, cwd: Optional[Path] = None) -> subprocess.CompletedProcess:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    # 必须钉死编码：中文 Windows 上 nvidia-smi / wmic / tasklist 都吐 GBK，
    # 交给默认解码会在读线程里抛 UnicodeDecodeError，整条自检线程直接死。
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, creationflags=flags)


class SelfCheck:
    def __init__(self, auto_fix: bool = True, log=None, on_profile_change=None,
                 pull_model: bool = True):
        self.auto_fix = auto_fix
        self.log = log or (lambda *a, **k: None)
        self.on_profile_change = on_profile_change
        self.pull_model = pull_model
        self.items: List[Dict[str, Any]] = []
        self.fixes: List[str] = []
        self.cfg: Dict[str, Any] = {}
        self.root = ROOT

    # ------------------------------------------------------------------ 记录
    def _add(self, key: str, title: str, ok: Optional[bool], detail: str = "",
             fix: str = "") -> None:
        self.items.append({"key": key, "title": title,
                           "ok": ok, "detail": detail, "fix": fix})
        self.log(f"[自检] {title}: {'OK' if ok else ('待处理' if ok is False else '提示')} {detail}")

    def _fixed(self, text: str) -> None:
        self.fixes.append(text)
        self.log(f"[自检] 已修复：{text}", "ok")

    # ------------------------------------------------------------------ 单项
    def check_config(self) -> None:
        path = self.root / "config.json"
        if not path.exists():
            try:
                self.cfg = load_config(path)
                save_config(self.cfg)
                self._fixed("缺少 config.json，已按默认配置重建")
                self._add("config", "配置文件", True, "已重建 config.json")
            except Exception as e:
                self._add("config", "配置文件", False, f"重建失败：{e}", "从仓库重新拉取完整代码或手动替换 config.json")
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(raw, dict):
                raise ValueError("根节点不是对象")
            self.cfg = load_config(path)
            self._add("config", "配置文件", True, f"{len(raw)} 个字段")
        except Exception as e:
            try:
                shutil.copy2(path, path.with_suffix(".json.bad"))
            except Exception:
                pass
            try:
                defaults = load_config()
                defaults["_path"] = str(path)
                save_config(defaults)
                self.cfg = load_config(path)
                self._fixed("config.json 解析失败，已备份为 config.json.bad 并重建")
                self._add("config", "配置文件", True, "已重建，原文件已备份")
            except Exception as e2:
                self._add("config", "配置文件", False, f"{e}；重建也失败：{e2}", "重装或手动替换 config.json")

    def check_files(self) -> None:
        missing = [f for f in REQUIRED_FILES if not (self.root / f).exists()]
        py = self.root / "py" / "python.exe"
        exe_ok = py.exists() or Path(sys.executable).exists()
        if not missing and exe_ok:
            self._add("files", "核心文件", True, f"{len(REQUIRED_FILES)} 个文件齐全")
            return
        detail = "缺少：" + ", ".join(missing) if missing else "内置 Python 缺失"
        self._add("files", "核心文件", False, detail,
                  "从 GitHub 仓库重新拉取完整代码（git pull 或重新 clone）")

    def check_hardware(self) -> None:
        info: Dict[str, Any] = {"cpu": platform.processor() or "unknown",
                                "ram_gb": round(self._ram_gb(), 1),
                                "gpu": "未检测到 NVIDIA",
                                "vram_gb": 0.0,
                                "driver": ""}
        try:
            r = _run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version",
                      "--format=csv,noheader,nounits"], timeout=8)
            line = (r.stdout or "").strip().splitlines()[0] if r.returncode == 0 and r.stdout.strip() else ""
            if line:
                parts = [x.strip() for x in line.split(",")]
                info["gpu"] = parts[0] if parts else "NVIDIA"
                info["vram_gb"] = round(float(parts[1]) / 1024, 1) if len(parts) > 1 else 0.0
                info["driver"] = parts[2] if len(parts) > 2 else ""
        except Exception as e:
            info["driver_error"] = str(e)[:160]
        info["_probe_error"] = info.get("driver_error", "")
        if not info["driver"]:
            # nvidia-smi 读不到驱动，但系统设备里能看到 N 卡 → 驱动未装/驱动服务异常
            try:
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                r2 = subprocess.run(
                    ["powershell", "-NoProfile", "-Command",
                     "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=12, creationflags=flags)
                names = [x.strip() for x in (r2.stdout or "").splitlines() if x.strip()]
                nv = next((x for x in names if "nvidia" in x.lower()), "")
                if nv:
                    info["gpu"] = nv
                    info["driver_error"] = info.get("driver_error") or \
                        "系统能看到 N 卡，但 nvidia-smi 读不到驱动；驱动未装或驱动服务异常"
            except Exception:
                pass

        if info.get("gpu") and info["gpu"] != "未检测到 NVIDIA" \
                and "nvidia" in str(info["gpu"]).lower() \
                and info.get("driver_error") and not info["driver"]:
            self._add("hardware", "硬件与显卡驱动", False,
                      f"CPU {info['cpu'][:28]} · 内存 {info['ram_gb']}GB · "
                      f"{info['gpu']} · 驱动读取失败：{str(info.get('driver_error'))[:120]}",
                      "到 NVIDIA 官网更新驱动；不会自动装驱动。更新前程序会用 CPU/3B 档兜底")
            self._hw = info
            return

        try:
            major = int(str(info["driver"]).split(".")[0])
        except Exception:
            major = 0
        if major and major < 535:
            self._add("hardware", "硬件与显卡驱动", None,
                      f"CPU {info['cpu'][:28]} · 内存 {info['ram_gb']}GB · "
                      f"{info['gpu']} {info['vram_gb']}GB · 驱动 {info['driver']}（偏旧）",
                      "建议更新到 550 以上驱动；不自动安装，避免黑屏/蓝屏")
        else:
            bad = info["vram_gb"] < 7
            self._add("hardware", "硬件与显卡驱动",
                      None if bad else True,
                      f"CPU {info['cpu'][:28]} · 内存 {info['ram_gb']}GB · "
                      f"{info['gpu']} {info['vram_gb']}GB · 驱动 {info['driver'] or '未知'}",
                      "显存不足 7GB，自动走 CPU/3B 档" if bad else "")
        self._hw = info

    def _ram_gb(self) -> float:
        try:
            import psutil  # type: ignore
            return psutil.virtual_memory().total / (1024 ** 3)
        except Exception:
            pass
        try:
            if os.name == "nt":
                import ctypes
                class _Mem(ctypes.Structure):
                    _fields_ = [("dwLength", ctypes.c_ulong),
                                ("dwMemoryLoad", ctypes.c_ulong),
                                ("ullTotalPhys", ctypes.c_ulonglong),
                                ("ullAvailPhys", ctypes.c_ulonglong),
                                ("ullTotalPageFile", ctypes.c_ulonglong),
                                ("ullAvailPageFile", ctypes.c_ulonglong),
                                ("ullTotalVirtual", ctypes.c_ulonglong),
                                ("ullAvailVirtual", ctypes.c_ulonglong),
                                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
                m = _Mem()
                m.dwLength = ctypes.sizeof(_Mem)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                    return m.ullTotalPhys / (1024 ** 3)
        except Exception:
            pass
        try:
            if os.name == "nt":
                out = subprocess.check_output(
                    ["wmic", "ComputerSystem", "get", "TotalPhysicalMemory", "/value"],
                    text=True, encoding="utf-8", errors="replace",
                    timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                for line in out.splitlines():
                    if "=" in line:
                        return int(line.split("=", 1)[1]) / (1024 ** 3)
        except Exception:
            pass
        return 0.0

    def check_ollama(self) -> None:
        from .ollama_manager import OllamaManager
        self.om = OllamaManager(self.cfg, self.log)
        tags = _json(f"{endpoints.ollama_base()}/api/tags", timeout=2)
        if tags.get("models") is not None:
            self._add("ollama", "Ollama 服务", True, "11434 已就绪")
            return
        if not self.auto_fix:
            self._add("ollama", "Ollama 服务", False, "未启动", "启动 Ollama 或点“一键修复”")
            return
        r = self.om.ensure()
        if r.get("ok"):
            self._fixed("Ollama 未启动，已自动拉起")
            self._add("ollama", "Ollama 服务", True, "已自动启动")
        else:
            self._add("ollama", "Ollama 服务", False, str(r.get("error") or "启动失败"),
                      "重新安装含内置 Ollama 的安装包")

    def check_profile(self) -> None:
        """A 档 8081 是历史坑：没有 GGUF 服务就自动回 B8，不再让用户看到拒绝连接。"""
        prof = str(self.cfg.get("active_profile") or "A")
        vision = ((self.cfg.get("endpoints") or {}).get("vision") or {}).get("base_url") or ""
        if prof == "A":
            if _url_ok(vision.rstrip("/") + "/models", 2.0):
                self._add("profile", "模型档位", True, f"当前 A · {vision}")
                return
            if not self.auto_fix:
                self._add("profile", "模型档位", False, f"A 档 {vision} 拒绝连接",
                          "切换到 B8（Ollama 11434）")
                return
            try:
                self.cfg["active_profile"] = "B8"
                apply_active_profile(self.cfg, "B8")
                save_config(self.cfg)
                if self.on_profile_change:
                    try:
                        self.on_profile_change("B8")
                    except Exception as e:
                        self.log(f"[自检] 运行时切档回调失败：{e}", "warn")
                self.cfg = load_config()
                self._fixed("A 档 8081 不可达，已自动切到 B8（Ollama 11434）")
                self._add("profile", "模型档位", True, "已切换到 B8 · Ollama 11434")
            except Exception as e:
                self._add("profile", "模型档位", False, f"切换 B8 失败：{e}", "手动切换模型档位")
            return
        if prof == "cloud":
            key = ((self.cfg.get("endpoints") or {}).get("chat") or {}).get("api_key") or ""
            if not key or key == "local":
                self._add("profile", "模型档位", False, "cloud 档没有 API Key",
                          "切回本地 B8 或填写 Key")
            else:
                self._add("profile", "模型档位", True, f"当前 cloud · {self.cfg['endpoints']['chat'].get('base_url')}")
            return
        self._add("profile", "模型档位", True, f"当前 {prof} · {vision}")

    def check_model(self) -> None:
        prof = str(self.cfg.get("active_profile") or "B8")
        if prof == "cloud":
            self._add("model", "AI 模型", None, "cloud 档不在本地自检下载")
            return
        base = str((self.cfg.get("llm") or {}).get("base_url") or "")
        model = str((self.cfg.get("llm") or {}).get("model") or "")
        if not base.startswith("http://127.0.0.1") and not base.startswith("http://localhost"):
            self._add("model", "AI 模型", None, "云端/局域网端点，跳过本地模型检查")
            return
        tags = _json(f"{endpoints.ollama_base()}/api/tags", timeout=2)
        names = [str(m.get("name") or "") for m in (tags.get("models") or []) if isinstance(m, dict)]
        if model and any(n == model or n.split(":")[0] == model.split(":")[0] for n in names):
            self._add("model", "AI 模型", True, f"{model} 已就绪（{len(names)} 个本地模型）")
            return
        if not self.auto_fix:
            self._add("model", "AI 模型", False, f"缺少 {model or 'qwen2.5vl:3b'}",
                      "首次运行会自动下载，或点“一键修复”")
            return
        if not self.pull_model:
            self._add("model", "AI 模型", None, f"{model or 'qwen2.5vl:3b'} 未就绪，主程序会后台拉取")
            return
        target = model or "qwen2.5vl:3b"
        self._add("model", "AI 模型", None, f"{target} 未下载，开始后台拉取（首次约 3GB）…")
        from .ollama_manager import OllamaManager
        r = OllamaManager(self.cfg, self.log).optional_pull(target)
        if r.get("ok"):
            self._fixed(f"模型 {target} 缺失，已自动下载")
            self._add("model", "AI 模型", True, f"{target} 下载完成")
        else:
            self._add("model", "AI 模型", False, f"{target} 下载失败",
                      "检查网络/磁盘，或联系发安装包的人补模型分卷")

    def check_endpoint(self) -> None:
        ep = (self.cfg.get("endpoints") or {}).get("chat") or {}
        base = str(ep.get("base_url") or (self.cfg.get("llm") or {}).get("base_url") or "")
        if not base:
            self._add("endpoint", "模型端点", False, "没有配置端点", "切回 B8 或填写端点")
            return
        if not base.startswith(("http://127.0.0.1", "http://localhost")):
            self._add("endpoint", "模型端点", None, f"外部端点 {base}，需联网/Key")
            return
        ok = _url_ok(base.rstrip("/") + "/models", 2.5)
        if ok:
            self._add("endpoint", "模型端点", True, base)
            return
        # 只在自动修复时，把非 11434 的本地端点拉回 B8
        if self.auto_fix and str(endpoints.ollama_port()) not in base:
            try:
                self.cfg["active_profile"] = "B8"
                apply_active_profile(self.cfg, "B8")
                save_config(self.cfg)
                if self.on_profile_change:
                    try:
                        self.on_profile_change("B8")
                    except Exception as e:
                        self.log(f"[自检] 运行时切档回调失败：{e}", "warn")
                self.cfg = load_config()
                self._fixed(f"端点 {base} 不可达，已切回 Ollama {endpoints.ollama_netloc()}")
                self._add("endpoint", "模型端点", True, f"已切回 {endpoints.ollama_v1()}")
                return
            except Exception as e:
                self._add("endpoint", "模型端点", False, f"{base} 不可达；切换失败：{e}", "手动检查端口")
                return
        self._add("endpoint", "模型端点", False, f"{base} 不可达", "Ollama 未监听，点修复或重装")

    def check_playwright(self) -> None:
        """检查无头抓取能力：Playwright 包 + Edge/包内 Chromium。"""
        try:
            import importlib.util
            has_pkg = importlib.util.find_spec("playwright") is not None
        except Exception:
            has_pkg = False
        edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
        if not edge.exists():
            edge = Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")
        has_edge = edge.exists()
        bundled = ROOT / "runtime" / "ms-playwright"
        has_chromium = False
        try:
            has_chromium = bundled.exists() and any(
                p.name.startswith("chromium-") for p in bundled.iterdir())
        except Exception:
            has_chromium = False
        if has_pkg and (has_edge or has_chromium):
            engine = "Edge" if has_edge else "包内 Chromium"
            self._add("playwright", "无头后台抓取", True,
                      f"Playwright + {engine} 可用")
        elif has_pkg:
            self._add("playwright", "无头后台抓取", None,
                      "Playwright 已装，但未找到 Edge/包内 Chromium；会回退静态抓取")
        else:
            self._add("playwright", "无头后台抓取", False,
                      "Playwright 未安装；抖音榜单会回退静态抓取",
                      "重新安装本版本，或执行 py\\python.exe -m pip install playwright")

    def check_runtime(self) -> None:
        self.check_playwright()
        # WebView2
        found = False
        for p in (ROOT / "runtime" / "webview2",):
            if p.exists() and list(p.rglob("msedgewebview2.exe")):
                found = True
        if not found:
            import glob
            for base in (os.environ.get("LOCALAPPDATA", ""),
                         r"C:\Program Files (x86)\Microsoft\EdgeWebView",
                         r"C:\Program Files\Microsoft\EdgeWebView"):
                if base and glob.glob(os.path.join(base, "Application", "*", "msedgewebview2.exe")):
                    found = True
                    break
                if base and glob.glob(os.path.join(base, "EdgeWebView", "Application", "*", "msedgewebview2.exe")):
                    found = True
                    break
        if found:
            self._add("webview2", "WebView2", True, "已安装")
        else:
            fixed = False
            if self.auto_fix:
                setup = next((p for p in WEBVIEW_SETUP if p.exists()), None)
                if setup:
                    try:
                        _run([str(setup), "/silent", "/install"], timeout=180)
                        fixed = True
                        self._fixed("WebView2 缺失，已自动安装运行库")
                    except Exception as e:
                        self._add("webview2", "WebView2", False, f"自动安装失败：{e}", "手动安装 Evergreen Runtime")
                        return
            self._add("webview2", "WebView2", True if fixed else False,
                      "已自动安装" if fixed else "缺少 WebView2（内置浏览器会打不开）",
                      "" if fixed else "安装包内 WebView2 运行库或手动安装")

    def check_disk(self) -> None:
        try:
            free = shutil.disk_usage(str(self.root)).free / (1024 ** 3)
            ok = free >= 2.0
            self._add("disk", "磁盘空间", ok, f"剩余 {free:.1f}GB",
                      "" if ok else "至少留 2GB 给模型和运行日志")
        except Exception as e:
            self._add("disk", "磁盘空间", False, str(e), "检查安装目录所在磁盘")


    def check_storage(self) -> None:
        """数据必须留在软件所在盘：以前临时文件会掉进 C:\\Users\\...\\Temp。"""
        try:
            import tempfile
            from .config import TMP_DIR
        except Exception as e:
            self._add("storage", "数据落盘", None, f"判定失败：{e}", "")
            return
        tmp = Path(tempfile.gettempdir())
        root_drv = (self.root.drive or "C:").upper()
        tmp_drv = (tmp.drive or "C:").upper()
        sys_drv = (os.environ.get("SystemDrive", "C:") or "C:").upper()
        try:
            probe = tmp / "xiaoying_probe.txt"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            writable = True
        except Exception:
            writable = False
        detail = f"临时目录 {tmp}（{tmp_drv}）· 安装在 {root_drv}"
        if not writable:
            self._add("storage", "数据落盘", False, detail + " · 不可写",
                      "给该目录写权限，或设环境变量 XIAOYING_TMP 指到别处再重启")
        elif tmp_drv != root_drv:
            self._add("storage", "数据落盘", False, detail + " · 临时目录跑到别的盘了",
                      f"设环境变量 XIAOYING_TMP={TMP_DIR} 后重启软件")
        elif sys_drv and root_drv == sys_drv:
            self._add("storage", "数据落盘", None, detail + " · 软件装在系统盘",
                      "建议重装到 D 盘等非系统盘，或用 XIAOYING_TMP 把临时目录挪走")
        else:
            self._add("storage", "数据落盘", True, detail + " · 没往系统盘写")

    # ---------------------------------------------------------- FastMoss 登录态
    # 只留"像登录凭证"的名字；uid/sat 太泛（_rdt_uuid 会误判），已剔除
    _AUTH_HINTS = ("token", "sessionid", "session_id", "jsessionid", "phpsessid",
                   "auth", "login", "jwt", "sso", "user_id", "member", "remember",
                   "access_key", "refresh", "satoken", "aspnet", "fd_tk")
    _TRACK_HINTS = ("_ga", "_gid", "_gcl", "_fbp", "_ttp", "_tt", "hm_lvt", "hm_lp",
                    "yjsu", "rdt_uuid", "amplitude", "fp_visid", "fp_idt", "utm",
                    "gdpr", "viewport", "_clck", "_clsk", "_uetsid", "csrftoken",
                    "_csrf", "_xsrf", "_lrbc", "mp_", "ide", "tid")

    def _fm_login_state(self) -> tuple:
        """读内置浏览器档案里的 FastMoss cookie，判「有凭证 / 只有埋点 / 空」。

        返回 (state, detail)：state 取 True / None / False；只读副本，不碰运行中
        的文件锁。sqlite 不可用或读不动时退回 None，绝不让自检崩。
        """
        prof = self.root / "runtime" / "browser_data"
        db = prof / "EBWebView" / "Default" / "Network" / "Cookies"
        if not db.exists():
            cands = [x for x in prof.rglob("Cookies") if x.stat().st_size] if prof.exists() else []
            db = cands[0] if cands else None
        if not db or not db.exists() or not db.stat().st_size:
            return None, "浏览器档案里还没有 cookie，说明没登录过 FastMoss"
        try:
            import shutil
            import sqlite3
            import tempfile
            tmp = Path(tempfile.gettempdir()) / ("ck_probe_%d.db" % db.stat().st_size)
            shutil.copyfile(db, tmp)
            con = sqlite3.connect(tmp.as_uri() + "?mode=ro", uri=True)
            try:
                rows = con.execute("select name, host_key from cookies "
                                   "where lower(host_key) like '%fastmoss%'").fetchall()
            finally:
                con.close()
            try:
                tmp.unlink()
            except Exception:
                pass
        except Exception as e:
            return None, f"cookie 库读不了（{type(e).__name__}），无法判定登录态"
        if not rows:
            return False, "档案里没有 FastMoss 域的 cookie，跑网页选品会停在登录页"
        names = [str(r[0] or "").lower() for r in rows]
        # 先按埋点排除，再认凭证：避免 _rdt_uuid 这类统计 cookie 冒充登录态
        track = [n for n in names if any(h in n for h in self._TRACK_HINTS)]
        auth = [n for n in names if n not in track
                and any(h in n for h in self._AUTH_HINTS)]
        if auth:
            return True, f"检测到登录凭证（{len(auth)} 条，如 {auth[0]}），网页选品可直接跑"
        if len(names) == len(track):
            return False, (f"只有埋点统计 cookie（{len(names)} 条，如 {names[0]}），"
                           "判定未登录，网页选品会停在登录页")
        return None, f"cookie {len(names)} 条，认不出登录凭证，建议登录一次确认"


    def check_browser(self) -> None:
        """FastMoss 网页选品依赖的三件事：浏览器活着 / 登录态在不在 / API Key。"""
        host = self.root / "runtime" / "browser_host.json"
        state, detail = None, "还没启动过内置浏览器（选品页点「开始选品」会自动拉起）"
        if host.exists():
            info = {}
            try:
                info = json.loads(host.read_text(encoding="utf-8-sig")) or {}
            except Exception as e:
                detail = f"browser_host.json 读不了：{e}"
            pid = int(info.get("pid") or 0) if isinstance(info, dict) else 0
            alive = False
            if pid:
                try:
                    os.kill(pid, 0)
                    alive = True
                except Exception:
                    alive = False
            if isinstance(info, dict) and info:
                if alive:
                    state = True
                    detail = (f"进程 {pid} 在跑 · 端口 {info.get('port')} "
                              f"· {info.get('status') or 'ready'}")
                else:
                    detail = f"上次记录的进程 {pid} 已退出（要用时会自动拉起，正常）"
        self._add("browser", "内置浏览器", state, detail,
                  "" if state else "打开「半自动选品」点开始选品即可自动拉起")

        state, detail = self._fm_login_state()
        self._add("fm_login", "FastMoss 登录态", state, detail,
                  "" if state else "在内置浏览器里登录一次；登录态存 runtime/browser_data，重装或清档案会丢")

        try:
            from . import fastmoss_api
            st = fastmoss_api.status() or {}
            has = bool(st.get("configured"))
            self._add("fm_api", "FastMoss API", True if has else None,
                      "已配置 Key，可直接 API 取数" if has
                      else "未配置 Key（不影响网页通道，也不消耗额度）",
                      "" if has else "想用 API 可在设置里填 FastMoss Key")
        except Exception as e:
            self._add("fm_api", "FastMoss API", None, f"状态读取失败：{e}", "")

    # ------------------------------------------------------------------ 总流程
    def check_db(self) -> None:
        """选品库自检：页完整性 + 行数 + 最近采集时间。

        以前库坏了只有到首条查询才暴露，界面上表现为「一片空白像没数据」。
        """
        try:
            from . import selection_store as st
            h = st.health_check()
        except Exception as e:
            self._add("db", "选品库", None, f"自检没跑起来：{e}", "")
            return
        if h.get("error"):
            self._add("db", "选品库", False, f"读取失败：{h['error']}",
                      "把 runtime 下的选品库改名备份后重启，软件会重建空库")
            return
        detail = (f"{h['size_mb']}MB · 商品 {h['products']} · 观测 {h['observations']} 行"
                  f" · 最近采集 {h['last_run'] or '无'}")
        if not h.get("ok"):
            self._add("db", "选品库", False, detail + f" · 完整性 {h.get('quick_check') or '未知'}",
                      "库可能损坏：先备份，再删除该库让软件重建，历史数据不可恢复")
        elif not h["observations"]:
            self._add("db", "选品库", None, detail, "还没有采集记录，跑一轮选品后再看这里")
        else:
            self._add("db", "选品库", True, detail)

    def run(self, log=None) -> Dict[str, Any]:
        if log:
            self.log = log
        self.log("开始一键自检：配置 / 文件 / 硬件 / Ollama / 模型 / 端口 / 运行库 / 磁盘 / 数据落盘 / 浏览器与FastMoss")
        self.check_config()
        self.check_files()
        self.check_hardware()
        self.check_ollama()
        self.check_profile()
        self.check_model()
        self.check_endpoint()
        self.check_runtime()
        self.check_disk()
        self.check_storage()
        self.check_db()
        self.check_browser()
        errors = [i for i in self.items if i["ok"] is False]
        warnings = [i for i in self.items if i["ok"] is None]
        report = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "version": __version__,
            "ok": not errors,
            "errors": len(errors),
            "warnings": len(warnings),
            "items": self.items,
            "fixes": self.fixes,
            "hardware": getattr(self, "_hw", {}),
            "profile": self.cfg.get("active_profile") if self.cfg else "",
            "model": (self.cfg.get("llm") or {}).get("model") if self.cfg else "",
        }
        try:
            REPORT_DIR.mkdir(parents=True, exist_ok=True)
            (REPORT_DIR / "latest.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            lines = [f"小莹自检 {report['time']} · {'通过' if report['ok'] else '发现问题'}",
                     f"档位 {report['profile']} · 模型 {report['model']}"]
            for i in self.items:
                mark = "OK" if i["ok"] else ("提示" if i["ok"] is None else "待修")
                lines.append(f"[{mark}] {i['title']}: {i['detail']}")
                if i.get("fix"):
                    lines.append(f"      建议：{i['fix']}")
            if self.fixes:
                lines.append("已自动修复：")
                lines += [f"- {x}" for x in self.fixes]
            (REPORT_DIR / "latest.txt").write_text("\n".join(lines), encoding="utf-8")
        except Exception:
            pass
        self.log(f"自检完成：{report['errors']} 个待修，{report['warnings']} 个提示，"
                 f"自动修复 {len(self.fixes)} 项；报告 runtime/selfcheck/latest.txt", "ok")
        return report


def run_selfcheck(auto_fix: bool = True, log=None, on_profile_change=None,
                  pull_model: bool = True) -> Dict[str, Any]:
    return SelfCheck(auto_fix=auto_fix, log=log,
                     on_profile_change=on_profile_change,
                     pull_model=pull_model).run(log=log)


# ---------------------------------------------------------------------- 设置页窗口
def open_selfcheck_window(app) -> None:
    """设置里的“一键自检与修复”：先跑检查，再逐项显示，最后给修复按钮。"""
    import tkinter as tk
    from tkinter import messagebox
    from . import theme

    C = theme.C
    win = tk.Toplevel(app)
    win.title("小莹 · 一键自检与修复")
    win.configure(bg=C["bg"])
    win.geometry("720x620")
    win.transient(app)
    tk.Label(win, text="一键自检与修复", bg=C["bg"], fg=C["text"],
             font=(app.th["family"], 16, "bold")).pack(anchor="w", padx=22, pady=(18, 2))
    tk.Label(win, text="缺文件、显卡驱动不对、模型没下载、8081 拒绝连接，都在这里自动处理。",
             bg=C["bg"], fg=C["sub"], font=(app.th["family"], 9)).pack(anchor="w", padx=22)
    body = tk.Frame(win, bg=C["bg"])
    body.pack(fill="both", expand=True, padx=22, pady=10)
    text = tk.Text(body, bg=C["panel"], fg=C["text"], bd=0, relief="flat",
                   font=(app.th["family"], 10), wrap="word", padx=14, pady=12)
    text.pack(fill="both", expand=True)

    def write(s: str):
        text.configure(state="normal")
        text.insert("end", s + "\n")
        text.see("end")
        text.configure(state="disabled")
        win.update_idletasks()

    def worker():
        try:
            rep = run_selfcheck(auto_fix=True, log=lambda m, *a: win.after(0, lambda: write(m)))
            summary = ("\n结果：" + ("全部通过" if rep["ok"] else f"{rep['errors']} 项待修") +
                       f" · 自动修复 {len(rep['fixes'])} 项\n"
                       f"报告：{REPORT_DIR / 'latest.txt'}")
            win.after(0, lambda: write(summary))
        except Exception as e:
            win.after(0, lambda: write(f"自检失败：{e}"))

    import threading
    threading.Thread(target=worker, daemon=True).start()
    bottom = tk.Frame(win, bg=C["bg"])
    bottom.pack(fill="x", padx=22, pady=(0, 16))
    tk.Button(bottom, text="关闭", command=win.destroy, bg=C["panel"], fg=C["text"],
              bd=0, padx=18, pady=7).pack(side="right")
    tk.Button(bottom, text="重新自检", command=lambda: (text.configure(state="normal"),
                                                     text.delete("1.0", "end"),
                                                     text.configure(state="disabled"),
                                                     worker()),
              bg=C["accent"], fg="#fff", bd=0, padx=18, pady=7).pack(side="right", padx=8)
