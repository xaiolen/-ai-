# -*- coding: utf-8 -*-
"""OpenCore 生命周期收口：close() 必须同时 shutdown 与 server_close，
避免 HTTP 监听套接字残留（与网关 gateway.stop 口径一致）。

这里用源码静态断言，不在测试里真正起 HTTP 服务，防止占用 8765 端口。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SRC = ROOT / "xiaoying" / "opencore.py"


def _close_block() -> str:
    text = SRC.read_text(encoding="utf-8")
    start = text.index("def close(self)")
    # close 之后到下一个顶层 def / 文件尾
    nxt = text.find("\n    def ", start + 1)
    return text[start: nxt if nxt > 0 else len(text)]


class OpenCoreCloseTest(unittest.TestCase):
    def test_close_releases_http_socket(self):
        block = _close_block()
        self.assertIn("shutdown()", block, "close() 必须调用 httpd.shutdown() 停掉服务循环")
        self.assertIn("server_close()", block, "close() 必须调用 httpd.server_close() 显式释放监听套接字")

    def test_close_signals_worker_stop(self):
        block = _close_block()
        self.assertIn("_stop.set()", block, "close() 必须置位停止标志，让 worker/scheduler 退出")

    def test_close_joins_background_threads(self):
        block = _close_block()
        self.assertIn("join(", block, "close() 必须收口 worker/scheduler 后台线程")

    def test_close_releases_history_and_db(self):
        block = _close_block()
        self.assertIn("history.close()", block, "close() 必须关闭运行历史存储")
        self.assertIn("_conn.close()", block, "close() 必须关闭 sqlite 连接")


if __name__ == "__main__":
    unittest.main()
