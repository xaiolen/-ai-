# -*- coding: utf-8 -*-
"""安装完成前运行：只读扫描本机硬件，自动写入推荐档位。

不装驱动、不改系统；只写 config.json 的 active_profile / model_selection。
用户如果之前在设置里手动锁定过档位，则尊重锁定，不覆盖。
"""
from __future__ import annotations

import datetime
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from xiaoying.config import load_config          # noqa: E402
from xiaoying import autoselect                  # noqa: E402
from xiaoying.app import PROFILE_TITLES           # noqa: E402


def main() -> int:
    cfg = load_config()
    sel = cfg.get("model_selection") or {}
    out_dir = ROOT / "runtime" / "logs"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "hardware_scan.txt"
    if sel.get("locked"):
        out_file.write_text("用户已手动锁定档位，跳过自动扫描。\n", encoding="utf-8")
        return 0
    sel["auto"] = True
    sel["locked"] = False
    cfg["model_selection"] = sel
    res = autoselect.select(cfg, persist=True)
    a = res.get("assess") or {}
    hw = a.get("hardware") or {}
    gp = hw.get("gpu") or {}
    primary = gp.get("primary") or {}
    lines = [
        "小莹安装前硬件扫描",
        "====================",
        f"时间：{datetime.datetime.now():%Y-%m-%d %H:%M:%S}",
        f"CPU：{hw.get('cpu', '?')} 线程",
        f"内存：{hw.get('ram_gb', '?')} GB",
        f"显卡：{primary.get('name') or ('未检测到 NVIDIA 独显' if not gp.get('available') else '未知')}",
        f"显存：{a.get('vram_gb', 0):g} GB",
        f"推荐档位：{PROFILE_TITLES.get(res.get('profile'), res.get('profile'))}",
        f"选档原因：{a.get('mode', '')}",
    ]
    for w in a.get("warnings") or []:
        lines.append(f"提醒：{w}")
    out_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        try:
            out_dir = ROOT / "runtime" / "logs"
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "hardware_scan.txt").write_text(
                f"硬件扫描失败，保留当前配置：{exc}\n", encoding="utf-8")
        except Exception:
            pass
        raise SystemExit(0)

