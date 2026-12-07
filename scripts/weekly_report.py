# -*- coding: utf-8 -*-
"""一条命令出周报：py\\python.exe scripts\\weekly_report.py [天数] [平台]

输出走 sys.stdout.write（不是 print），和其它脚本的日志口径保持一致。
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import weekly  # noqa: E402


def main() -> int:
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    platform = sys.argv[2] if len(sys.argv) > 2 else ""
    text = weekly.render(weekly.collect(days=days, platform=platform))
    sys.stdout.write(text + "\n")
    path = weekly.save_text(text, "weekly-%s-%dd.md" % (time.strftime("%Y%m%d"), days))
    if path:
        sys.stdout.write("\n已保存：%s\n" % path)
        return 0
    sys.stdout.write("\n周报落盘失败（内容已打印在上方）。\n")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())