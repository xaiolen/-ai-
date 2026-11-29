# -*- coding: utf-8 -*-
"""Excel / WPS 连接器：只检测本机已安装的 Office/WPS，不把 Office/WPS 打进安装包。"""
from __future__ import annotations

import os
import shutil
import winreg
from pathlib import Path
from typing import Dict, List


def _reg(root, key: str) -> str:
    try:
        with winreg.OpenKey(root, key) as k:
            v, _ = winreg.QueryValueEx(k, "")
            return str(v)
    except Exception:
        return ""


def detect() -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for exe in ("wps.exe", "et.exe", "excel.exe"):
        p = shutil.which(exe)
        if p:
            out.append({"kind": "wps" if exe in ("wps.exe", "et.exe") else "excel",
                        "name": exe, "path": p, "progid": ""})
    # WPS ProgID
    for progid in ("KWPS.Application", "KET.Application", "WPS.Application"):
        try:
            import win32com.client  # type: ignore
            app = win32com.client.Dispatch(progid)
            out.append({"kind": "wps", "name": progid, "path": "", "progid": progid})
            try:
                app.Quit()
            except Exception:
                pass
            break
        except Exception:
            continue
    # Office 安装路径
    for key in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\excel.exe",
                r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\excel.exe"):
        p = _reg(winreg.HKEY_LOCAL_MACHINE, key)
        if p and Path(p).exists():
            out.append({"kind": "excel", "name": "Excel", "path": p, "progid": "Excel.Application"})
            break
    # 去重
    seen = set()
    uniq = []
    for item in out:
        k = (item["kind"], item["name"], item["path"], item["progid"])
        if k not in seen:
            seen.add(k)
            uniq.append(item)
    return uniq


def resolve(cfg: dict) -> Dict[str, str]:
    c = (cfg.get("connectors") or {}).get("excel") or {}
    path = str(c.get("path") or "").strip()
    progid = str(c.get("progid") or "").strip()
    if path and Path(path).exists():
        return {"ok": True, "kind": "excel", "path": path, "progid": progid or "Excel.Application",
                "note": "使用配置的 Excel/WPS 路径"}
    found = detect()
    if found:
        return {"ok": True, **found[0], "note": "自动检测到本机 Excel/WPS"}
    return {"ok": False, "path": "", "progid": "", "note": "未检测到 Excel/WPS；请先安装 Office 或 WPS，或在设置页填写路径/ProgID"}


def save(cfg: dict, path: str = "", progid: str = "") -> None:
    cfg.setdefault("connectors", {}).setdefault("excel", {})
    cfg["connectors"]["excel"].update({"path": path.strip(), "progid": progid.strip()})
