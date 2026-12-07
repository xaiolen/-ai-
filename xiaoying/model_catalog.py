# -*- coding: utf-8 -*-
"""模型库目录：把每个档位做成与设置里同名的文件夹，并按档位提供一键下载。

说明：
- 真正的 Ollama 模型仍然由 Ollama 统一存在 runtime/ollama_models（blobs），
  模型库里放的是“同名档位文件夹 + 下载脚本 + 说明”，不复制大文件。
- 文件夹名与设置下拉框显示的名字完全一致，避免用户认错。
"""
from __future__ import annotations

import datetime
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List

from . import endpoints
from .config import ROOT


MODEL_SIZE = {
    "qwen2.5vl:3b": "约 3.1GB",
    "qwen2.5vl:7b": "约 4.7GB",
}

ILLEGAL = '\\/:*?"<>|'


def folder_name(label: str) -> str:
    """把档位名变成 Windows 合法文件夹名；只替换非法字符，不改文字。"""
    s = str(label or "").strip()
    for ch in ILLEGAL:
        s = s.replace(ch, "·")
    s = re.sub(r"[·]{2,}", "·", s).strip(" .")
    return s or "未命名档位"


def _local_tags(profile: Dict[str, Any]) -> List[str]:
    """只收集看起来像 Ollama 标签的本地模型（形如 name:tag）。"""
    base = str(profile.get("base_url") or "")
    if "127.0.0.1" not in base and "localhost" not in base:
        return []
    tags: List[str] = []
    for task in ("ground", "vision", "chat"):
        ep = (profile.get("endpoints") or {}).get(task) or {}
        tag = str(ep.get("model") or profile.get("model") or "").strip()
        if ":" not in tag or " " in tag:
            continue
        if tag not in tags:
            tags.append(tag)
    return tags


def _bat(tags: List[str]) -> str:
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "setlocal",
        'set "ROOT=%~dp0..\\..\\.."',
        'set "OLLAMA=%ROOT%\\runtime\\ollama\\ollama.exe"',
        'set "OLLAMA_MODELS=%ROOT%\\runtime\\ollama_models"',
        f'set "OLLAMA_HOST={endpoints.ollama_netloc()}"',
        'if not exist "%OLLAMA%" (',
        "  echo 找不到内置 Ollama：%OLLAMA%",
        "  pause",
        "  exit /b 1",
        ")",
        "rem 如果模型服务已经在跑，这一行会直接退出，不会影响现有服务",
        'start "" /B "%OLLAMA%" serve',
        "timeout /t 5 /nobreak >nul",
        "",
    ]
    for tag in tags:
        lines.append(f'echo 正在下载 {tag} ...')
        lines.append(f'"%OLLAMA%" pull {tag}')
        lines.append("if errorlevel 1 goto failed")
    lines += [
        "echo 下载完成。回到小莹设置里选中这个档位，点“保存并切换”。",
        'echo %date% %time% 已下载 ' + " ".join(tags) + ' > "已下载.txt"',
        "pause",
        "exit /b 0",
        ":failed",
        "echo 下载失败，请检查网络后重试。",
        "pause",
        "exit /b 1",
        "",
    ]
    return "\n".join(lines)


def ensure_catalog(cfg: Dict[str, Any], titles: Dict[str, str],
                   hardware: Dict[str, str], root: Path | None = None) -> Path:
    """创建/刷新模型库；返回模型库根目录。"""
    base = Path(root) if root else (ROOT / "runtime" / "模型库")
    base.mkdir(parents=True, exist_ok=True)
    profiles = cfg.get("model_profiles") or {}
    readme = [
        "小莹模型库",
        "==========",
        "",
        "这里的每个文件夹，名字都和“设置 · 模型档位”下拉框完全一样。",
        "需要哪个档位，就打开哪个文件夹，双击“下载模型.bat”。",
        "",
        "包内已带：qwen2.5vl:3b（入门独显 / 无独显兜底档直接可用）。",
        "其他档位（7B 等）按需下载，不预先占硬盘。",
        "",
        "实际模型文件由 Ollama 统一存放在 runtime\\ollama_models；",
        "本文件夹是“同名档位目录 + 下载入口”，不会重复复制 3GB 大文件。",
        "",
        "下载完成后，回到小莹：设置 → 选同名档位 → 保存并切换。",
        "",
    ]
    (base / "README-模型库说明.txt").write_text("\n".join(readme), encoding="utf-8")

    for key, prof in profiles.items():
        label = titles.get(key, str(prof.get("label") or key))
        folder = base / folder_name(label)
        folder.mkdir(parents=True, exist_ok=True)
        tags = _local_tags(prof)
        models = []
        if tags:
            models = [f"  - {t}（{MODEL_SIZE.get(t, '按实际下载大小')}）" for t in tags]
        else:
            models = ["  - 该档位不走 Ollama 下载（GGUF / 云端 API），请看下方说明。"]
        note = [
            f"档位：{label}",
            f"与设置里的名字一致：{label}",
            "",
            f"适用硬件：{hardware.get(key, '按当前电脑配置选择。')}",
            "",
            "需要的模型：",
            *models,
            "",
            "怎么用：",
            "  1. 双击本文件夹里的“下载模型.bat”（如果存在）。",
            "  2. 下载完成后，回到小莹设置，选中上面这个同名档位。",
            "  3. 点“保存并切换”。",
            "",
            "实际存放：runtime\\ollama_models（Ollama 统一管理，不会重复占空间）。",
            "",
            f"档位说明：{prof.get('description') or ''}",
            f"备注：{prof.get('note') or ''}",
            "",
            f"生成时间：{datetime.datetime.now():%Y-%m-%d %H:%M:%S}",
            "",
        ]
        (folder / "模型说明.txt").write_text("\n".join(note), encoding="utf-8")
        if tags:
            (folder / "下载模型.bat").write_text(_bat(tags), encoding="utf-8")
            marker = folder / "已下载.txt"
            if marker.exists():
                # 保留已有下载标记，不覆盖
                pass
        else:
            (folder / "无需下载.txt").write_text(
                "这个档位不使用 Ollama 模型下载。\n"
                "A 档需要把 GGUF 放到 models/；cloud 档需要填写云端 API Key。\n",
                encoding="utf-8",
            )
    return base


