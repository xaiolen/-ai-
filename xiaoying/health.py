# -*- coding: utf-8 -*-
"""启动环境体检：把“缺什么、影响什么”直接写进日志，避免启动后无声失败。"""
from __future__ import annotations

import os
import shutil
import sys
import urllib.request
from pathlib import Path
from typing import Dict, List

from . import endpoints
from .config import ROOT


def _webview2() -> Dict[str, object]:
    fixed = ROOT / "runtime" / "webview2_fixed" / "msedgewebview2.exe"
    if fixed.exists():
        return {"ok": True, "detail": f"固定版运行时 {fixed}"}
    # 系统 Evergreen
    for base in (r"C:\Program Files (x86)\Microsoft\EdgeWebView\Application",
                 r"C:\Program Files\Microsoft\EdgeWebView\Application"):
        p = Path(base)
        if p.exists():
            return {"ok": True, "detail": f"系统 WebView2 {base}"}
    return {"ok": False, "detail": "缺少 WebView2；内置浏览器无法启动，请重装完整安装包"}


def _ollama() -> Dict[str, object]:
    exe = ROOT / "runtime" / "ollama" / "ollama.exe"
    if not exe.exists():
        return {"ok": False, "detail": "缺少 runtime/ollama/ollama.exe；AI 不可用，请重装完整安装包"}
    try:
        with urllib.request.urlopen(f"{endpoints.ollama_base()}/api/tags", timeout=2) as r:
            return {"ok": True, "detail": f"Ollama 已响应 {endpoints.ollama_netloc()}"}
    except Exception:
        return {"ok": True, "detail": "Ollama 运行时已内置，正在后台启动（首次启动约 10–30 秒）"}


def _connectors() -> Dict[str, object]:
    try:
        from . import connectors
        found = connectors.detect()
        return {"ok": bool(found), "detail": ("检测到 " + "、".join(str(x.get("name")) for x in found))
                if found else "未检测到 Excel/WPS；Excel 节点不可用，其它功能不受影响"}
    except Exception as e:
        return {"ok": False, "detail": f"Excel/WPS 检测失败：{e}"}


def _fastmoss() -> Dict[str, object]:
    try:
        from . import fastmoss_api
        st = fastmoss_api.status()
        if st.get("configured"):
            return {"ok": True, "detail": "FastMoss API Key 已配置（DPAPI）"}
        return {"ok": True, "detail": "FastMoss API Key 未配置；额度用尽时走网页模式"}
    except Exception as e:
        return {"ok": False, "detail": f"FastMoss Key 状态读取失败：{e}"}


def check_all() -> List[Dict[str, object]]:
    items = [
        {"name": "内置浏览器", **_webview2()},
        {"name": "AI 运行时", **_ollama()},
        {"name": "Excel/WPS 连接器", **_connectors()},
        {"name": "FastMoss", **_fastmoss()},
    ]
    try:
        db = ROOT / "runtime" / "selection"
        db.mkdir(parents=True, exist_ok=True)
        probe = db / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        items.append({"name": "数据目录", "ok": True, "detail": str(db)})
    except Exception as e:
        items.append({"name": "数据目录", "ok": False, "detail": f"不可写：{e}"})
    return items
