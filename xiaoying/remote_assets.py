# -*- coding: utf-8 -*-
"""远端运行资源（安装包瘦身后的按需下载）。

背景
----
安装包不再内置数 GB 的运行资源（Ollama 本体、模型库、WebView2、Playwright、便携 Python、
MiniMind 权重），改为安装后按清单从公开资源仓库拉取。

设计
----
- 清单 `manifest.json` 放在公开仓库（默认 xaiolen/xiaoying-assets），记录每个包的
  目标目录、zip 体积、zip 的 sha256、以及按 1.9GB 切好的分块列表；
- 客户端逐包检查本地是否已具备：先看状态文件记录的 sha256，再按目录体积兜底估算，
  老用户已装好的目录不会被重复下载；
- 下载支持 Range 断点续传；直连不通时自动走系统代理与公共镜像（ghproxy / jsdelivr），
  换到任何一台电脑都不必手工配置；
- 全程只用标准库；清单拿不到、网络全不通时静默降级，不阻塞主流程。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .config import ROOT

DEFAULT_REPO = "xaiolen/xiaoying-assets"
DEFAULT_BRANCH = "main"
META_DIR = ROOT / "runtime" / "_meta"
STATE_FILE = META_DIR / "assets_state.json"
MANIFEST_CACHE = META_DIR / "manifest_cache.json"
DL_DIR = ROOT / "runtime" / "_dl"

_LOCK = threading.RLock()
_UA = "Mozilla/5.0 (Xiaoying-AI Assets)"
# 镜像前缀按顺序尝试；空串表示 GitHub 直连（放最后：国内直连 releases 常挂住不回数据）
_MIRROR_PREFIXES = [
    "https://ghproxy.net/",
    "https://gh-proxy.com/",
    "https://ghfast.top/",
    "",
]


# ---------------------------------------------------------------- 配置与网络

def _cfg(cfg: Dict[str, Any] | None) -> Dict[str, Any]:
    node = (cfg or {}).get("remote_assets") or {}
    return {
        "enabled": node.get("enabled", True),
        "repo": node.get("repo") or DEFAULT_REPO,
        "branch": node.get("branch") or DEFAULT_BRANCH,
        "token": node.get("token") or "",
        "timeout": float(node.get("timeout") or 25),
        "manifest_ttl_hours": float(node.get("manifest_ttl_hours") or 12),
        "auto_fetch": node.get("auto_fetch", True),
        "proxy": node.get("proxy") or "",
    }


def system_proxy() -> str:
    """读环境变量或 Windows 系统代理；没有就返回空串（走直连）。"""
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        val = os.environ.get(key)
        if val:
            return val.strip()
    try:
        import winreg  # 仅 Windows
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
        server, _ = winreg.QueryValueEx(key, "ProxyServer")
        if enabled and server:
            if "=" in str(server):
                parts = dict(p.split("=", 1) for p in str(server).split(";") if "=" in p)
                server = parts.get("https") or parts.get("http") or ""
            server = str(server or "").strip()
            if server and not server.lower().startswith("http"):
                server = "http://" + server
            return server
    except Exception:
        pass
    return ""


def _opener(cfg: Dict[str, Any] | None) -> urllib.request.OpenerDirector:
    proxy = _cfg(cfg)["proxy"] or system_proxy()
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


def _headers(cfg: Dict[str, Any] | None, extra: Dict[str, str] | None = None) -> Dict[str, str]:
    h = {"User-Agent": _UA}
    tok = _cfg(cfg).get("token")
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    if extra:
        h.update(extra)
    return h


def manifest_url(cfg: Dict[str, Any] | None = None) -> str:
    """清单直链（直连 GitHub）。"""
    c = _cfg(cfg)
    return f"https://raw.githubusercontent.com/{c['repo']}/{c['branch']}/manifest.json"


def _has_proxy(cfg: Dict[str, Any] | None) -> bool:
    return bool(_cfg(cfg)["proxy"] or system_proxy())


def manifest_sources(cfg: Dict[str, Any] | None = None) -> List[str]:
    """清单候选地址。

    有代理时直连最优（代理+镜像双重绕路更慢）；无代理时镜像优先，
    因为国内直连 raw.githubusercontent 常被重置。
    """
    c = _cfg(cfg)
    direct = manifest_url(cfg)
    mirrors = [p + direct for p in _MIRROR_PREFIXES if p]
    jsdelivr = f"https://cdn.jsdelivr.net/gh/{c['repo']}@{c['branch']}/manifest.json"
    return [direct, *mirrors, jsdelivr] if _has_proxy(cfg) else [*mirrors, direct, jsdelivr]


def asset_sources(cfg: Dict[str, Any] | None, name: str, tag: str) -> List[str]:
    """分块下载候选地址，顺序同上。"""
    c = _cfg(cfg)
    direct = f"https://github.com/{c['repo']}/releases/download/{tag}/{name}"
    mirrors = [p + direct for p in _MIRROR_PREFIXES if p]
    return [direct, *mirrors] if _has_proxy(cfg) else [*mirrors, direct]


def _read_json_urls(urls: List[str], cfg: Dict[str, Any] | None) -> Dict[str, Any]:
    last: Optional[Exception] = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers=_headers(cfg))
            with _opener(cfg).open(req, timeout=_cfg(cfg)["timeout"]) as resp:
                data = json.loads(resp.read().decode("utf-8", "ignore"))
            if isinstance(data, dict) and data.get("packages"):
                data["_source"] = url
                return data
        except Exception as e:
            last = e
    raise RuntimeError(f"清单不可用（直连/镜像均失败）：{last}")


# ---------------------------------------------------------------- 清单

def load_manifest(cfg: Dict[str, Any] | None = None, force: bool = False) -> Dict[str, Any]:
    """读取清单；命中缓存且未过期就直接用，避免每次启动都联网。"""
    c = _cfg(cfg)
    META_DIR.mkdir(parents=True, exist_ok=True)
    if not force and MANIFEST_CACHE.exists():
        try:
            cached = json.loads(MANIFEST_CACHE.read_text(encoding="utf-8"))
            age = time.time() - float(cached.get("_fetched_at") or 0)
            if age < c["manifest_ttl_hours"] * 3600 and cached.get("packages"):
                return cached
        except Exception:
            pass
    man = _read_json_urls(manifest_sources(cfg), cfg)
    man["_fetched_at"] = time.time()
    try:
        MANIFEST_CACHE.write_text(json.dumps(man, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return man


# ---------------------------------------------------------------- 本地状态

def load_state() -> Dict[str, Any]:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state: Dict[str, Any]) -> None:
    META_DIR.mkdir(parents=True, exist_ok=True)
    try:
        STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def dir_bytes(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def is_installed(pkg: Dict[str, Any], state: Dict[str, Any]) -> bool:
    """已装判定：状态里 sha 一致 → 已装；否则按目标目录体积兜底（老用户不重下）。"""
    pid = pkg.get("id")
    rec = (state.get("packages") or {}).get(pid) or {}
    if rec.get("zip_sha256") and rec.get("zip_sha256") == pkg.get("zip_sha256"):
        return True
    target = ROOT / str(pkg.get("target") or "")
    need = int(pkg.get("zip_bytes") or 0)
    if target.exists() and need > 0 and dir_bytes(target) >= need:
        state.setdefault("packages", {})[pid] = {
            "zip_sha256": pkg.get("zip_sha256"),
            "adopted": True,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        save_state(state)
        return True
    return False


def missing_packages(cfg: Dict[str, Any] | None = None) -> List[Dict[str, Any]]:
    if not _cfg(cfg)["enabled"]:
        return []
    man = load_manifest(cfg)
    state = load_state()
    return [p for p in man.get("packages", []) if not is_installed(p, state)]


def total_bytes(packages: List[Dict[str, Any]]) -> int:
    return sum(int(p.get("zip_bytes") or 0) for p in packages)


# ---------------------------------------------------------------- 下载

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download_urls(urls: List[str], dest: Path, cfg: Dict[str, Any] | None,
                   on_bytes: Callable[[int], None] | None = None,
                   cancel: threading.Event | None = None) -> None:
    """按候选地址依次尝试下载单个分块，支持 Range 续传。"""
    last: Optional[Exception] = None
    for url in urls:
        for attempt in (1, 2):
            try:
                have = dest.stat().st_size if dest.exists() else 0
                extra = {"Range": f"bytes={have}-"} if have else {}
                req = urllib.request.Request(url, headers=_headers(cfg, extra))
                with _opener(cfg).open(req, timeout=_cfg(cfg)["timeout"]) as resp:
                    mode = "ab" if have and getattr(resp, "status", 200) == 206 else "wb"
                    with open(dest, mode) as f:
                        while True:
                            if cancel is not None and cancel.is_set():
                                raise RuntimeError("已取消")
                            buf = resp.read(1 << 20)
                            if not buf:
                                break
                            f.write(buf)
                            if on_bytes:
                                on_bytes(len(buf))
                return
            except RuntimeError:
                raise
            except Exception as e:
                last = e
                time.sleep(1.5 * attempt)
    raise RuntimeError(f"下载失败 {dest.name}：{last}")


def fetch_package(pkg: Dict[str, Any], cfg: Dict[str, Any] | None = None,
                  progress: Callable[[Dict[str, Any]], None] | None = None,
                  cancel: threading.Event | None = None,
                  tag: str = "") -> bool:
    """下载 + 校验 + 解包一个资源包。返回是否成功。"""
    pid = str(pkg.get("id"))
    parts = pkg.get("parts") or []
    if not parts:
        raise RuntimeError(f"{pid} 分块清单为空")
    if not tag:
        try:
            tag = str(load_manifest(cfg).get("release_tag") or "")
        except Exception:
            tag = ""
    if not tag:
        raise RuntimeError("清单缺少 release_tag，无法定位下载地址")

    DL_DIR.mkdir(parents=True, exist_ok=True)
    whole = DL_DIR / f"{pid}.zip"
    if whole.exists():
        whole.unlink()

    def emit(phase: str, done: int, total: int, msg: str = "") -> None:
        if progress:
            progress({"phase": phase, "pkg": pid, "done": done, "total": total, "msg": msg})

    total = int(pkg.get("zip_bytes") or sum(int(p.get("size") or 0) for p in parts))
    got = 0
    tmp_parts: List[Path] = []

    for i, part in enumerate(parts, 1):
        dest = DL_DIR / f"{pid}.part{i:03d}"
        tmp_parts.append(dest)
        want = int(part.get("size") or 0)
        if dest.exists() and want and dest.stat().st_size == want:
            got += want
            emit("download", got, total, f"{pid} 第 {i}/{len(parts)} 块已存在")
            continue
        emit("download", got, total, f"{pid} 第 {i}/{len(parts)} 块下载中")
        _download_urls(asset_sources(cfg, str(part.get("name")), tag), dest, cfg,
                       on_bytes=lambda n, _g=got: emit("download", _g + n, total), cancel=cancel)
        size = dest.stat().st_size
        if want and size != want:
            dest.unlink(missing_ok=True)
            raise RuntimeError(f"{pid} 分块 {i} 体积不符：{size} != {want}")
        sha = str(part.get("sha256") or "")
        if sha and _sha256(dest) != sha:
            dest.unlink(missing_ok=True)
            raise RuntimeError(f"{pid} 分块 {i} 校验失败，已删除")
        got += size

    emit("merge", got, total, f"{pid} 合并分块")
    with open(whole, "wb") as out:
        for p in tmp_parts:
            with open(p, "rb") as f:
                for chunk in iter(lambda: f.read(8 << 20), b""):
                    out.write(chunk)
    for p in tmp_parts:
        p.unlink(missing_ok=True)

    emit("verify", got, total, f"{pid} 校验中")
    want_sha = str(pkg.get("zip_sha256") or "")
    if want_sha:
        actual = _sha256(whole)
        if actual != want_sha:
            whole.unlink(missing_ok=True)
            raise RuntimeError(f"{pid} 整体校验失败：{actual[:12]} != {want_sha[:12]}")

    emit("extract", got, total, f"{pid} 解压到 {pkg.get('target')}")
    root_resolved = str(ROOT.resolve())
    with zipfile.ZipFile(whole) as zf:
        for member in zf.namelist():
            dest_path = str((ROOT / member).resolve())
            if not dest_path.startswith(root_resolved):
                raise RuntimeError(f"{pid} 压缩包含越界路径: {member}")
        zf.extractall(ROOT)
    whole.unlink(missing_ok=True)

    state = load_state()
    state.setdefault("packages", {})[pid] = {
        "zip_sha256": want_sha,
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    save_state(state)
    emit("done", total, total, f"{pid} 完成")
    return True


def ensure(cfg: Dict[str, Any] | None = None,
           only: List[str] | None = None,
           progress: Callable[[Dict[str, Any]], None] | None = None,
           cancel: threading.Event | None = None) -> Dict[str, Any]:
    """补齐缺的包；only 可限定只装某几个 id。"""
    result: Dict[str, Any] = {"ok": [], "failed": []}
    try:
        todo = missing_packages(cfg)
    except Exception as e:
        result["error"] = f"清单不可用：{e}"
        return result
    if only:
        todo = [p for p in todo if p.get("id") in only]
    if not todo:
        return result
    try:
        tag = str(load_manifest(cfg).get("release_tag") or "")
    except Exception:
        tag = ""
    for pkg in todo:
        try:
            fetch_package(pkg, cfg, progress=progress, cancel=cancel, tag=tag)
            result["ok"].append(pkg.get("id"))
        except Exception as e:
            result["failed"].append(f"{pkg.get('id')}: {e}")
    return result


def status(cfg: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """给界面用：每个包是否已装、缺多少体积。"""
    out: Dict[str, Any] = {"repo": _cfg(cfg)["repo"], "packages": [], "missing_bytes": 0}
    try:
        man = load_manifest(cfg)
    except Exception as e:
        out["error"] = str(e)
        return out
    state = load_state()
    for p in man.get("packages", []):
        ok = is_installed(p, state)
        out["packages"].append({
            "id": p.get("id"),
            "desc": p.get("desc"),
            "target": p.get("target"),
            "bytes": int(p.get("zip_bytes") or 0),
            "installed": ok,
        })
        if not ok:
            out["missing_bytes"] += int(p.get("zip_bytes") or 0)
    return out


def human_size(n: int) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"
