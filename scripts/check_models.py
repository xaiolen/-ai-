# -*- coding: utf-8 -*-
r"""检查 A/B/cloud 档位的模型端点与本地文件，不发送用户数据。

用法：
  py\python.exe scripts\check_models.py
  py\python.exe scripts\check_models.py --profile B
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from xiaoying import model_profiles
from xiaoying.config import load_config


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default=None)
    ap.add_argument("--timeout", type=float, default=3.0)
    a = ap.parse_args()
    cfg = load_config()
    name = a.profile or cfg.get("active_profile") or "A"
    print(f"profile={name}")
    out = model_profiles.test_profile(cfg, name, timeout=a.timeout)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if name == "A":
        for f in ("ui-tars-2b-q4_k_m.gguf", "qwen2.5-vl-3b-q4_k_m.gguf", "qwen2.5-vl-3b-mmproj.gguf"):
            p = ROOT / "models" / f
            print(f"{'OK ' if p.exists() else 'MISS'} {p}")
    if name == "B":
        print("B 档真实运行需要 NVIDIA + vLLM；模型目录可用 -GroundModel/-VisionModel 指定。")
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
