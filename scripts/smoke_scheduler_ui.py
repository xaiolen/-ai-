# -*- coding: utf-8 -*-
"""调度中心界面冒烟（需要图形界面，CI 无显示器时请手动跑）。

    py\\python.exe scripts\\smoke_scheduler_ui.py

做的事情：用假 app 真建一个 Tk 窗口，把「作业队列 / 定时计划 / 高风险审批」
三个页签装配一遍，然后核对结构——顶层分块数、页签文字与顺序、三张表的行数、
顶部统计条的数值。

为什么值得单独跑：这些界面代码是 tkinter 直接拼的，语法过了也可能
「少一个 pack → 一大块看不见」「页签顺序反了」，光靠单测看不出来。
"""
import sys
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import scheduler_ui  # noqa: E402


class FakeOC:
    worker_alive = False
    _http = None

    def stats(self):
        return {"pending": 1, "running": 0, "done": 2, "failed": 0, "cancelled": 0}

    def jobs(self, n=100):
        return [{"id": "j1", "name": "冒烟作业", "state": "done",
                 "created": "2026-12-07 10:00:00", "attempt": 1, "retries": 0,
                 "alert": "", "workflow": "w.json", "result": "{}"},
                {"id": "j2", "name": "失败作业", "state": "failed",
                 "created": "2026-12-07 11:00:00", "attempt": 2, "retries": 1,
                 "alert": "步骤 3 失败", "workflow": "w.json", "result": "{}"}]

    def schedules(self):
        return [{"id": "s1", "name": "每小时", "workflow": "w.json", "every_minutes": 60,
                 "enabled": 1, "next_run": "2026-12-07 11:00:00", "last_run": ""}]

    def approvals(self, status=None, n=100):
        return [{"id": "a1", "created": "2026-12-07 09:00:00", "job_name": "冒烟作业",
                 "step_index": 3, "step_name": "点击支付", "risk": "high", "status": "pending"}]


class FakeApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.withdraw()
        self.th = {"family": "Microsoft YaHei"}
        self.cfg = {"opencore": {"retries": 2}}
        self.wf = SimpleNamespace(path=None, name="冒烟流程")
        self.oc = FakeOC()
        self.history = SimpleNamespace(get_approval=lambda _i: {"job_name": "冒烟作业"})
        self._scheduler_win = None


def _walk(widget, cls_name, out):
    for child in widget.winfo_children():
        if child.winfo_class() == cls_name:
            out.append(child)
        _walk(child, cls_name, out)


def main() -> int:
    try:
        root = FakeApp()
    except tk.TclError as exc:
        print(f"跳过：当前环境没有图形界面（{exc}）")
        return 0

    win = scheduler_ui.open_scheduler(root)
    root.update_idletasks()

    trees, tabs, labels = [], [], []
    _walk(win, "Treeview", trees)
    _walk(win, "TNotebook", tabs)
    _walk(win, "Label", labels)

    problems = []
    blocks = len(win.winfo_children())
    if blocks != 3:
        problems.append(f"顶层分块应为 3（页头 / 内容 / 底部条），实际 {blocks}")

    tab_text = [t.tab(i, "text") for t in tabs for i in t.tabs()]
    if tab_text != ["作业队列", "定时计划", "高风险审批"]:
        problems.append(f"页签不符：{tab_text}")

    rows = sorted(len(t.get_children()) for t in trees)
    if rows != [1, 1, 2]:
        problems.append(f"各表行数应为 [1, 1, 2]（计划 1 / 审批 1 / 作业 2），实际 {rows}")

    stat_texts = [l.cget("text") for l in labels]
    if not ({"1", "2", "0"} <= set(stat_texts)):
        problems.append(f"统计条数值没刷上：{stat_texts}")

    win.destroy()
    root.destroy()

    if problems:
        print("冒烟失败：")
        for p in problems:
            print("  -", p)
        return 1
    print("调度中心冒烟通过：3 个分块 / 3 个页签 / 表行数 1·1·2 / 统计条已刷新")
    return 0


if __name__ == "__main__":
    sys.exit(main())