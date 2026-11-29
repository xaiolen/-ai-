# -*- coding: utf-8 -*-
"""Windows DPAPI 密钥库：config.json 敏感字段落盘加密。

设计：
- 只在 Windows 上使用 DPAPI（当前用户范围），不额外依赖 cryptography；
- 密文格式 ``enc:v1:<base64>``，同机同用户可解；
- 非敏感值（local / 空 / 路径 / 名称）保持明文；
- 首次加载自动迁移，迁移失败不改原文件；
- 提供掩码函数，UI 不直接暴露完整 Key。
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import tempfile
from ctypes import wintypes
from pathlib import Path
from typing import Any, Dict, Tuple

PREFIX = "enc:v1:"
_ENTROPY = b"xiaoying-rpa/config/v1"
_SKIP_VALUES = {"", "local", "auto", "none", "null", "changeme", "your-token"}
_SENSITIVE_EXACT = {
    "api_key", "apikey", "token", "password", "passwd", "secret",
    "access_key", "secret_key", "client_secret", "refresh_token",
    "private_key", "authorization", "cookie", "session_key",
}
_SENSITIVE_SUFFIX = ("_api_key", "_token", "_secret", "_password")
# 路径/文件名/热键不是密钥
_NOT_SECRET = ("token_file", "token_path", "stop_hotkey", "key_file", "secret_file")


# ------------------------------------------------------------------ DPAPI
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> _Blob:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def _dpapi(data: bytes, protect: bool) -> bytes:
    if os.name != "nt":
        raise RuntimeError("DPAPI 仅支持 Windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.argtypes = ([ctypes.POINTER(_Blob), ctypes.c_wchar_p, ctypes.POINTER(_Blob),
                    ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
                   if protect else
                   [ctypes.POINTER(_Blob), ctypes.c_wchar_p, ctypes.POINTER(_Blob),
                    ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)])
    fn.restype = wintypes.BOOL
    blob_in = _blob(data)
    blob_entropy = _blob(_ENTROPY)
    blob_out = _Blob()
    flags = 0x1  # CRYPTPROTECT_UI_FORBIDDEN
    ok = fn(ctypes.byref(blob_in), None, ctypes.byref(blob_entropy), None, None,
            flags, ctypes.byref(blob_out))
    if not ok:
        raise RuntimeError(f"DPAPI 调用失败 (err={ctypes.get_last_error()})")
    try:
        return bytes(blob_out.pbData[:blob_out.cbData])
    finally:
        if blob_out.pbData:
            kernel32.LocalFree(blob_out.pbData)


def is_sealed(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def seal_text(text: str) -> str:
    if not text or is_sealed(text):
        return text
    return PREFIX + base64.b64encode(_dpapi(str(text).encode("utf-8"), True)).decode("ascii")


def unseal_text(text: str) -> str:
    if not is_sealed(text):
        return text
    raw = base64.b64decode(text[len(PREFIX):].encode("ascii"))
    return _dpapi(raw, False).decode("utf-8")


# ------------------------------------------------------------------ 配置遍历
def _is_secret_key(key: str) -> bool:
    k = str(key).lower()
    if k in _NOT_SECRET:
        return False
    if any(x in k for x in ("file", "path", "url", "hotkey", "name")):
        return False
    return k in _SENSITIVE_EXACT or k.endswith(_SENSITIVE_SUFFIX)


def _should_seal(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() not in _SKIP_VALUES and len(value) >= 5


def transform(obj: Any, action) -> Any:
    if isinstance(obj, dict):
        return {k: (action(v) if _is_secret_key(k) and _should_seal(v) else transform(v, action))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [transform(v, action) for v in obj]
    return obj


def seal_config(cfg: Dict[str, Any], portable: bool = False) -> Dict[str, Any]:
    """密封敏感字段；portable=True 时保持明文，便于 config.json 换机直接携带连接。"""
    if portable:
        return transform(cfg, lambda v: v)
    return transform(cfg, seal_text)


def unseal_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    def _open(v):
        try:
            return unseal_text(v)
        except Exception:
            return v
    return transform(cfg, _open)


def count_plaintext(cfg: Dict[str, Any]) -> int:
    n = 0
    def walk(x):
        nonlocal n
        if isinstance(x, dict):
            for k, v in x.items():
                if _is_secret_key(k) and _should_seal(v) and not is_sealed(v):
                    n += 1
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(cfg)
    return n


def count_sealed(cfg: Dict[str, Any]) -> int:
    n = 0
    def walk(x):
        nonlocal n
        if isinstance(x, dict):
            for k, v in x.items():
                if _is_secret_key(k) and is_sealed(v):
                    n += 1
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(cfg)
    return n


def _atomic_write(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:
            pass


def migrate_file(path: str | os.PathLike) -> Tuple[int, str]:
    """把明文敏感字段加密后写回；返回 (迁移条数, 状态)。

    加密失败时保持原文件不动，避免把配置写坏。
    """
    p = Path(path)
    if not p.exists():
        return 0, "missing"
    try:
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as e:
        return 0, f"parse error: {e}"
    n = count_plaintext(raw)
    if not n:
        return 0, "already sealed" if count_sealed(raw) else "no secrets"
    try:
        sealed = seal_config(raw)
    except Exception as e:
        return 0, f"dpapi error: {e}"
    try:
        _atomic_write(p, sealed)
    except Exception as e:
        return 0, f"write error: {e}"
    return n, "sealed"


def migrate_backups(folder: str | os.PathLike, pattern: str = "config.json.bak*") -> Dict[str, str]:
    out = {}
    for p in Path(folder).glob(pattern):
        n, state = migrate_file(p)
        if n:
            out[p.name] = f"{state} ({n})"
    return out


def status(path: str | os.PathLike) -> Dict[str, Any]:
    p = Path(path)
    out: Dict[str, Any] = {"path": str(p), "exists": p.exists(), "plain": 0, "sealed": 0,
                           "state": "missing", "error": ""}
    if not p.exists():
        return out
    try:
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
        out["plain"] = count_plaintext(raw)
        out["sealed"] = count_sealed(raw)
        out["state"] = "sealed" if out["sealed"] and not out["plain"] else (
            "mixed" if out["sealed"] and out["plain"] else ("plain" if out["plain"] else "no-secrets"))
    except Exception as e:
        out["state"] = "error"
        out["error"] = str(e)
    return out


def mask(value: str, keep: int = 4) -> str:
    s = str(value or "")
    if not s:
        return ""
    if len(s) <= keep * 2:
        return "•" * len(s)
    return s[:keep] + "•" * max(4, len(s) - keep * 2) + s[-keep:]


if __name__ == "__main__":
    import sys
    print(status(sys.argv[1] if len(sys.argv) > 1 else "config.json"))
