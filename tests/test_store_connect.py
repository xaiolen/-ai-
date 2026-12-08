# -*- coding: utf-8 -*-
"""坏库重建路径：开库 / 设参数阶段失败的连接必须显式关闭，不能残留句柄。"""
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import selection_store  # noqa: E402


def _bad_conn():
    c = mock.Mock()
    c.execute.side_effect = sqlite3.DatabaseError("corrupt db")
    return c


def _good_conn():
    return mock.Mock()


class TestConnectLeak(unittest.TestCase):
    def test_open_failure_closes_stale_conn(self):
        first, second = _bad_conn(), _good_conn()
        with mock.patch.object(selection_store.sqlite3, "connect",
                               side_effect=[first, second]), \
             mock.patch.object(selection_store, "_rebuild_corrupt_db") as rebuild:
            conn = selection_store._connect()
        # 开库 / 设参数阶段失败的连接在 _open 内部被显式关闭，不再困在局部变量里。
        first.close.assert_called_once()
        rebuild.assert_called_once_with(None)
        self.assertIs(conn, second)

    def test_rebuild_failure_does_not_block_reopen(self):
        first, second = _bad_conn(), _good_conn()
        with mock.patch.object(selection_store.sqlite3, "connect",
                               side_effect=[first, second]), \
             mock.patch.object(selection_store, "_rebuild_corrupt_db",
                               side_effect=OSError("archive failed")):
            conn = selection_store._connect()
        # 归档自身失败不应阻断重建：仍能拿到新连接。
        self.assertIs(conn, second)
        first.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
