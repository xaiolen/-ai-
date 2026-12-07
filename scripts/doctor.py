# -*- coding: utf-8 -*-
"""体检：py\\python.exe scripts\\doctor.py [天数]  —— 只诊断，不改任何东西。"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import doctor  # noqa: E402


def main() -> int:
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    result = doctor.run(days)
    sys.stdout.write(doctor.render(result) + "\n")
    path = doctor.write(days, "doctor-%s.md" % time.strftime("%Y%m%d-%H%M"))
    if path:
        sys.stdout.write("\n已保存：%s\n" % path)
    return 0 if result.get("verdict") != "fail" else 1


if __name__ == "__main__":
    raise SystemExit(main())