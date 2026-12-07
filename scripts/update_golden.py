# -*- coding: utf-8 -*-
"""重算 golden 快照，并逐字段列出差异。

用法：
    py\\python.exe scripts\\update_golden.py           # 只看差异，不改文件
    py\\python.exe scripts\\update_golden.py --write   # 确认差异符合预期后落盘

规矩：默认绝不写盘。站点改版导致解析变化、或你有意改了解析规则时，
先跑一遍看清「到底哪几个字段变了、从多少变成多少」，确认是想要的结果，再 --write。
快照文件本身带着语料原文，所以只改解析代码、不动这个脚本也能重算。

输出走一次性 sys.stdout.write：先攒齐再打印，避免半截报告被日志截断。
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying.selection_data import parse_detail_text  # noqa: E402

GOLDEN = ROOT / "tests" / "golden" / "parse_detail_text.json"


def compute(case):
    row = parse_detail_text(case["text"], **case["input"])
    row.pop("采集时间", None)
    return row


def render_diff(cases):
    """返回（报告文本行, 变更用例数, 变更字段数）。"""
    lines = []
    changed_cases = 0
    changed_fields = 0

    for name, case in cases.items():
        got = compute(case)
        old = case["output"]
        diffs = []
        for key in sorted(set(old) | set(got)):
            if old.get(key) != got.get(key):
                diffs.append((key, old.get(key, "<缺失>"), got.get(key, "<缺失>")))
        if diffs:
            changed_cases += 1
            changed_fields += len(diffs)
            lines.append(f"[{name}] {len(diffs)} 个字段有变化")
            for key, was, now in diffs:
                lines.append(f"    {key}: {was!r} -> {now!r}")

    if changed_cases:
        lines.append(f"合计：{changed_cases} 条用例 / {changed_fields} 个字段有差异。")
    else:
        lines.append("快照与当前解析结果完全一致，无需更新。")
    return lines, changed_cases, changed_fields


def main():
    ap = argparse.ArgumentParser(description="重算 parse_detail_text 的 golden 快照")
    ap.add_argument("--write", action="store_true", help="把差异写回快照文件")
    args = ap.parse_args()

    cases = json.loads(GOLDEN.read_text(encoding="utf-8"))
    lines, changed_cases, _ = render_diff(cases)

    if changed_cases and args.write:
        for case in cases.values():
            case["output"] = compute(case)
        GOLDEN.write_text(json.dumps(cases, ensure_ascii=False, indent=1, sort_keys=True),
                          encoding="utf-8")
        lines.append(f"已写回 {GOLDEN}")
    elif changed_cases:
        lines.append("未写盘。确认差异符合预期后加 --write。")

    sys.stdout.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())