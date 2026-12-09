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
import math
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

# ---- 并行分片下载参数 ----
# 实测：单连接走代理约 1.2 MB/s，16 连接分片能到 5 MB/s 以上；再往上收益很小。
DEFAULT_WORKERS = 12
SEG_BYTES = 4 << 20          # 每个分片 4 MB：分片越小收尾越平，尾部不会只剩几条连接在爬
try:
    _seg_mb = float(os.environ.get("XYDL_SEG_MB") or 0)
except Exception:
    _seg_mb = 0.0
if 1.0 <= _seg_mb <= 64.0:   # 现场调参用：XYDL_SEG_MB=8 就是 8MB 一片
    SEG_BYTES = int(_seg_mb * (1 << 20))
PROBE_BYTES = 256 << 10     # 测速时只拉 256 KB
MIN_PARALLEL_BYTES = 4 << 20  # 小于这个体积没必要分片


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


class _NotModified(Exception):
    """清单 304：远端没变，直接用本地缓存。"""


def _read_json_urls(urls: List[str], cfg: Dict[str, Any] | None,
                    extra: Dict[str, str] | None = None) -> Dict[str, Any]:
    """并发竞速拉清单：所有候选地址同时请求，第一个成功即用。

    以前是串行一个个试——第一个地址不通要等满 15 秒超时才换下一个，
    断网/镜像挂掉时启动会白等十几秒。现在总耗时≈最快的那个地址。
    """
    c = _cfg(cfg)
    done = threading.Event()
    box: Dict[str, Any] = {}
    errs: List[Exception] = []

    def _one(url: str) -> None:
        if done.is_set():
            return
        try:
            req = urllib.request.Request(url, headers=_headers(cfg, extra))
            with _opener(cfg).open(req, timeout=c["timeout"]) as resp:
                code = getattr(resp, "status", 200)
                if code == 304 and extra and extra.get("If-None-Match"):
                    box.setdefault("nm", True)
                    done.set()
                    return
                raw = resp.read()
                etag = resp.headers.get("ETag") or ""
            data = json.loads(raw.decode("utf-8", "ignore"))
            if isinstance(data, dict) and data.get("packages"):
                if done.is_set():
                    return
                data["_source"] = url
                data["_etag"] = etag
                box["ok"] = data
                done.set()
        except Exception as e:
            errs.append(e)

    ths = [threading.Thread(target=_one, args=(u,), name="remote-asset-one", daemon=True) for u in urls]
    for t in ths:
        t.start()
    deadline = time.time() + min(15.0, float(c["timeout"]) + 3.0)
    while not done.is_set() and time.time() < deadline:
        done.wait(0.05)
    if box.get("ok"):
        return box["ok"]
    if box.get("nm"):
        raise _NotModified()
    raise RuntimeError(f"清单不可用（直连/镜像均失败）：{errs[-1] if errs else '超时'}")


# ---------------------------------------------------------------- 清单

