# -*- coding: utf-8 -*-
"""旧独立浏览器宿主冒烟（已停用）。

历史：以前内置浏览器由独立进程 ``xiaoying_browser_host.py`` 起一个 WebView2
窗口，本脚本真开一次窗等 ready、数标签再关掉。

现状：浏览器已改为侧边栏内嵌的第二实例（WebHost），随主程序起身并嵌在右侧
主区，不再另起独立窗口；旧独立宿主进程不再被任何入口拉起。第二实例的真机
验证请在主程序内进入「浏览器」视图查看，不再走本脚本。

本文件保留仅为避免历史引用断裂，运行后只回一份停用标记，不拉起任何窗口。
"""
import json
import sys


def main() -> int:
    sys.stdout.write(json.dumps({
        "deprecated": True,
        "message": "旧独立浏览器宿主已停用，内嵌第二实例随主程序启动",
    }, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
