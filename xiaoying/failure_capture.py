# -*- coding: utf-8 -*-
"""失败现场快照：步骤最终失败时自动截屏 + 记录定位尝试，便于无人值守排查。

只写本地 runtime/failures，不上传；截图失败不影响主流程。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict

from .config import ROOT

FAIL_DIR = ROOT / "runtime" / "failures"


def capture_failure(run_id: str, index: int, step: Any, message: str = "",
                    extra: Dict[str, Any] | None = None) -> Dict[str, Any]:
    FAIL_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    stem = f"{(run_id or 'run')[:12]}_step{int(index):02d}_{stamp}"
    png = FAIL_DIR / f"{stem}.png"
    meta_path = FAIL_DIR / f"{stem}.json"
    out: Dict[str, Any] = {"ok": False, "path": "", "meta": str(meta_path),
                           "step": str(getattr(step, "display", lambda: "")() or ""),
                           "time": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        from .screen import capture, redact_edges
        shot = capture()
        # 失败图只留本地；仍对标题栏/地址栏/任务栏做边缘脱敏，避免把账号信息带进截图。
        img = redact_edges(shot.image)
        img.save(png, format="PNG")
        out.update({"ok": True, "path": str(png), "width": img.width, "height": img.height,
                    "redacted": True})
    except Exception as e:
        out["error"] = str(e)
    err_meta: Dict[str, Any] = {}
    try:
        from . import error_classify
        ec = error_classify.classify(message)
        err_meta = {"category": ec.get("category"), "label": ec.get("label")}
    except Exception:
        err_meta = {}
    try:
        meta = {**out, "run_id": run_id, "index": int(index), "message": str(message or "")[:2000],
                "error_class": err_meta, "extra": extra or {}}
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return out
