# -*- coding: utf-8 -*-
"""把 1688 手工核到的采购价回填进选品库。

链条在你手动以图搜款那里就结束了，采购价只有你能给。填进来之后，
利润页的「估算单件净利」才从估的变成真账。

用法：
  py\\python.exe scripts\\set_cost.py 1729xxxxxxxx 18.5
  py\\python.exe scripts\\set_cost.py 1729xxxxxxxx 18.5 --source 1688 --note "同款，含运费"
  py\\python.exe scripts\\set_cost.py 18.5 1729xxxxxxxx        # 顺序反了也能认
  py\\python.exe scripts\\set_cost.py --list                   # 看最近 20 个商品ID
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import selection_store  # noqa: E402


def _looks_like_id(text):
    """商品ID 常常是一长串纯数字（如 1729123456789012345），不能当价格。"""
    body = str(text or "").replace(",", "").strip()
    return body.isdigit() and len(body) >= 7


def _pick_args(argv):
    """把位置参数里的「一个 ID + 一个数字」认出来，不要求顺序。

    商品ID 和价格都可能是纯数字，所以不能「见到数字就当价格」：
    两个都像数字时，整数且位数多的那个当 ID，另一个当价格。
    """
    items = []
    for text in argv:
        if text.startswith("-"):
            continue
        try:
            items.append((text, float(text.replace(",", ""))))
        except ValueError:
            items.append((text, None))
    if len(items) >= 2 and all(value is not None for _text, value in items):
        ids = [text for text, value in items if value is not None and _looks_like_id(text)]
        if len(ids) == 1:
            key = ids[0]
            rest = [value for text, value in items if text != key]
            return key, (rest[0] if rest else None)
    key, price = "", None
    for text, value in items:
        if value is None:
            if not key:
                key = text
            continue
        if price is None:
            price = value
    return key, price


def main() -> int:
    argv = sys.argv[1:]
    if not argv or "--help" in argv or "-h" in argv:
        sys.stdout.write(__doc__ or "")
        return 0
    if "--list" in argv:
        rows = selection_store.latest_rows("fastmoss", limit=20)
        rows += selection_store.latest_rows("feigua", limit=20)
        rows += selection_store.latest_rows("zhenghe", limit=20)
        if not rows:
            sys.stdout.write("本机商品库是空的，先跑一次采集。\n")
            return 0
        for row in rows:
            sys.stdout.write("%-14s %-10s %s\n" % (
                row.get("商品ID") or "-", row.get("平台") or "-",
                (row.get("标题") or "")[:40]))
        return 0

    platform = "fastmoss"
    if "--platform" in argv:
        idx = argv.index("--platform")
        if idx + 1 < len(argv):
            platform = argv[idx + 1]
    source = "1688手动录入"
    if "--source" in argv:
        idx = argv.index("--source")
        if idx + 1 < len(argv):
            source = argv[idx + 1]
    note = ""
    if "--note" in argv:
        idx = argv.index("--note")
        if idx + 1 < len(argv):
            note = argv[idx + 1]

    skip = {"--platform", "--source", "--note"}
    clean = []
    i = 0
    while i < len(argv):
        if argv[i] in skip:
            i += 2
            continue
        clean.append(argv[i])
        i += 1

    key, price = _pick_args(clean)
    if not key or price is None:
        sys.stdout.write("参数不全：需要一个商品ID和一个价格。\n\n" + (__doc__ or ""))
        return 2
    result = selection_store.set_purchase_price(platform, key, price, source=source, note=note)
    if not result.get("ok"):
        sys.stdout.write("没写成：%s\n" % result.get("reason"))
        return 1
    sys.stdout.write("已录入：%s（%s）采购价 %.2f 元，来源 %s\n" % (
        result["标题"] or result["商品ID"], result["商品ID"],
        result["1688采购价"], result["采购价来源"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())