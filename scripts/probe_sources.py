# -*- coding: utf-8 -*-
"""数据源体检：对每个登记的平台发一次真实请求，报告能不能拿到真数据。

用法：
    py\\python.exe scripts\\probe_sources.py            # 全测
    py\\python.exe scripts\\probe_sources.py fastmoss   # 只测一个

结果落 runtime\\sources.json（带时间戳，6 小时内有效），
报告同时写到 runtime\\logs\\sources_report.txt。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def out(msg: str) -> None:
    sys.stdout.write(msg + "\n")


def main() -> int:
    from xiaoying import data_source

    keys = [a for a in sys.argv[1:] if a in data_source.SOURCES] or None
    for key in (keys or list(data_source.SOURCES)):
        site = data_source.probe(key)
        data = data_source.probe_data(key)
        out(
            "%-9s 站点=%-4s %6sms  数据=%-4s   %s"
            % (
                key,
                "通" if site.get("ok") else "不通",
                site.get("ms"),
                "可取" if data.get("data_ok") else "取不到",
                (data.get("why") or site.get("why") or "-")[:70],
            )
        )

    lines = []
    for row in data_source.table():
        lines.append(
            "%-9s %-14s 方式=%-9s 登录=%-5s 可显示数字=%s  %s"
            % (
                row["key"],
                row["name"],
                row["mode"],
                "需要" if row["login"] else "不需要",
                "是" if row["usable"] else "否",
                row["reason"],
            )
        )
    text = "\n".join(lines)
    out("")
    out(text)
    out("")
    out(data_source.summary())
    try:
        logdir = ROOT / "runtime" / "logs"
        logdir.mkdir(parents=True, exist_ok=True)
        (logdir / "sources_report.txt").write_text(text + "\n", encoding="utf-8")
    except Exception as e:
        out("报告写入失败：%r" % (e,))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())