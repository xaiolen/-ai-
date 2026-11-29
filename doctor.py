# -*- coding: utf-8 -*-
"""小莹 · 独立体检医生 / 崩溃兜底。

这个文件的定位和 selfcheck.py 不同：
- selfcheck.py 是“安装后 / 设置页”的逐项自检，运行在主程序进程里；
- doctor.py 是“主程序起不来、Tk 回调崩了、模型调用失败”时也能独立运行的急救工具。
它只依赖 Python 标准库 + Tk，不 import xiaoying，所以源码坏一半也能打开。

用法：
  py\\python.exe doctor.py --check      只检查，打印结果
  py\\python.exe doctor.py --fix        检查并自动修复
  py\\python.exe doctor.py --silent     后台修复，永远返回 0（给安装器/启动器用）
  py\\pythonw.exe doctor.py            打开图形界面（默认）
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

APP_NAME = "小莹AI"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{C4E7B2A1-9D35-4A8C-B6F1-7E2A5C9D3B08}_is1"
CORE_FILES = [
    "run.py",
    "doctor.py",
    "selfcheck_run.py",
    "xiaoying/app.py",
    "xiaoying/vision.py",
    "xiaoying/assistant.py",
    "xiaoying/config.py",
    "xiaoying/selection_ui.py",
    "xiaoying/chat_float.py",
    "xiaoying/playwright_fetch.py",
    "xiaoying/selfcheck.py",
]
PATCH_NAMES = [
    "repair/小莹AI-修复补丁.exe",
    "repair/patch.exe",
    "小莹AI-修复补丁.exe",
]
_DIALOG_OPEN = False
_LAST_REPAIR = 0.0
_REPAIR_LOCK = threading.Lock()


# --------------------------------------------------------------------- 路径
def _registry_root() -> Optional[Path]:
    if os.name != "nt":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
            loc, _ = winreg.QueryValueEx(k, "InstallLocation")
            p = Path(str(loc))
            if p.exists():
                return p
    except Exception:
        pass
    return None


def find_root() -> Path:
    here = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) \
        else Path(__file__).resolve().parent
    for p in (here, Path.cwd()):
        try:
            if (p / "run.py").exists() and (p / "xiaoying").is_dir():
                return p
        except Exception:
            pass
    reg = _registry_root()
    if reg and (reg / "run.py").exists():
        return reg
    for p in (Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "XiaoyingAI",
              Path(r"D:\XiaoyingAI")):
        try:
            if (p / "run.py").exists():
                return p
        except Exception:
            pass
    return here


ROOT = find_root()
REPORT_DIR = ROOT / "runtime" / "selfcheck"
CRASH_DIR = ROOT / "runtime" / "crash"
LOG_DIR = ROOT / "runtime" / "logs"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _write(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except Exception:
        pass


def _run(cmd: List[str], timeout: int = 30, cwd: Optional[Path] = None,
         env: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True,
                          text=True, encoding="utf-8", errors="ignore",
                          timeout=timeout, creationflags=flags, env=env)


def _http_json(url: str, timeout: float = 3.0) -> Dict[str, Any]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "ignore"))
            return data if isinstance(data, dict) else {}
    except Exception as e:
        return {"_error": str(e)[:200]}


def _http_post(url: str, payload: Dict[str, Any], timeout: float = 8.0) -> Dict[str, Any]:
    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore") or "{}")
    except Exception as e:
        return {"_error": str(e)[:200]}


def app_version() -> str:
    try:
        text = (ROOT / "xiaoying" / "__init__.py").read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)", text)
        if m:
            return m.group(1)
    except Exception:
        pass
    return "未知"


def load_cfg() -> Dict[str, Any]:
    try:
        raw = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _cfg_model(cfg: Dict[str, Any]) -> str:
    return str((cfg.get("llm") or {}).get("model") or "qwen2.5vl:3b")


def _cfg_base(cfg: Dict[str, Any]) -> str:
    return str((cfg.get("llm") or {}).get("base_url") or "http://127.0.0.1:11434/v1")


def _patch_exe() -> Optional[Path]:
    for name in PATCH_NAMES:
        p = ROOT / name
        if p.exists():
            return p
    return None


def _python_exe() -> Optional[Path]:
    for name in ("python.exe", "pythonw.exe"):
        p = ROOT / "py" / name
        if p.exists():
            return p
    if sys.executable and Path(sys.executable).exists():
        return Path(sys.executable)
    return None


# --------------------------------------------------------------------- 检查
def _item(key: str, title: str, ok: Optional[bool], detail: str, fix: str = "") -> Dict[str, Any]:
    return {"key": key, "title": title, "ok": ok,
            "detail": detail, "fix": fix}


def _gpu_probe() -> Dict[str, Any]:
    info: Dict[str, Any] = {"name": "", "vram_gb": 0.0, "driver": "", "error": ""}
    try:
        r = _run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version",
                  "--format=csv,noheader,nounits"], timeout=10)
        out = (r.stdout or "").strip()
        line = out.splitlines()[0] if (r.returncode == 0 and out) else ""
        if line:
            parts = [x.strip() for x in line.split(",")]
            info["name"] = parts[0] if parts else "NVIDIA"
            try:
                info["vram_gb"] = round(float(parts[1]) / 1024, 1) if len(parts) > 1 else 0.0
            except Exception:
                info["vram_gb"] = 0.0
            info["driver"] = parts[2] if len(parts) > 2 else ""
        elif r.returncode != 0:
            info["error"] = ((r.stderr or r.stdout or "").strip())[-500:]
    except Exception as e:
        info["error"] = str(e)[:300]

    if not info["name"] and os.name == "nt":
        # nvidia-smi 不在 PATH 或驱动服务异常时，用系统设备信息确认“有没有 N 卡”
        try:
            r = _run(["powershell", "-NoProfile", "-Command",
                      "Get-CimInstance Win32_VideoController | "
                      "Select-Object -ExpandProperty Name"], timeout=12)
            names = [x.strip() for x in (r.stdout or "").splitlines() if x.strip()]
            nv = next((x for x in names if "nvidia" in x.lower()), "")
            if nv:
                info["name"] = nv
                if not info["error"]:
                    info["error"] = "系统能看到 N 卡，但 nvidia-smi 读不到驱动；多为驱动未装/驱动服务异常"
        except Exception:
            pass
    return info


def check_all() -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    cfg = load_cfg()

    # 核心文件 / Python
    missing = [f for f in CORE_FILES if not (ROOT / f).exists()]
    py = _python_exe()
    if missing:
        items.append(_item("files", "核心文件", False, "缺少：" + "、".join(missing[:5]) +
                           ("…" if len(missing) > 5 else ""),
                           "点“一键自动修复”会调用随包修复补丁补齐"))
    else:
        items.append(_item("files", "核心文件", True, f"{len(CORE_FILES)} 个文件齐全"))
    if py:
        items.append(_item("python", "内置 Python", True, str(py)))
    else:
        items.append(_item("python", "内置 Python", False, "找不到 py\\python.exe",
                           "修复补丁会恢复内置 Python；修不了就重装安装包"))

    # 配置
    if not (ROOT / "config.json").exists():
        items.append(_item("config", "配置文件", False, "缺少 config.json",
                           "自动修复会按默认配置重建"))
    else:
        try:
            raw = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
            if not isinstance(raw, dict):
                raise ValueError("根节点不是对象")
            items.append(_item("config", "配置文件", True,
                               f"档位 {raw.get('active_profile') or '未设置'} · "
                               f"模型 {_cfg_model(raw)}"))
        except Exception as e:
            items.append(_item("config", "配置文件", False, f"解析失败：{e}",
                               "自动修复会备份坏文件并重建"))

    # 显卡 / 驱动
    gpu = _gpu_probe()
    if gpu["name"] and gpu["driver"]:
        try:
            major = int(str(gpu["driver"]).split(".")[0])
        except Exception:
            major = 0
        detail = f"{gpu['name']} · {gpu['vram_gb']}GB · 驱动 {gpu['driver']}"
        if major and major < 535:
            items.append(_item("gpu", "显卡与驱动", None,
                               detail + "（驱动偏旧，建议 550 以上）",
                               "打开 NVIDIA 官网更新驱动；不自动装驱动，避免蓝屏/黑屏"))
        elif gpu["vram_gb"] and gpu["vram_gb"] < 7:
            items.append(_item("gpu", "显卡与驱动", None, detail,
                               "显存不足 7GB，自动使用 CPU/3B 轻量档"))
        else:
            items.append(_item("gpu", "显卡与驱动", True, detail))
    elif gpu["name"]:
        items.append(_item("gpu", "显卡与驱动", False,
                           gpu["name"] + "；" + (gpu["error"] or "驱动信息读取失败"),
                           "更新 NVIDIA 驱动，或让程序走 CPU 模式；不会自动装驱动"))
    else:
        items.append(_item("gpu", "显卡与驱动", None, "未检测到 NVIDIA 显卡",
                           "自动使用 CPU/3B 轻量档，不影响启动"))

    # Ollama / 模型 / 端点
    tags = _http_json("http://127.0.0.1:11434/api/tags", 2.5)
    names = [str(m.get("name") or "") for m in (tags.get("models") or []) if isinstance(m, dict)]
    if tags.get("models") is not None:
        items.append(_item("ollama", "Ollama 服务", True, f"11434 已就绪 · {len(names)} 个模型"))
    else:
        items.append(_item("ollama", "Ollama 服务", False,
                           "11434 连不上（模型调用会失败）",
                           "自动修复会启动 runtime\\ollama\\ollama.exe serve"))
    model = _cfg_model(cfg)
    if names:
        if any(n == model or n.split(":")[0] == model.split(":")[0] for n in names):
            items.append(_item("model", "AI 模型", True, f"{model} 已就绪"))
        else:
            items.append(_item("model", "AI 模型", False, f"缺少 {model}",
                               "自动修复会尝试拉取；拉不动就补模型分卷"))
    elif tags.get("models") is not None:
        items.append(_item("model", "AI 模型", False, "本地模型库为空",
                           "自动修复会拉取 qwen2.5vl:3b（约 3GB）"))

    base = _cfg_base(cfg)
    if base.startswith(("http://127.0.0.1", "http://localhost")):
        ok = _http_json(base.rstrip("/") + "/models", 2.5).get("data") is not None
        if ok:
            items.append(_item("endpoint", "模型端点", True, base))
        else:
            items.append(_item("endpoint", "模型端点", False, f"{base} 不可达",
                               "自动修复会切回 Ollama 11434 或重启服务"))
    else:
        items.append(_item("endpoint", "模型端点", None, f"外部端点 {base}，需要联网/Key"))

    # 运行库
    edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    if not edge.exists():
        edge = Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")
    pw = False
    try:
        # 独立体检器是 PyInstaller 打包的，它自己的 sys.path 里没有主程序依赖；
        # 必须用安装目录自带的 py\python.exe 去判断，否则会误报 Playwright 缺失。
        pyexe = ROOT / "py" / "python.exe"
        if pyexe.exists():
            r = _run([str(pyexe), "-c", "import playwright; print('ok')"], timeout=15, cwd=ROOT)
            pw = r.returncode == 0 and "ok" in (r.stdout or "")
        else:
            import importlib.util
            pw = importlib.util.find_spec("playwright") is not None
    except Exception:
        try:
            import importlib.util
            pw = importlib.util.find_spec("playwright") is not None
        except Exception:
            pw = False
    if (ROOT / "runtime" / "ms-playwright").exists() or edge.exists():
        items.append(_item("playwright", "无头抓取", True if pw else None,
                           ("Playwright + 浏览器可用" if pw else "浏览器在，Playwright 包缺失，会回退静态抓取"),
                           "" if pw else "重装本版本或执行 pip install playwright"))
    else:
        items.append(_item("playwright", "无头抓取", None, "未找到包内浏览器/Edge，会回退静态抓取",
                           "不影响聊天和启动"))
    wv = False
    try:
        import glob
        for b in (os.environ.get("LOCALAPPDATA", ""),
                  r"C:\Program Files (x86)\Microsoft\EdgeWebView",
                  r"C:\Program Files\Microsoft\EdgeWebView"):
            if b and (glob.glob(os.path.join(b, "Application", "*", "msedgewebview2.exe")) or
                      glob.glob(os.path.join(b, "EdgeWebView", "Application", "*", "msedgewebview2.exe"))):
                wv = True
                break
        if (ROOT / "runtime" / "webview2").exists():
            wv = wv or bool(list((ROOT / "runtime" / "webview2").rglob("msedgewebview2.exe")))
    except Exception:
        pass
    items.append(_item("webview2", "WebView2", True if wv else False,
                       "已安装" if wv else "缺少 WebView2（内置浏览器/启动动画会打不开）",
                       "" if wv else "自动修复会尝试静默安装"))

    # 磁盘 / 修复补丁 / 最近崩溃
    try:
        free = shutil.disk_usage(str(ROOT)).free / (1024 ** 3)
        items.append(_item("disk", "磁盘空间", free >= 2.0, f"剩余 {free:.1f}GB",
                           "" if free >= 2.0 else "至少留 2GB 给模型缓存和日志"))
    except Exception as e:
        items.append(_item("disk", "磁盘空间", False, str(e)))

    patch = _patch_exe()
    items.append(_item("patch", "修复补丁", True if patch else False,
                       str(patch) if patch else "找不到 repair\\小莹AI-修复补丁.exe",
                       "" if patch else "重新解压完整安装包，或联系发包人"))

    crashes = _recent_crashes(3)
    if crashes:
        last = crashes[-1]
        items.append(_item("crash", "最近错误", None,
                           f"{last.get('time', '')} · {last.get('kind', '')} · "
                           f"{str(last.get('summary') or '')[:120]}",
                           "详情见 runtime\\crash；点自动修复会按错误类型处理"))
    return items


def _recent_crashes(limit: int = 5) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    try:
        files = sorted(CRASH_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime)
    except Exception:
        files = []
    for p in files[-limit:]:
        try:
            data = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, dict):
                data["_path"] = str(p)
                out.append(data)
        except Exception:
            out.append({"time": "", "kind": "崩溃", "summary": p.name, "_path": str(p)})
    return out


# --------------------------------------------------------------------- 修复
def _log(msg: str, sink=None) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_DIR / "doctor.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    if sink:
        try:
            sink(line)
        except Exception:
            pass
    else:
        print(line)


def _start_ollama(sink=None) -> bool:
    """启动自带的 Ollama；已在跑就直接返回。"""
    if _http_json("http://127.0.0.1:11434/api/tags", 2).get("models") is not None:
        _log("Ollama 已在运行", sink)
        return True
    exe = ROOT / "runtime" / "ollama" / "ollama.exe"
    if not exe.exists():
        _log("缺少 runtime/ollama/ollama.exe，无法自动启动", sink)
        return False
    env = dict(os.environ)
    env["OLLAMA_HOST"] = "127.0.0.1:11434"
    env["OLLAMA_MODELS"] = str(ROOT / "runtime" / "ollama_models")
    env["OLLAMA_KEEP_ALIVE"] = "30m"
    env.setdefault("OLLAMA_ORIGINS", "http://127.0.0.1,http://localhost")
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        out = open(LOG_DIR / "ollama.log", "a", encoding="utf-8", errors="ignore")
        err = open(LOG_DIR / "ollama.err.log", "a", encoding="utf-8", errors="ignore")
        subprocess.Popen([str(exe), "serve"], cwd=str(exe.parent), env=env,
                         stdout=out, stderr=err,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:
        _log(f"Ollama 启动失败：{e}", sink)
        return False
    for _ in range(60):
        if _http_json("http://127.0.0.1:11434/api/tags", 1.5).get("models") is not None:
            _log("Ollama 已自动拉起", sink)
            return True
        time.sleep(0.5)
    _log("Ollama 启动超时，查看 runtime/logs/ollama.err.log", sink)
    return False


def _pull_model(model: str, sink=None, timeout: int = 1800) -> bool:
    exe = ROOT / "runtime" / "ollama" / "ollama.exe"
    if not exe.exists():
        return False
    env = dict(os.environ)
    env["OLLAMA_HOST"] = "127.0.0.1:11434"
    env["OLLAMA_MODELS"] = str(ROOT / "runtime" / "ollama_models")
    _log(f"尝试补齐模型 {model}（首次约 3GB，可能需要几分钟）", sink)
    try:
        r = _run([str(exe), "pull", model], timeout=timeout, cwd=exe.parent, env=env)
        if r.returncode == 0:
            _log(f"模型 {model} 已补齐", sink)
            return True
        _log(f"模型拉取失败：{((r.stderr or r.stdout or '')[-300:])}", sink)
    except Exception as e:
        _log(f"模型拉取异常：{e}", sink)
    return False


def _call_patch(sink=None) -> bool:
    p = _patch_exe()
    if not p:
        _log("找不到修复补丁", sink)
        return False
    _log(f"调用随包修复补丁：{p.name}", sink)
    try:
        r = _run([str(p), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=300)
        ok = r.returncode in (0, 3010)
        _log("修复补丁执行完成" if ok else f"修复补丁退出码 {r.returncode}", sink)
        return ok
    except Exception as e:
        _log(f"修复补丁执行失败：{e}", sink)
        return False


def _run_selfcheck(fix: bool, sink=None, timeout: int = 900) -> bool:
    py = ROOT / "py" / "python.exe"
    script = ROOT / "selfcheck_run.py"
    if not py.exists() or not script.exists():
        _log("内置 Python 或 selfcheck_run.py 缺失，跳过完整自检", sink)
        return False
    cmd = [str(py), str(script)]
    if fix:
        cmd += ["--fix", "--silent"]
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    _log("运行完整自检" + ("并自动修复" if fix else ""), sink)
    try:
        r = _run(cmd, timeout=timeout, cwd=ROOT, env=env)
        tail = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
        if tail:
            for line in tail.splitlines()[-8:]:
                _log("  " + line[:180], sink)
        return r.returncode == 0
    except Exception as e:
        _log(f"完整自检执行失败：{e}", sink)
        return False


def _reset_ollama_model(model: str, sink=None) -> None:
    """让 Ollama 卸载卡住的模型；下一次调用会重新加载。"""
    try:
        _http_post("http://127.0.0.1:11434/api/generate",
                   {"model": model, "prompt": "", "keep_alive": 0}, timeout=8)
        _log(f"已请求卸载模型 {model}，下次会自动重载", sink)
    except Exception:
        pass


def quick_repair_model(root: Optional[Path] = None, reset: bool = False,
                       sink=None) -> Dict[str, Any]:
    """运行中模型调用失败时的轻量急救，不跑完整自检、不下载大模型。

    返回 {"ok": bool, "message": str, "changed": bool}
    """
    global _LAST_REPAIR
    with _REPAIR_LOCK:
        if time.time() - _LAST_REPAIR < 45 and not reset:
            return {"ok": False, "message": "刚刚已经自动修复过，稍等几秒再试", "changed": False}
        _LAST_REPAIR = time.time()
        rr = Path(root) if root else ROOT
        cfg_path = rr / "config.json"
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig")) if cfg_path.exists() else {}
        except Exception:
            cfg = {}
        base = str((cfg.get("llm") or {}).get("base_url") or "")
        model = str((cfg.get("llm") or {}).get("model") or "qwen2.5vl:3b")
        changed = False

        if reset:
            _reset_ollama_model(model, sink)

        if not _start_ollama(sink):
            return {"ok": False, "message": "本地模型服务启动失败，请运行「一键自检修复」",
                    "changed": changed}

        names = [str(m.get("name") or "") for m in
                 (_http_json("http://127.0.0.1:11434/api/tags", 2).get("models") or [])
                 if isinstance(m, dict)]
        if not any(n == model or n.split(":")[0] == model.split(":")[0] for n in names):
            return {"ok": False, "message": f"模型 {model} 缺失，请运行「一键自检修复」补齐",
                    "changed": changed}

        # 端点不是 11434、或 A 档 8081 不通：直接拉回本机 Ollama
        if base.startswith(("http://127.0.0.1", "http://localhost")) and "11434" not in base:
            try:
                llm = cfg.setdefault("llm", {})
                llm["base_url"] = "http://127.0.0.1:11434/v1"
                llm["api_key"] = "local"
                llm["model"] = model
                eps = llm.setdefault("endpoints", {})
                for k in ("ground", "vision", "chat"):
                    eps.setdefault(k, {})["base_url"] = "http://127.0.0.1:11434/v1"
                    eps[k]["api_key"] = "local"
                    eps[k]["model"] = model
                cfg["active_profile"] = "B8"
                tmp = cfg_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, cfg_path)
                changed = True
                _log("端点不通，已自动切回 Ollama 11434", sink)
            except Exception as e:
                _log(f"切回 Ollama 失败：{e}", sink)

        if not _http_json("http://127.0.0.1:11434/v1/models", 2.5).get("data"):
            return {"ok": False, "message": "Ollama 已在跑，但 /v1 接口还没就绪，请再试一次",
                    "changed": changed}
        return {"ok": True, "message": "模型服务已恢复", "changed": changed}


def repair_all(sink=None, allow_patch: bool = True, pull_model: bool = True) -> Dict[str, Any]:
    """完整急救：缺文件→补丁；服务没起→拉起；模型缺失→拉取；配置坏→重建。"""
    global _LAST_REPAIR
    _LAST_REPAIR = time.time()
    _log("=" * 46, sink)
    _log(f"小莹体检医生 v{app_version()} · 安装目录 {ROOT}", sink)
    before = check_all()
    errors = [i for i in before if i["ok"] is False]
    _log(f"检查完成：{len(errors)} 项待修 / {len(before)} 项", sink)
    for i in errors:
        _log(f"  待修 · {i['title']}：{i['detail']}", sink)

    if not errors:
        _log("没有发现必须修复的问题", sink)
    fixed_steps: List[str] = []

    # 1) 核心文件 / Python 缺失：先补丁，补丁后重新检查
    core_bad = any(i["key"] in ("files", "python") and i["ok"] is False for i in errors)
    if core_bad and allow_patch:
        if _call_patch(sink):
            fixed_steps.append("调用修复补丁补齐核心文件")
            time.sleep(2)

    # 2) Ollama 没起：拉起
    if any(i["key"] == "ollama" and i["ok"] is False for i in errors):
        if _start_ollama(sink):
            fixed_steps.append("启动 Ollama 服务")

    # 3) 模型缺失：拉取（只有磁盘够、网络通才做）
    cfg = load_cfg()
    model = _cfg_model(cfg)
    tags = _http_json("http://127.0.0.1:11434/api/tags", 2.5)
    names = [str(m.get("name") or "") for m in (tags.get("models") or []) if isinstance(m, dict)]
    if pull_model and tags.get("models") is not None and \
            not any(n == model or n.split(":")[0] == model.split(":")[0] for n in names):
        if shutil.disk_usage(str(ROOT)).free / (1024 ** 3) >= 4.0:
            if _pull_model(model, sink):
                fixed_steps.append(f"补齐模型 {model}")
        else:
            _log("磁盘不足 4GB，跳过模型下载", sink)

    # 4) 配置 / 端点 / 运行库交给完整自检；它还会自动切 B8、装 WebView2
    if _run_selfcheck(True, sink):
        fixed_steps.append("完整自检与自动修复")

    # 5) 自检后仍缺核心文件：再补一次补丁
    after = check_all()
    core_bad2 = any(i["key"] in ("files", "python") and i["ok"] is False for i in after)
    if core_bad2 and allow_patch:
        if _call_patch(sink):
            fixed_steps.append("二次调用修复补丁")
            time.sleep(1)
        after = check_all()

    errors2 = [i for i in after if i["ok"] is False]
    warnings2 = [i for i in after if i["ok"] is None]
    report = {
        "time": _now(), "version": app_version(), "root": str(ROOT),
        "ok": not errors2, "errors": errors2, "warnings": warnings2,
        "fixed": fixed_steps, "items": after,
    }
    _write(REPORT_DIR / "doctor.json", json.dumps(report, ensure_ascii=False, indent=2))
    lines = [f"小莹体检医生 {report['time']} · {'已恢复' if report['ok'] else '仍有问题'}",
             f"版本 {report['version']} · 目录 {ROOT}"]
    for i in after:
        mark = "OK" if i["ok"] else ("提示" if i["ok"] is None else "待修")
        lines.append(f"[{mark}] {i['title']}: {i['detail']}")
        if i.get("fix"):
            lines.append(f"      建议：{i['fix']}")
    if fixed_steps:
        lines.append("本次自动修复：")
        lines += [f"- {x}" for x in fixed_steps]
    _write(REPORT_DIR / "doctor.txt", "\n".join(lines))
    _log(f"修复结束：{'已恢复' if report['ok'] else f'仍有 {len(errors2)} 项待修'}"
         f"，自动处理 {len(fixed_steps)} 项", sink)
    return report


# --------------------------------------------------------------------- 错误翻译
def friendly_error(value: Any) -> str:
    s = str(value or "")
    # 已经是软件产出的能力边界人话，不再二次翻译覆盖。
    if "长代码生成能力" in s or "写不出完整可用的长代码" in s:
        return s
    low = s.lower()
    if any(x in low for x in ("modulenotfounderror", "importerror", "no module named",
                              "dll load failed", "缺少运行库")):
        return "缺少运行库或核心文件不完整。点「一键自动修复」会调用随包补丁补齐；补不齐就重装安装包。"
    if any(x in low for x in ("permissionerror", "access is denied", "拒绝访问",
                              "being used by another process", "另一个程序正在使用")):
        return "文件被占用或权限不足。请先关闭所有小莹窗口，再点「一键自动修复」。"
    if any(x in low for x in ("tclerror", "tkinter", "cannot connect to display")):
        return "界面运行库异常。点「一键自动修复」会检查 WebView2/运行库；仍不行就重装。"
    if any(x in low for x in ("filenotfounderror", "no such file or directory", "找不到文件")):
        return "缺少文件。点「一键自动修复」会检查核心文件并调用修复补丁。"
    if any(x in s for x in ("没有返回可用内容", "换 CPU", "重试仍失败", "空返回",
                            "坏输出", "返回结构异常", "模型返回为空")):
        return ("本地模型这次没写出有效内容（可能中途截断或重复）。如果是在写整段代码、"
                "HTML/SVG、长文档这类长内容，本机 3B 小模型能力有限；可以换个更短的问题，"
                "或在设置页切换到云端强模型档位、填好 API Key 后再试。")
    if any(x in low for x in ("10061", "refused", "connection refused", "actively refused",
                              "未能连接到", "拒绝连接")):
        return "本地模型服务没启动。我已经尝试自动拉起，请再发一次；如果还不行，点「一键自检修复」。"
    if any(x in low for x in ("500", "internal server error", "token repeat", "repeat limit")):
        return "本地模型刚才卡住了（复读保护）。我已尝试重置模型，请再发一次。"
    if any(x in low for x in ("404", "not found", "model not found", "no such model")):
        return "本地模型文件没找到。请运行「一键自检修复」，它会补齐模型或调用修复补丁。"
    if any(x in low for x in ("timeout", "timed out", "超时")):
        return "模型响应超时。请再发一次；连续超时会自动切到更轻的 3B 档。"
    if any(x in low for x in ("no_model", "模型不可用", "model_unavailable")):
        return "模型没有加载。请稍等几秒再发，或点「一键自检修复」。"
    if any(x in low for x in ("显卡", "nvidia", "cuda", "driver")):
        return "显卡驱动或显存异常。已在「一键自检修复」里做了检测；驱动需要你手动更新，程序会自动走 CPU 兜底。"
    return "小莹刚才遇到一个没预料到的错误，程序已经记录。点「一键自检修复」会检查缺文件、显卡驱动和模型服务；修不好可以把详情发给发包人。"


def is_model_failure(value: Any) -> bool:
    s = str(value or "")
    # 空返回 / 坏输出属于模型能力或输出质量问题，不是服务断连，不触发重启急救。
    if any(x in s for x in ("没有返回可用内容", "换 CPU", "重试仍失败", "坏输出",
                            "返回结构异常", "模型返回为空")):
        return False
    low = s.lower()
    keys = ("10061", "refused", "connection", "500", "internal server error",
            "token repeat", "repeat limit", "timeout", "timed out", "no_model",
            "model_unavailable", "模型调用", "模型不可用", "模型服务", "拒绝连接")
    return any(k in s for k in keys)


# --------------------------------------------------------------------- 崩溃报告
def report_crash(kind: str, detail: str, extra: Optional[Dict[str, Any]] = None) -> str:
    try:
        CRASH_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        data = {"time": _now(), "kind": kind, "version": app_version(),
                "root": str(ROOT), "python": sys.version,
                "summary": (detail or "").strip().splitlines()[-1][:500] if detail else "",
                "detail": (detail or "")[-12000:]}
        if extra:
            data.update(extra)
        p = CRASH_DIR / f"crash_{ts}.json"
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        (CRASH_DIR / f"crash_{ts}.log").write_text(detail or "", encoding="utf-8")
        # 只保留最近 30 份，避免日志撑爆磁盘
        try:
            for old in sorted(CRASH_DIR.glob("crash_*.json"), key=lambda x: x.stat().st_mtime)[:-30]:
                old.unlink(missing_ok=True)
                old.with_suffix(".log").unlink(missing_ok=True)
        except Exception:
            pass
        return str(p)
    except Exception:
        return ""


# --------------------------------------------------------------------- GUI
def _ui_colors() -> Dict[str, str]:
    return {"bg": "#F5F7FB", "card": "#FFFFFF", "text": "#18202F", "sub": "#667085",
            "ok": "#12805C", "bad": "#C4321B", "warn": "#9A6700", "accent": "#2F6BFF",
            "line": "#E4E9F2"}


def _open_path(path: Path) -> None:
    try:
        if path.exists():
            os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception:
        try:
            webbrowser.open(path.as_uri())
        except Exception:
            pass


def show_gui(auto_fix_on_error: bool = True, crash_detail: str = "",
             crash_summary: str = "") -> int:
    """独立窗口。auto_fix_on_error=True 用于启动崩溃时自动修复。"""
    global _DIALOG_OPEN
    if _DIALOG_OPEN:
        return 0

    import tkinter as tk
    from tkinter import font as tkfont

    C = _ui_colors()
    _DIALOG_OPEN = True
    win = tk.Tk()
    win.title("小莹 · 体检医生")
    win.geometry("820x640" if crash_detail else "820x620")
    win.minsize(720, 520)
    win.configure(bg=C["bg"])
    try:
        icon = ROOT / "assets" / "icon.ico"
        if icon.exists():
            win.iconbitmap(str(icon))
    except Exception:
        pass
    family = "Microsoft YaHei UI"
    try:
        if family not in tkfont.families():
            family = "Microsoft YaHei"
    except Exception:
        family = "Segoe UI"

    head = tk.Frame(win, bg=C["bg"])
    head.pack(fill="x", padx=26, pady=(18, 8))
    tk.Label(head, text=("小莹遇到问题，但没有直接闪退" if crash_detail else "小莹 · 一键体检修复"),
             bg=C["bg"], fg=C["text"], font=(family, 17, "bold")).pack(anchor="w")
    tk.Label(head, text=crash_summary or "检查缺文件、显卡驱动、模型服务、端点、运行库；能修的直接修，修不了的把原因说清楚。",
             bg=C["bg"], fg=C["sub"], font=(family, 10), wraplength=760, justify="left").pack(anchor="w", pady=(4, 0))

    body = tk.Frame(win, bg=C["card"], highlightbackground=C["line"], highlightthickness=1)
    body.pack(fill="both", expand=True, padx=26, pady=8)
    txt = tk.Text(body, bg=C["card"], fg=C["text"], bd=0, relief="flat",
                  font=(family, 10), wrap="word", padx=16, pady=14, height=17)
    scroll = tk.Scrollbar(body, command=txt.yview)
    txt.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    txt.pack(side="left", fill="both", expand=True)
    txt.tag_configure("ok", foreground=C["ok"])
    txt.tag_configure("bad", foreground=C["bad"])
    txt.tag_configure("warn", foreground=C["warn"])
    txt.tag_configure("sub", foreground=C["sub"])
    txt.tag_configure("title", font=(family, 11, "bold"))
    txt.configure(state="disabled")

    status = tk.Label(win, text="准备检查…", bg=C["bg"], fg=C["sub"], font=(family, 9))
    status.pack(anchor="w", padx=28)

    def post(fn):
        try:
            win.after(0, fn)
        except Exception:
            pass

    def clear():
        txt.configure(state="normal")
        txt.delete("1.0", "end")
        txt.configure(state="disabled")

    def line(s: str, tag: str = ""):
        txt.configure(state="normal")
        txt.insert("end", s + "\n", tag)
        txt.see("end")
        txt.configure(state="disabled")

    def render(items: List[Dict[str, Any]]):
        clear()
        for i in items:
            if i["ok"] is True:
                mark, tag = "✓", "ok"
            elif i["ok"] is None:
                mark, tag = "!", "warn"
            else:
                mark, tag = "✗", "bad"
            txt.configure(state="normal")
            txt.insert("end", f"{mark}  {i['title']}\n", (tag, "title"))
            txt.insert("end", f"    {i['detail']}\n", "sub")
            if i.get("fix"):
                txt.insert("end", f"    → {i['fix']}\n", tag)
            txt.configure(state="disabled")
        txt.see("end")

    if crash_detail:
        clear()
        line("启动/运行错误摘要：", "title")
        line(crash_detail[-1600:] if crash_detail else "（没有更多细节）", "sub")
        line("")
        line("程序会先尝试自动修复；修复完成后可以点“重新启动小莹”。", "warn")

    def worker_check():
        post(lambda: status.configure(text="正在检查…"))
        items = check_all()
        post(lambda: render(items))
        bad = [i for i in items if i["ok"] is False]
        post(lambda: status.configure(
            text=f"检查完成：{len(bad)} 项待修 / {len(items)} 项" if bad else "检查完成：没有发现必须修复的问题",
            fg=C["bad"] if bad else C["ok"]))
        if bad and auto_fix_on_error:
            post(lambda: win.after(600, worker_repair))

    def worker_repair():
        post(lambda: status.configure(text="正在自动修复，请不要关闭窗口…", fg=C["accent"]))
        post(lambda: clear())
        post(lambda: line("自动修复开始：缺文件会调用补丁，服务没起会拉起，模型缺失会尝试补齐。\n", "title"))

        def sink(msg: str):
            post(lambda: line(msg, ""))
            post(lambda: status.configure(text=msg[:90]))

        def run():
            try:
                rep = repair_all(sink=sink)
                post(lambda: render(rep["items"]))
                if rep["ok"]:
                    post(lambda: status.configure(text="已恢复。请点“重新启动小莹”。", fg=C["ok"]))
                    post(lambda: line("\n修复完成：现在可以重新启动。", "ok"))
                else:
                    post(lambda: status.configure(
                        text=f"仍有 {len(rep['errors'])} 项修不了，按上面的建议处理。", fg=C["bad"]))
                    post(lambda: line("\n仍有问题，已把真实原因写在上面；可点“打开报告”发给发包人。", "bad"))
            except Exception as e:
                post(lambda: status.configure(text="自动修复失败：" + friendly_error(e), fg=C["bad"]))
                post(lambda: line("\n自动修复失败：" + friendly_error(e), "bad"))
                report_crash("doctor_repair", traceback.format_exc())

        threading.Thread(target=run, daemon=True).start()

    def restart():
        py = ROOT / "py" / "pythonw.exe"
        if not py.exists():
            py = ROOT / "py" / "python.exe"
        if not py.exists():
            status.configure(text="找不到内置 Python，请从桌面快捷方式启动。", fg=C["bad"])
            return
        try:
            subprocess.Popen([str(py), str(ROOT / "run.py")], cwd=str(ROOT),
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            win.after(800, win.destroy)
        except Exception as e:
            status.configure(text=f"启动失败：{friendly_error(e)}", fg=C["bad"])

    def copy_all():
        try:
            win.clipboard_clear()
            win.clipboard_append(txt.get("1.0", "end"))
            status.configure(text="已复制，可直接发给发包人。", fg=C["ok"])
        except Exception:
            pass

    bottom = tk.Frame(win, bg=C["bg"])
    bottom.pack(fill="x", padx=26, pady=(4, 18))
    tk.Button(bottom, text="关闭", command=win.destroy, bg=C["card"], fg=C["text"],
              activebackground=C["line"], bd=0, padx=18, pady=9,
              font=(family, 10)).pack(side="right")
    tk.Button(bottom, text="重新启动小莹", command=restart, bg=C["card"], fg=C["text"],
              activebackground=C["line"], bd=0, padx=18, pady=9,
              font=(family, 10)).pack(side="right", padx=8)
    tk.Button(bottom, text="一键自动修复", command=worker_repair, bg=C["accent"], fg="#FFFFFF",
              activebackground="#1F56D6", activeforeground="#FFFFFF", bd=0, padx=22, pady=9,
              font=(family, 10, "bold")).pack(side="left")
    tk.Button(bottom, text="打开报告", command=lambda: _open_path(REPORT_DIR / "doctor.txt"),
              bg=C["card"], fg=C["text"], bd=0, padx=14, pady=9,
              font=(family, 10)).pack(side="left", padx=8)
    tk.Button(bottom, text="复制详情", command=copy_all, bg=C["card"], fg=C["text"],
              bd=0, padx=14, pady=9, font=(family, 10)).pack(side="left")

    if crash_detail:
        win.after(900, worker_repair)
    else:
        threading.Thread(target=worker_check, daemon=True).start()

    win.protocol("WM_DELETE_WINDOW", win.destroy)
    win.mainloop()
    _DIALOG_OPEN = False
    return 0


def show_crash_dialog(kind: str, detail: str, auto_fix: bool = True) -> int:
    """启动崩溃兜底：写崩溃包，再用独立窗口自动修复。"""
    path = report_crash(kind, detail)
    summary = friendly_error(detail)
    if path:
        summary += f"\n错误包：{path}"
    try:
        return show_gui(auto_fix_on_error=auto_fix, crash_detail=detail, crash_summary=summary)
    except Exception:
        print(detail)
        return 1


# --------------------------------------------------------------------- CLI
def _print_report(items: List[Dict[str, Any]]) -> None:
    print(f"小莹体检医生 v{app_version()} · {ROOT}")
    for i in items:
        mark = "OK" if i["ok"] else ("提示" if i["ok"] is None else "待修")
        print(f"[{mark}] {i['title']}: {i['detail']}")
        if i.get("fix"):
            print(f"      建议：{i['fix']}")


def main(argv: Optional[List[str]] = None) -> int:
    args = list(argv or sys.argv[1:])
    if "--silent" in args:
        try:
            repair_all(sink=lambda m: None)
        except Exception:
            report_crash("doctor_silent", traceback.format_exc())
        return 0
    if "--check" in args:
        items = check_all()
        _print_report(items)
        return 0 if not [i for i in items if i["ok"] is False] else 1
    if "--fix" in args:
        rep = repair_all()
        _print_report(rep["items"])
        print("\n自动修复：" + ("、".join(rep["fixed"]) if rep["fixed"] else "无"))
        return 0 if rep["ok"] else 1
    if "--crash" in args:
        detail = ""
        try:
            detail = Path(args[args.index("--crash") + 1]).read_text(encoding="utf-8", errors="ignore")
        except Exception:
            pass
        return show_crash_dialog("启动失败", detail, auto_fix=True)
    return show_gui(auto_fix_on_error=True)


if __name__ == "__main__":
    raise SystemExit(main())
