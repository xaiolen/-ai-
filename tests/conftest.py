# -*- coding: utf-8 -*-
"""让 tests/ 在 pytest 下也能直接 import xiaoying（unittest 由 -t . 保证）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))