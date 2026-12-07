# -*- coding: utf-8 -*-
"""翻页兜底：页码读不到时不能直接判失败，但也绝不能假装翻页成功。"""
import types
import unittest
from unittest import mock

from xiaoying import selection_pipeline as SP


class FakePipe:
    """只借用 _goto_page / _table_sig，不跑真实 __init__。"""

    def __init__(self, platform="fastmoss"):
        self.platform = platform
        self.logs = []
        self.log = lambda msg, level="info": self.logs.append((msg, level))

    def _wait_page(self, page, max_wait=2.2, poll=0.12):
        return self.wait_results.pop(0) if self.wait_results else 0


def _pipe(platform="fastmoss", wait_results=None):
    pipe = FakePipe(platform)
    pipe.wait_results = list(wait_results or [])
    obj = SP.SelectionPipeline.__new__(SP.SelectionPipeline)
    obj.platform = platform
    obj.log = pipe.log
    obj._wait_page = types.MethodType(lambda self, *a, **k: pipe._wait_page(*a, **k), obj)
    obj._table_sig = types.MethodType(lambda self: pipe.sig_values.pop(0) if pipe.sig_values else "", obj)
    obj.pipe = pipe
    pipe.sig_values = []
    return obj


class GotoPageFastmossTests(unittest.TestCase):
    def test_success_when_page_readback_matches(self):
        obj = _pipe(wait_results=[2])
        obj.pipe.sig_values = ["10#a", "10#b"]
        with mock.patch.object(SP, "_safe_eval", return_value={"ok": True}), \
                mock.patch.object(SP, "browser", return_value=object()):
            self.assertTrue(obj._goto_page(2))

    def test_readback_zero_but_rows_changed_counts_as_success(self):
        obj = _pipe(wait_results=[0])
        obj.pipe.sig_values = ["10#第1页", "10#第2页"]
        with mock.patch.object(SP, "_safe_eval", return_value={"ok": True}), \
                mock.patch.object(SP, "browser", return_value=object()):
            self.assertTrue(obj._goto_page(2))
        self.assertTrue(any("表格内容已变化" in m for m, _ in obj.pipe.logs))

    def test_readback_zero_and_rows_unchanged_is_failure(self):
        obj = _pipe(wait_results=[0, 0, 0])
        obj.pipe.sig_values = ["10#同上", "10#同上"] * 3
        with mock.patch.object(SP, "_safe_eval", return_value={"ok": True}), \
                mock.patch.object(SP, "browser", return_value=object()):
            self.assertFalse(obj._goto_page(3))
        self.assertTrue(any("表格内容也没变" in m for m, _ in obj.pipe.logs))

    def test_falls_back_to_next_page_when_jump_box_missing(self):
        obj = _pipe(wait_results=[2])
        obj.pipe.sig_values = ["10#a", "10#b"]

        calls = []

        def fake_eval(_b, js, _ctx):
            calls.append(js)
            if "__PAGE__" in js or "ant-pagination-options-quick-jumper" in js:
                return {"ok": False, "err": "no-jump"}
            return {"ok": True}

        with mock.patch.object(SP, "_safe_eval", side_effect=fake_eval), \
                mock.patch.object(SP, "browser", return_value=object()):
            self.assertTrue(obj._goto_page(2))
        self.assertTrue(any("下一页" in js for js in calls), "应在跳页框缺失时点下一页")
        self.assertTrue(any("改用「下一页」" in m for m, _ in obj.pipe.logs))

    def test_no_jump_and_no_next_gives_up_after_retries(self):
        obj = _pipe(wait_results=[0, 0, 0])
        obj.pipe.sig_values = []
        with mock.patch.object(SP, "_safe_eval", return_value={"ok": False, "err": "no-next"}), \
                mock.patch.object(SP, "browser", return_value=object()):
            self.assertFalse(obj._goto_page(5))


class GotoPageSequentialTests(unittest.TestCase):
    """飞瓜/郑和是逐页点「下一页」，页码读不到时也要能用内容变化兜底。"""

    def _obj(self, platform, sig_values):
        obj = _pipe(platform)
        obj.pipe.sig_values = list(sig_values)
        return obj

    def test_feigua_accepts_when_rows_changed_but_page_unreadable(self):
        obj = self._obj("feigua", ["10#第1页", "10#第2页"])
        states = [{"page": 1}, {"page": 0}]
        with mock.patch.object(SP, "_safe_eval",
                               side_effect=[states[0], {"ok": True}, states[1]]), \
                mock.patch.object(SP, "browser", return_value=object()), \
                mock.patch.object(obj, "_wait_page", return_value=0):
            self.assertTrue(obj._goto_page(2))

    def test_feigua_rejects_when_rows_unchanged(self):
        obj = self._obj("feigua", ["10#同上", "10#同上"])
        with mock.patch.object(SP, "_safe_eval",
                               side_effect=[{"page": 1}, {"ok": True}, {"page": 0}]), \
                mock.patch.object(SP, "browser", return_value=object()), \
                mock.patch.object(obj, "_wait_page", return_value=0):
            self.assertFalse(obj._goto_page(2))

    def test_zhenghe_accepts_when_rows_changed_but_page_unreadable(self):
        obj = self._obj("zhenghe", ["10#第1页", "10#第2页"])
        with mock.patch.object(SP, "_safe_eval",
                               side_effect=[{"page": 1}, {"ok": True}, {"page": 0}]), \
                mock.patch.object(SP, "browser", return_value=object()), \
                mock.patch.object(obj, "_wait_page", return_value=0):
            self.assertTrue(obj._goto_page(2))

    def test_zhenghe_rejects_when_rows_unchanged(self):
        obj = self._obj("zhenghe", ["10#同上", "10#同上"])
        with mock.patch.object(SP, "_safe_eval",
                               side_effect=[{"page": 1}, {"ok": True}, {"page": 0}]), \
                mock.patch.object(SP, "browser", return_value=object()), \
                mock.patch.object(obj, "_wait_page", return_value=0):
            self.assertFalse(obj._goto_page(2))


if __name__ == "__main__":
    unittest.main()