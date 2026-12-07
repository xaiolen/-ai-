# -*- coding: utf-8 -*-
"""统一出网：一份 UA、一张超时表、一个带字节上限的取数函数。

为什么要有这个模块：出网的代码散在十几个文件里，UA 各写一份（Chrome/128、Chrome/131
都有），超时各拍一个（2 秒到 20 秒不等）。同一台机器访问同一个站点，走哪条路径
表现都不一样，出问题时也说不清该信哪个数。

这里只统一"全项目共用"的三样东西，不接管各模块自己的业务重试：
1) BROWSER_UA：所有"假装浏览器"的抓取共用一份；
2) TIMEOUTS：按"这一步等多久算卡死"分档，而不是按心情写数字；
3) fetch_bytes / fetch_text：带上限的取数，超限就断，不让一张错链图片把内存吃满。
"""
from __future__ import annotations

import urllib.request
from typing import Any, Dict, Mapping, Optional

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 超时表（秒）。键是"用途"，不是接口名——接口会换，用途不会。
TIMEOUTS: Dict[str, float] = {
    "probe": 2.0,     # 本机服务探活，慢一点就说明没起来
    "api": 8.0,       # 结构化接口（JSON）
    "html": 12.0,     # 页面抓取，榜单页往往要等渲染
    "image": 6.0,     # 单张图片
    "upload": 20.0,   # 上传 / 提交类
}

DEFAULT_MAX_BYTES = 4 * 1024 * 1024


def timeout(kind: str, default: float = 8.0) -> float:
    """取某一档超时；写错的档位回落到默认值，不抛异常。"""
    key = str(kind or "").strip().lower()
    try:
        return float(TIMEOUTS.get(key, default))
    except Exception:
        return float(default)


def headers(extra: Optional[Mapping[str, Any]] = None) -> Dict[str, str]:
    """默认请求头 + 调用方覆盖。值为 None 的键直接丢掉，避免发出空头。"""
    out: Dict[str, str] = {
        "User-Agent": BROWSER_UA,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if extra:
        for k, v in extra.items():
            if v is None:
                continue
            out[str(k)] = str(v)
    return out


def fetch_bytes(url: str, kind: str = "api", extra_headers: Optional[Mapping[str, Any]] = None,
                max_bytes: int = DEFAULT_MAX_BYTES, timeout_s: Optional[float] = None) -> bytes:
    """取一段字节，超过 ``max_bytes`` 立刻停手。

    抛异常（网络/HTTP 错误）交给调用方决定记日志还是重试——这里不吞，
    吞在这里等于把"取不到"伪装成"取到了空"。
    """
    limit = int(max_bytes or DEFAULT_MAX_BYTES)
    seconds = float(timeout_s) if timeout_s else timeout(kind)
    req = urllib.request.Request(str(url), headers=headers(extra_headers))
    buf = bytearray()
    with urllib.request.urlopen(req, timeout=seconds) as resp:
        while True:
            if len(buf) >= limit:
                break
            chunk = resp.read(min(65536, limit - len(buf)))
            if not chunk:
                break
            buf.extend(chunk)
    return bytes(buf)


def fetch_text(url: str, kind: str = "html", encoding: str = "utf-8",
               extra_headers: Optional[Mapping[str, Any]] = None,
               max_bytes: int = DEFAULT_MAX_BYTES, timeout_s: Optional[float] = None) -> str:
    """取一段文本；解码失败按 replace 处理，不让一个坏字节把整页作废。"""
    raw = fetch_bytes(url, kind=kind, extra_headers=extra_headers,
                      max_bytes=max_bytes, timeout_s=timeout_s)
    return raw.decode(encoding or "utf-8", errors="replace")