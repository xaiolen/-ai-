# -*- coding: utf-8 -*-
"""图片下载：优先走系统 curl，失败再退回 urllib。

为什么要绕这一道
----------------
FastMoss 图床（s.500fd.com）对 Python 的 TLS 指纹会直接返回
`HTTP 567 Unknown Status`（字节跳动 CDN 的拦截码），同一张图用 curl
却能 200 拿到。所以主图、贴图一律先调 curl，拿不到字节再退回 urllib，
并且按 magic bytes 判断是不是真图片，不把 HTML 错误页当图片存。

对外接口
--------
    from . import imagefetch
    data = imagefetch.fetch_bytes(url)
    ok = imagefetch.save(url, path)          # 成功返回 True
"""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Optional

from . import swallow

try:
    from .config import ROOT
except Exception:  # 独立脚本运行时兜底
    ROOT = Path.cwd()

from . import net

# UA 只有一份：改浏览器指纹改 net.BROWSER_UA，别再各写各的
BROWSER_UA = net.BROWSER_UA
_MAGIC = (b"\xff\xd8\xff", b"\x89PNG", b"RIFF", b"GIF8", b"BM")
# ISO-BMFF（avif/heic 等）：第 5..8 字节为 "ftyp"，紧随四字符品牌标识。
_BMFF_BRANDS = (b"avif", b"avis", b"heic", b"heis", b"mif1", b"msf1")


def _is_bmff(data: bytes) -> bool:
    return len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in _BMFF_BRANDS


def _curl_bin() -> Optional[str]:
    exe = shutil.which("curl") or shutil.which("curl.exe")
    if exe:
        return exe
    for p in (r"C:\Windows\System32\curl.exe", r"C:\Windows\SysWOW64\curl.exe"):
        if os.path.exists(p):
            return p
    return None


def looks_like_image(data: bytes) -> bool:
    if not data or len(data) < 512:
        return False
    return data.startswith(_MAGIC) or _is_bmff(data)


def _via_curl(url: str, timeout: int, referer: str, max_bytes: int) -> Optional[bytes]:
    exe = _curl_bin()
    if not exe:
        return None
    fd, tmp = tempfile.mkstemp(suffix=".img")
    os.close(fd)
    try:
        cmd = [exe, "-sS", "--noproxy", "*", "-L", "--max-time", str(int(timeout)),
               "-A", BROWSER_UA, "-e", referer, "-o", tmp, "-w", "%{http_code}", url]
        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        out = subprocess.run(cmd, capture_output=True, timeout=timeout + 6,
                             creationflags=flags)
        code = (out.stdout or b"").decode("utf-8", "ignore").strip()
        if not code.isdigit() or int(code) >= 400:
            return None
        size = os.path.getsize(tmp)
        if size <= 0 or size > max_bytes:
            return None
        with open(tmp, "rb") as fh:
            data = fh.read(max_bytes)
        return data if looks_like_image(data) else None
    except Exception:
        return None
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass


def _via_urllib(url: str, timeout: int, referer: str, max_bytes: int) -> Optional[bytes]:
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": BROWSER_UA,
            "Referer": referer,
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
        if len(data) > max_bytes:
            return None
        return data if looks_like_image(data) else None
    except Exception:
        return None


