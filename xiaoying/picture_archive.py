# -*- coding: utf-8 -*-
"""主图 / 详情图批量下载归档。

把选中商品的主图（及详情图）批量落到本机归档目录，便于打样沟通。
- 本地已落盘图：直接拷贝，不再联网；
- 远程 URL：走 imagefetch 原子写（临时文件 + os.replace），不留半张图；
- 下载失败逐条记录，不中断整批；产物落在软件盘 runtime 目录，不写系统盘。
"""
from __future__ import annotations

import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List

from . import imagefetch
from .selection_data import OUTPUT_DIR

_ARCHIVE_ROOT = OUTPUT_DIR / "archive"
_SAFE = re.compile(r"[^\w\u4e00-\u9fa5.-]+")


def _safe_name(text: str, fallback: str) -> str:
    s = _SAFE.sub("_", str(text or "").strip())[:40]
    return s or fallback


def _dest_for(item: Dict[str, Any], index: int, out_dir: Path) -> Path:
    pid = _safe_name(item.get("商品ID") or "", "item")
    title = _safe_name(item.get("标题") or "", "pic")
    return out_dir / f"{index:03d}_{pid}_{title}.jpg"


def archive(items: List[Dict[str, Any]], out_dir: str = "") -> Dict[str, Any]:
    """批量归档。返回 {dir, saved, failed, details:[{title, url, ok, path}]}。"""
    if not items:
        return {"dir": "", "saved": 0, "failed": 0, "details": []}

    stamp = time.strftime("%Y%m%d_%H%M%S")
    target_dir = Path(out_dir) if out_dir else _ARCHIVE_ROOT / stamp
    target_dir.mkdir(parents=True, exist_ok=True)

    details: List[Dict[str, Any]] = []
    saved = 0
    failed = 0
    for i, item in enumerate(items):
        src = str(item.get("主图") or item.get("image") or "").strip()
        if not src:
            details.append({"title": str(item.get("标题") or ""), "url": "", "ok": False,
                            "path": "", "reason": "无主图"})
            failed += 1
            continue
        dest = _dest_for(item, i, target_dir)
        ok = False
        reason = ""
        try:
            if src.lower().startswith(("http://", "https://", "data:")):
                ok = imagefetch.save(src, dest)
                if not ok:
                    reason = "图片下载失败"
            else:
                local = Path(src)
                if local.exists():
                    shutil.copy2(str(local), str(dest))
                    ok = True
                else:
                    reason = "本地图不存在"
        except Exception as exc:  # noqa: BLE001
            reason = "%s: %s" % (type(exc).__name__, exc)
        if ok:
            saved += 1
        else:
            failed += 1
        details.append({"title": str(item.get("标题") or ""), "url": src, "ok": ok,
                        "path": str(dest) if ok else "", "reason": reason})

    return {"dir": str(target_dir), "saved": saved, "failed": failed, "details": details}