def load_manifest(cfg: Dict[str, Any] | None = None, force: bool = False) -> Dict[str, Any]:
    """读取清单；命中缓存且未过期就直接用，避免每次启动都联网。"""
    c = _cfg(cfg)
    META_DIR.mkdir(parents=True, exist_ok=True)
    cached: Optional[Dict[str, Any]] = None
    if MANIFEST_CACHE.exists():
        try:
            cached = json.loads(MANIFEST_CACHE.read_text(encoding="utf-8"))
        except Exception:
            cached = None
    if cached and not force:
        age = time.time() - float(cached.get("_fetched_at") or 0)
        if age < c["manifest_ttl_hours"] * 3600 and cached.get("packages"):
            return cached
    man = None
    try:
        # 缓存过期不等于清单变了：带上 ETag 做条件请求，远端回 304 就刷新时间继续用，
        # 省一次全量清单下载（无 ETag 时才退回全量）。
        etag = (cached or {}).get("_etag") or ""
        man = _read_json_urls(manifest_sources(cfg), cfg,
                              {"If-None-Match": etag} if etag else None)
    except _NotModified:
        if cached and cached.get("packages"):
            cached["_fetched_at"] = time.time()
            try:
                MANIFEST_CACHE.write_text(json.dumps(cached, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
            except Exception:
                pass
            return cached
    except Exception:
        # 清单拉不下来（断网/仓库挂了）时退回过期缓存：
        # 以前这里直接抛错，导致已经装好的资源被当成"缺失"反复触发下载，
        # 明明本地啥都不缺却一直弹进度窗。
        if MANIFEST_CACHE.exists():
            try:
                stale = json.loads(MANIFEST_CACHE.read_text(encoding="utf-8"))
                if stale.get("packages"):
                    stale["_stale"] = True
                    man = stale
            except Exception:
                man = None
    if not man:
        raise RuntimeError("清单不可用（直连/镜像均失败，且本地无缓存）")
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


def missing_packages(cfg: Dict[str, Any] | None = None,
                     auto: bool = True) -> List[Dict[str, Any]]:
    """返回尚未就绪的资源包。

    ``auto=True`` 用于启动自动体检/后台补齐：此时尊重 ``auto_fetch`` 开关，
    关掉就不自动拉包；``auto=False`` 用于用户手动点「补取运行资源」，
    即便 ``auto_fetch=False`` 也允许按需下载。
    """
    c = _cfg(cfg)
    if not c["enabled"]:
        return []
    if auto and not c["auto_fetch"]:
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


# ---------------------------------------------------------------- 并行分片下载

def _worker_count(cfg: Dict[str, Any] | None) -> int:
    node = (cfg or {}).get("remote_assets") or {}
    try:
        n = int(node.get("workers") or 0)
    except Exception:
        n = 0
    if n <= 0:
        try:
            n = int(os.environ.get("XYDL_WORKERS") or 0)
        except Exception:
            n = 0
    return max(1, min(n or DEFAULT_WORKERS, 32))


def _open_stream(url: str, proxy: str, cfg: Dict[str, Any] | None,
                 start: Optional[int] = None, end: Optional[int] = None,
                 timeout: float = 30.0):
    """带 Range 的请求；proxy 为空串表示直连。"""
    if proxy:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    extra: Dict[str, str] = {}
    if start is not None:
        extra["Range"] = f"bytes={start}-" + ("" if end is None else str(end))
    req = urllib.request.Request(url, headers=_headers(cfg, extra))
    return opener.open(req, timeout=timeout)


def _probe_sources(urls: List[str], cfg: Dict[str, Any] | None = None) -> List[tuple]:
    """并发测速：直连 / 系统代理 × 各个候选地址，返回 [(url, proxy, 支持Range)] 按速率降序。

    测速要点：跳过开头 256KB 的缓冲期再算速率，否则镜像首包快的假象会把直连挤下去；
    直连速率只要达到最快镜像的 75% 就优先用直连（镜像前面套一层代理，长时间跑反而慢）。
    """
    proxy = _cfg(cfg)["proxy"] or system_proxy()
    plans: List[tuple] = []
    for idx, u in enumerate(urls):
        # 直连地址同时试「直连」和「系统代理」；镜像只试直连，免得测速阶段自己抢带宽
        if idx == 0:
            plans.append((idx, u, ""))
            if proxy:
                plans.append((idx, u, proxy))
        elif idx <= 2:
            plans.append((idx, u, ""))
    found: List[tuple] = []
    lock = threading.Lock()

    def _test(idx: int, url: str, px: str) -> None:
        t0 = time.time()
        got = 0
        ranges_ok = False
        warm_t = None
        warm_b = 0
        try:
            with _open_stream(url, px, cfg, 0, (1 << 20) - 1, timeout=6) as resp:
                ranges_ok = getattr(resp, "status", 200) == 206
                deadline = t0 + 4.5
                while time.time() < deadline and got < (1 << 20):
                    buf = resp.read(128 << 10)
                    if not buf:
                        break
                    got += len(buf)
                    if warm_t is None and got >= (256 << 10):
                        warm_t = time.time()
                        warm_b = got
        except Exception:
            return
        if got < (256 << 10):
            return
        if warm_t and got > warm_b:
            rate = (got - warm_b) / max(time.time() - warm_t, 0.15)
        else:
            rate = got / max(time.time() - t0, 0.15)
        with lock:
            found.append((rate, idx, url, px, ranges_ok))

    threads = [threading.Thread(target=_test, args=p, name="remote-probe", daemon=True) for p in plans]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    if not found:
        return []
    found.sort(key=lambda x: x[0], reverse=True)
    best_rate = found[0][0]
    # 直连优先：直连（含走系统代理的直连）够快时就不用镜像
    direct_best = None
    for item in found:
        if item[1] == 0:
            direct_best = item
            break
    if direct_best and found[0][1] != 0 and direct_best[0] >= best_rate * 0.75:
        found = [direct_best] + [x for x in found if x is not direct_best]
    return [(u, p, r) for _rate, _idx, u, p, r in found]


def _fetch_segment(url: str, proxy: str, seg: Path, start: int, end: int,
                   cfg: Dict[str, Any] | None,
                   on_bytes: Callable[[int], None] | None = None,
                   cancel: threading.Event | None = None,
                   attempts: int = 4) -> bool:
    """把一个字节区间下到独立分片文件，中断后按已有长度续传。"""
    seg.parent.mkdir(parents=True, exist_ok=True)
    need = end - start + 1
    for attempt in range(1, attempts + 1):
        try:
            have = seg.stat().st_size if seg.exists() else 0
            if have >= need:
                return True
            cur = start + have
            with _open_stream(url, proxy, cfg, cur, end, timeout=10) as resp:
                status = getattr(resp, "status", 200)
                if status == 200 and have:
                    # 服务端不支持 Range（回了整包）：清掉重来
                    seg.unlink(missing_ok=True)
                    have = 0
                elif status not in (200, 206):
                    raise RuntimeError(f"HTTP {status}")
                with open(seg, "ab") as f:
                    while have < need:
                        if cancel is not None and cancel.is_set():
                            return False
                        buf = resp.read(128 << 10)
                        if not buf:
                            break
                        f.write(buf)
                        have += len(buf)
                        if on_bytes:
                            on_bytes(len(buf))
            if seg.stat().st_size >= need:
                return True
        except RuntimeError:
            raise
        except Exception as e:
            if os.environ.get("XYDL_DEBUG"):
                print(f"[dl] seg {seg.name} attempt {attempt} failed: {type(e).__name__}: {e}")
            time.sleep(min(4.0, 0.6 * attempt))
    return seg.exists() and seg.stat().st_size >= need


_PICK_CACHE: Dict[tuple, tuple] = {}
_PICK_LOCK = threading.Lock()
_PICK_TTL = 1800.0


def _picks_cached(urls: List[str], cfg: Dict[str, Any] | None) -> List[tuple]:
    """一次进程内只测速一次；同一个 release 的不同文件共用结果，省掉重复测速。"""
    key = urls[0].rsplit("/", 1)[0] if urls else ()
    with _PICK_LOCK:
        hit = _PICK_CACHE.get(key)
        if hit and (time.time() - hit[0]) < _PICK_TTL:
            return hit[1]
    picks = _probe_sources(urls, cfg)
    if picks:
        with _PICK_LOCK:
            _PICK_CACHE[key] = (time.time(), picks)
    return picks


def _download_fast(urls: List[str], dest: Path, size: int,
                   cfg: Dict[str, Any] | None = None,
                   on_bytes: Callable[[int], None] | None = None,
                   cancel: threading.Event | None = None,
                   on_msg: Callable[[str], None] | None = None) -> None:
    """先测速挑出可用线路，再按 8MB 分片多线程下载（分片轮流走不同线路），最后按序合并。"""
    if cancel is not None and cancel.is_set():
        raise RuntimeError("已取消")
    if on_msg:
        on_msg("正在测速选最快线路")
    picks = _picks_cached(urls, cfg)
    if not picks:
        raise RuntimeError("所有下载源都连不上（可先开代理再重试）")
    ranges_ok = any(r for _u, _p, r in picks)
    sources = [(u, p) for u, p, r in picks if r] or [(u, p) for u, p, _r in picks]
    # 多路并行：分片轮流分配给不同线路，单条线路封顶也不会拖慢整体
    sources = sources[:4]

    if not ranges_ok or size < MIN_PARALLEL_BYTES:
        _download_urls([u for u, _p in sources], dest, cfg, on_bytes, cancel)
        return

    seg_dir = Path(str(dest) + ".segs")
    seg_dir.mkdir(parents=True, exist_ok=True)
    count = int(math.ceil(size / float(SEG_BYTES)))
    jobs: List[tuple] = []
    for i in range(count):
        s = i * SEG_BYTES
        e = min(size - 1, s + SEG_BYTES - 1)
        jobs.append((i, s, e, seg_dir / f"seg{i:05d}"))

    # 上次跑到一半留下的整块文件（单流时代或上次进程被杀）先按顺序灌进分片，
    # 这样换版后已有的半截数据不用重下。
    if dest.exists():
        have = dest.stat().st_size
        if 0 < have < size:
            try:
                with open(dest, "rb") as src:
                    for _idx, seg_s, seg_e, path in jobs:
                        if seg_s >= have:
                            break
                        take = min(have, seg_e + 1) - seg_s
                        if take <= 0:
                            break
                        keep = path.exists() and path.stat().st_size >= take
                        dst = None if keep else open(path, "wb")
                        left = take
                        try:
                            while left > 0:
                                buf = src.read(min(left, 4 << 20))
                                if not buf:
                                    break
                                if dst is not None:
                                    dst.write(buf)
                                left -= len(buf)
                        finally:
                            if dst is not None:
                                dst.close()
            except Exception:
                pass
        elif have >= size:
            return
        if dest.exists():
            dest.unlink(missing_ok=True)

    cursor = {"i": 0}
    lock = threading.Lock()
    bad: List[str] = []

    def _run() -> None:
        while True:
            if cancel is not None and cancel.is_set():
                return
            with lock:
                if cursor["i"] >= len(jobs):
                    return
                job = jobs[cursor["i"]]
                cursor["i"] += 1
            idx, s, e, path = job
            main_src = sources[idx % len(sources)]
            try:
                ok = _fetch_segment(main_src[0], main_src[1], path, s, e, cfg, on_bytes, cancel)
                if not ok and not (cancel is not None and cancel.is_set()):
                    for b_url, b_proxy in sources:
                        if (b_url, b_proxy) == main_src:
                            continue
                        if _fetch_segment(b_url, b_proxy, path, s, e, cfg, on_bytes, cancel, attempts=2):
                            ok = True
                            break
                if not ok:
                    if cancel is not None and cancel.is_set():
                        return
                    with lock:
                        bad.append(path.name)
            except Exception as ex:   # 单块出错不能把线程带走，否则剩下的块没人下
                if os.environ.get("XYDL_DEBUG"):
                    print(f"[dl] seg {path.name} crashed: {type(ex).__name__}: {ex}")
                with lock:
                    bad.append(path.name)

    workers = min(_worker_count(cfg), len(jobs))
    threads = [threading.Thread(target=_run, name="remote-job", daemon=True) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if cancel is not None and cancel.is_set():
        raise RuntimeError("已取消")

    # 收尾兜底：并发阶段如果有线程异常退出导致漏块，这里逐块补一遍，绝不带着缺口合并
    for _round in range(3):
        short = [j for j in jobs
                 if (not j[3].exists()) or j[3].stat().st_size < (j[2] - j[1] + 1)]
        if not short:
            break
        if os.environ.get("XYDL_DEBUG"):
            print(f"[dl] 补下漏块 {len(short)} 个（第 {_round + 1} 轮）")
        with lock:
            bad.clear()
        for idx, s, e, path in short:
            if cancel is not None and cancel.is_set():
                raise RuntimeError("已取消")
            ok = False
            for u, p in sources:
                try:
                    if _fetch_segment(u, p, path, s, e, cfg, on_bytes, cancel, attempts=2):
                        ok = True
                        break
                except Exception:
                    continue
            if not ok:
                with lock:
                    bad.append(path.name)

    if bad:
        raise RuntimeError(f"下载失败：{len(bad)} 个分片没下完（{bad[0]} 等），重试会续传")
    short = [j for j in jobs if (not j[3].exists()) or j[3].stat().st_size < (j[2] - j[1] + 1)]
    if short:
        raise RuntimeError(f"下载失败：{len(short)} 个分片不完整，重试会续传")

    with open(dest, "wb") as out:
        for _i, _s, _e, path in jobs:
            with open(path, "rb") as f:
                for buf in iter(lambda: f.read(4 << 20), b""):
                    out.write(buf)
    for _i, _s, _e, path in jobs:
        path.unlink(missing_ok=True)
    try:
        seg_dir.rmdir()
    except OSError:
        pass
    if dest.stat().st_size != size:
        dest.unlink(missing_ok=True)
        raise RuntimeError(f"合并后体积不符：{dest.stat().st_size if dest.exists() else 0} != {size}")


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

    _last = {"t": 0.0}

    def emit(phase: str, done: int, total: int, msg: str = "") -> None:
        if not progress:
            return
        now = time.time()
        # 分片是多线程一起涨的，进度事件要限流，别把界面刷爆
        if phase == "download" and now - _last["t"] < 0.25 and done < total:
            return
        _last["t"] = now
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
        # 分片从头下或接着旧的半截文件继续，进度从已有部分算起
        resume_have = 0
        if dest.exists() and want and 0 < dest.stat().st_size < want:
            resume_have = dest.stat().st_size
        base = got + resume_have
        recv = {"n": 0}

        def on_part_bytes(n, _recv=recv, _base=base, _i=i):
            _recv["n"] += n
            emit("download", _base + _recv["n"], total,
                 f"{pid} 第 {_i}/{len(parts)} 块下载中")

        _download_fast(asset_sources(cfg, str(part.get("name")), tag), dest, want, cfg,
                       on_bytes=on_part_bytes,
                       cancel=cancel,
                       on_msg=lambda m, _g=got: emit("download", _g, total, f"{pid} {m}"))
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
           cancel: threading.Event | None = None,
           auto: bool = True) -> Dict[str, Any]:
    """补齐缺的包；only 可限定只装某几个 id。

    ``auto`` 透传给 :func:`missing_packages`：手动补取传 ``auto=False``，
    不受 ``auto_fetch`` 开关限制。
    """
    result: Dict[str, Any] = {"ok": [], "failed": []}
    try:
        todo = missing_packages(cfg, auto=auto)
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
