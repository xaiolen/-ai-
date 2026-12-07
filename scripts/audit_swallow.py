# -*- coding: utf-8 -*-
"""静默异常体检：数清「except 之后什么都不做」的地方，并防止新增。

清单里第 25–28 条说的就是这件事：全仓上千处 except，多数直接 pass，
出了问题屏幕上什么都没显示。这个脚本给一张按文件排序的清单，
再加一个基线文件，下次改完能立刻看出「有没有新增的静默坑」。

用法：
    py\\python.exe scripts\\audit_swallow.py              # 只报告
    py\\python.exe scripts\\audit_swallow.py --save       # 存基线
    py\\python.exe scripts\\audit_swallow.py --strict     # 比基线多就失败（CI 用）

判定口径（保守，不误报）：
- 只算项目自己的代码（xiaoying/、scripts/、tests/ 除外的根目录 .py、doctor.py 等）；
- 只算 except 块里「只有一个 pass / ... 」的，带日志或 return 的都不算；
- except 变量里有 swallow.note 的当然也不算（那已经是记账过的）。
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "tests" / "swallow_baseline.json"
SKIP_DIRS = {"py", "models", "runtime", "tests", ".git", ".devtools",
             "node_modules", "__pycache__", ".pytest_cache", "assets"}


def project_files() -> List[Path]:
    out = []
    for p in ROOT.rglob("*.py"):
        rel = p.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        out.append(p)
    return sorted(out)


def silent_handlers(path: Path) -> List[Tuple[int, str]]:
    """返回 [(行号, 异常类型名)]，只列 body 里只有一个 pass 的处理器。"""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    except SyntaxError:
        return []
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        body = [b for b in node.body
                if not (isinstance(b, ast.Expr) and isinstance(getattr(b, "value", None), ast.Constant))]
        if len(body) == 1 and isinstance(body[0], (ast.Pass,)):
            found.append((node.lineno, getattr(node.type, "id", "") or "bare"))
    return found


def scan() -> Dict[str, Dict[str, object]]:
    rows: Dict[str, Dict[str, object]] = {}
    for p in project_files():
        hits = silent_handlers(p)
        if not hits:
            continue
        rel = str(p.relative_to(ROOT)).replace("\\", "/")
        rows[rel] = {"count": len(hits), "lines": [h[0] for h in hits][:40]}
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save", action="store_true", help="把当前结果写成基线")
    ap.add_argument("--strict", action="store_true", help="比基线多就返回非零（CI 用）")
    ap.add_argument("--top", type=int, default=12)
    args = ap.parse_args()

    rows = scan()
    total = sum(int(r["count"]) for r in rows.values())

    print(f"静默 except（body 只有一个 pass）：{total} 处 / {len(rows)} 个文件")
    for rel, info in sorted(rows.items(), key=lambda kv: -int(kv[1]["count"]))[:args.top]:
        lines = ",".join(str(x) for x in info["lines"][:8])
        print(f"  {info['count']:4d}  {rel}  (行 {lines}…)")

    if args.save:
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(json.dumps({"total": total, "files": rows},
                                       ensure_ascii=False, indent=1), "utf-8")
        print(f"基线已写入 {BASELINE}")
        return 0

    if args.strict and BASELINE.exists():
        base = json.loads(BASELINE.read_text(encoding="utf-8"))
        base_total = int(base.get("total") or 0)
        added = []
        for rel, info in rows.items():
            old = int((base.get("files") or {}).get(rel, {}).get("count") or 0)
            if int(info["count"]) > old:
                added.append(f"{rel}：{old} → {info['count']}")
        if added:
            print("\n新增的静默 except（请改成分级记账）：")
            for a in added:
                print("  ·", a)
            return 1
        print(f"\n与基线一致或更少（基线 {base_total}，当前 {total}）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())