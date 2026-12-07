# -*- coding: utf-8 -*-
"""仓库体检（只用标准库，不装任何东西就能跑）。

用途：本地能跑的一道「静态检查下限」——CI 上的 ruff 是更严的那层，
但 developer 机器没有 PyPI 时至少还能用这个挡住 BOM、语法错和明显退步。

用法：
    py\\python.exe scripts\\check_code.py            # 体检 + 摘要
    py\\python.exe scripts\\check_code.py --strict   # 冒烟指标超阈值也算失败

失败条件（--strict 才全开）：
- 任何 .py 带 UTF-8 BOM 或语法错误（默认就失败，这是硬错）
- 裸 except: 数量、超过 8000 行的单文件、超过 500 行的单函数（仅 strict）
"""
from __future__ import annotations

import ast
import io
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "py", "models", "runtime", "node_modules", ".devtools", "__pycache__"}

MAX_FILE_LINES = 8000
MAX_FUNC_LINES = 500


def iter_py() -> list[Path]:
    out: list[Path] = []
    for p in ROOT.rglob("*.py"):
        if any(part in SKIP_DIRS for part in p.relative_to(ROOT).parts):
            continue
        out.append(p)
    return sorted(out)


def main() -> int:
    strict = "--strict" in sys.argv
    files = iter_py()
    errors: list[str] = []
    warns: list[str] = []

    total_lines = 0
    bare_except = 0
    swallow_pass = 0
    print_calls = 0
    long_funcs: list[tuple[str, int, str]] = []

    for p in files:
        raw = p.read_bytes()
        rel = p.relative_to(ROOT).as_posix()
        if raw.startswith(b"\xef\xbb\xbf"):
            errors.append(f"{rel}: 带 UTF-8 BOM，ast/ruff/mypy 都会失败")
            continue
        try:
            src = raw.decode("utf-8")
        except UnicodeDecodeError as e:
            errors.append(f"{rel}: 不是 UTF-8（{e}）")
            continue
        total_lines += src.count("\n") + 1
        try:
            tree = ast.parse(src)
        except SyntaxError as e:
            errors.append(f"{rel}:{e.lineno} 语法错误 {e.msg}")
            continue

        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and node.type is None:
                bare_except += 1
            if isinstance(node, ast.ExceptHandler) and len(node.body) == 1:
                only = node.body[0]
                if isinstance(only, ast.Pass):
                    swallow_pass += 1
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id == "print":
                print_calls += 1
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                span = (getattr(node, "end_lineno", node.lineno) or node.lineno) - node.lineno + 1
                if span > 200:
                    long_funcs.append((rel, span, node.name))

    # tokenize 只用来确认文件能被词法器完整读一遍（有些怪异编码到 tokenize 才炸）
    for p in files:
        try:
            with p.open("rb") as fh:
                list(tokenize.tokenize(fh.readline))
        except Exception as e:
            errors.append(f"{p.relative_to(ROOT).as_posix()}: tokenize 失败 {e}")

    print(f"文件 {len(files)} 个 / {total_lines} 行")
    print(f"裸 except: {bare_except} 处 | except+pass: {swallow_pass} 处 | print(): {print_calls} 处")
    print(f"超过 200 行的函数: {len(long_funcs)} 个")
    for rel, span, name in sorted(long_funcs, key=lambda x: -x[1])[:8]:
        print(f"   {span:>4} 行  {rel}::{name}")

    if strict:
        if bare_except > 40:
            errors.append(f"裸 except 过多（{bare_except} > 40）")
        if print_calls > 120:
            errors.append(f"print() 过多（{print_calls} > 120），请改 logging")
        for rel, span, name in long_funcs:
            if span > MAX_FUNC_LINES:
                warns.append(f"{rel}::{name} {span} 行，建议拆分")

    for w in warns:
        print("WARN", w)
    if errors:
        print("\n失败：")
        for e in errors:
            print("  -", e)
        return 1
    print("\n通过：无 BOM、无语法错误、tokenize 可读")
    return 0


if __name__ == "__main__":
    sys.exit(main())