def fetch_bytes(url: str, timeout: int = 10,
                referer: str = "https://www.fastmoss.com/",
                max_bytes: int = 8 * 1024 * 1024) -> Optional[bytes]:
    """下载图片字节；curl 拿不到再退回 urllib，都失败返回 None。"""
    url = str(url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return None
    data = _via_curl(url, timeout, referer, max_bytes)
    if data:
        return data
    return _via_urllib(url, timeout, referer, max_bytes)


def save(url: str, path, timeout: int = 10,
         referer: str = "https://www.fastmoss.com/",
         max_bytes: int = 8 * 1024 * 1024) -> bool:
    """把图片存到 path；成功返回 True，失败不留半截图。"""
    data = fetch_bytes(url, timeout=timeout, referer=referer, max_bytes=max_bytes)
    if not data:
        return False
    target = Path(path)
    tmp = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # 先写临时文件再改名：并发预取或进程中途被杀时，不会留下半张图被当成完整图读。
        import os
        import tempfile
        fd, tmp = tempfile.mkstemp(prefix=target.name + ".", suffix=".part",
                                   dir=str(target.parent))
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
        tmp = None
        return True
    except Exception:
        return False
    finally:
        if tmp:
            try:
                import os
                os.unlink(tmp)
            except Exception:
                pass


def open_image(url: str, timeout: int = 10,
               referer: str = "https://www.fastmoss.com/"):
    """下载并解码成 PIL.Image；失败返回 None。"""
    try:
        from PIL import Image
    except Exception:
        return None
    data = fetch_bytes(url, timeout=timeout, referer=referer)
    if not data:
        return None
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
        return im.convert("RGB")
    except Exception:
        return None


# ---- 缩略图缓存：同一 URL/文件只下载解码一次，磁盘落小图 + 内存 LRU ----
_THUMB_DIR = ROOT / "runtime" / "selection" / "images" / "thumbs"
_THUMB_LOCK = threading.Lock()
_THUMB_MEM: dict = {}
_THUMB_MEM_MAX = 300
_THUMB_MEM_MAX_LOW = 120
_LIMIT_INIT = False


def _ensure_limit() -> None:
    """首次调用时按低配档位设定默认缩略图上限；之后可被外部（测试等）覆写常量。"""
    global _THUMB_MEM_MAX, _LIMIT_INIT
    if _LIMIT_INIT:
        return
    _LIMIT_INIT = True
    try:
        from . import perf
        if perf.detect().get("low_spec"):
            _THUMB_MEM_MAX = _THUMB_MEM_MAX_LOW
    except Exception:
        pass


def _thumb_key(url: str) -> str:
    return hashlib.md5(url.strip().encode("utf-8", "ignore")).hexdigest()[:16]


def get_thumb(url: str, size: int = 44):
    """返回缩好尺寸的 PIL.Image(RGB)；命中内存/磁盘缓存不再重新下载解码。

    失败返回 None。线程安全：工作线程可调用，返回的是独立 PIL 图像，
    PhotoImage 仍需在主线程再建（Tk 非线程安全）。
    """
    url = str(url or "").strip()
    if not url:
        return None
    _ensure_limit()
    try:
        from PIL import Image
    except Exception:
        return None
    with _THUMB_LOCK:
        cached = _THUMB_MEM.get(url)
        if cached is not None:
            # 命中即移到字典末尾（最近使用），淘汰时从头删最久未用，形成真 LRU。
            _THUMB_MEM.pop(url, None)
            _THUMB_MEM[url] = cached
            return cached
    im = None
    if os.path.isfile(url):
        try:
            im = Image.open(url).convert("RGB")
            im.thumbnail((size, size))
        except Exception:
            im = None
    else:
        tp = _THUMB_DIR / f"{_thumb_key(url)}.png"
        if tp.exists():
            try:
                im = Image.open(tp)
                im.load()
                im = im.convert("RGB")
            except Exception:
                im = None
        if im is None:
            im = open_image(url)
            if im is not None:
                im.thumbnail((size, size))
                try:
                    tp.parent.mkdir(parents=True, exist_ok=True)
                    # 原子写：先存临时文件再替换，避免崩溃留下半截 PNG 被下次当缓存
                    fd, tmp = tempfile.mkstemp(prefix=tp.name + ".", suffix=".tmp",
                                               dir=str(tp.parent))
                    try:
                        with os.fdopen(fd, "wb") as f:
                            im.save(f, "PNG")
                        os.replace(tmp, tp)
                    finally:
                        if os.path.exists(tmp):
                            try:
                                os.unlink(tmp)
                            except Exception as e:
                                swallow.note("imagefetch.thumb_save", e)
                except Exception:
                    pass
    if im is None:
        return None
    with _THUMB_LOCK:
        _THUMB_MEM[url] = im
        while len(_THUMB_MEM) > _THUMB_MEM_MAX:
            try:
                _THUMB_MEM.pop(next(iter(_THUMB_MEM)), None)
            except Exception:
                break
    return im
