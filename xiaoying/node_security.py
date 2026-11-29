# -*- coding: utf-8 -*-
"""执行节点安全：HMAC 请求签名、防重放、IP 白名单、TLS 上下文。"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import ssl
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

SIG_HEADER = "X-Xiaoying-Signature"
TS_HEADER = "X-Xiaoying-Timestamp"
NONCE_HEADER = "X-Xiaoying-Nonce"
MAX_SKEW = 300


def _canonical(method: str, path: str, body: bytes, ts: str, nonce: str) -> bytes:
    body_hash = hashlib.sha256(body or b"").hexdigest()
    return f"{method.upper()}\n{path}\n{ts}\n{nonce}\n{body_hash}".encode("utf-8")


def sign_headers(token: str, method: str, path: str, body: bytes = b"",
                 ts: Optional[int] = None, nonce: Optional[str] = None) -> Dict[str, str]:
    if not token:
        return {}
    ts_s = str(int(ts or time.time()))
    n = nonce or secrets.token_hex(16)
    digest = hmac.new(str(token).encode("utf-8"),
                      _canonical(method, path, body, ts_s, n),
                      hashlib.sha256).hexdigest()
    return {SIG_HEADER: digest, TS_HEADER: ts_s, NONCE_HEADER: n}


class NonceCache:
    """进程内防重放缓存。nonce 只在时间窗内需要记住。"""

    def __init__(self, ttl: int = MAX_SKEW * 2, max_items: int = 20000):
        self.ttl = int(ttl)
        self.max_items = int(max_items)
        self._d: Dict[str, float] = {}
        self._lock = threading.Lock()

    def check_and_add(self, nonce: str, now: Optional[float] = None) -> bool:
        now = float(now or time.time())
        with self._lock:
            self._gc(now)
            if nonce in self._d:
                return False
            if len(self._d) >= self.max_items:
                self._gc(now, force=True)
            self._d[nonce] = now
            return True

    def _gc(self, now: float, force: bool = False) -> None:
        if not force and len(self._d) < 500:
            return
        old = now - self.ttl
        for k, t in list(self._d.items()):
            if t < old:
                self._d.pop(k, None)


class IPAllowList:
    def __init__(self, entries: Optional[Iterable[str]] = None, allow_local: bool = True):
        self.allow_local = bool(allow_local)
        self.networks: List[Any] = []
        for e in entries or []:
            e = str(e).strip()
            if not e:
                continue
            try:
                self.networks.append(ipaddress.ip_network(e, strict=False))
            except Exception:
                continue

    def allowed(self, ip: str) -> bool:
        try:
            addr = ipaddress.ip_address(str(ip).split("%")[0])
        except Exception:
            return False
        if self.allow_local and (addr.is_loopback or addr.is_unspecified):
            return True
        return any(addr in n for n in self.networks)

    def describe(self) -> str:
        parts = [str(n) for n in self.networks]
        if self.allow_local:
            parts.append("127.0.0.1/::1")
        return ", ".join(parts) or "仅本机"


def verify_request(headers: Any, method: str, path: str, body: bytes, token: str,
                   nonce_cache: NonceCache, require_signature: bool = True,
                   max_skew: int = MAX_SKEW) -> Tuple[bool, str]:
    """校验 Bearer + HMAC + 时间戳 + nonce。"""
    if not token:
        return (not require_signature, "未配置 token" if require_signature else "ok")
    auth = str(headers.get("Authorization") or "")
    if not hmac.compare_digest(auth, "Bearer " + str(token)):
        return False, "unauthorized"
    if not require_signature:
        return True, "ok"
    sig = str(headers.get(SIG_HEADER) or "")
    ts_s = str(headers.get(TS_HEADER) or "")
    nonce = str(headers.get(NONCE_HEADER) or "")
    if not sig or not ts_s or not nonce:
        return False, "missing signature headers"
    try:
        ts = int(ts_s)
    except Exception:
        return False, "bad timestamp"
    if abs(time.time() - ts) > int(max_skew):
        return False, "timestamp expired"
    expect = hmac.new(str(token).encode("utf-8"),
                      _canonical(method, path, body, ts_s, nonce),
                      hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expect):
        return False, "bad signature"
    if not nonce_cache.check_and_add(nonce):
        return False, "replay detected"
    return True, "ok"


def make_server_ssl(cert_file: str, key_file: str) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)
    return ctx


def make_client_ssl(verify: bool = True, ca_file: str = ""):
    if not verify:
        return False
    if ca_file:
        return ca_file
    return True


def apply_ssl(sock, ctx: ssl.SSLContext):
    return ctx.wrap_socket(sock, server_side=True)


def health_info() -> Dict[str, Any]:
    return {"signature": "required", "tls": "optional", "max_skew": MAX_SKEW}
