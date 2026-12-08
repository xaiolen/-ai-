# -*- coding: utf-8 -*-
"""日志目录可重定向：跑测试不能往真实日志里塞假错误。"""
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from xiaoying import app_log


class LogRedirectTests(unittest.TestCase):
    def setUp(self):
        self._env = os.environ.get("XIAOYING_LOG_DIR")
        self.tmp = tempfile.mkdtemp(prefix="xy_log_")
        os.environ["XIAOYING_LOG_DIR"] = self.tmp
        app_log.reset()

    def tearDown(self):
        if self._env is None:
            os.environ.pop("XIAOYING_LOG_DIR", None)
        else:
            os.environ["XIAOYING_LOG_DIR"] = self._env
        app_log.reset()
        shutil.rmtree(self.tmp, ignore_errors=True)
        shutil.rmtree(getattr(self, "_other", ""), ignore_errors=True)

    def _flush(self):
        for handler in app_log._ensure_logger().handlers:
            try:
                handler.flush()
            except Exception:
                pass

    def test_writes_into_env_dir(self):
        app_log.warn("unit-test", "只写临时目录")
        self._flush()
        files = list(Path(self.tmp).glob("app_*.log"))
        self.assertTrue(files, "应该在 XIAOYING_LOG_DIR 下生成日志")
        self.assertIn("只写临时目录", files[0].read_text(encoding="utf-8"))

    def test_log_dir_reports_env_path(self):
        self.assertEqual(Path(app_log.log_dir()), Path(self.tmp))

    def test_switch_dir_rebuilds_handler(self):
        app_log.info("unit-test", "第一处")
        self._flush()
        self._other = tempfile.mkdtemp(prefix="xy_log2_")
        other = self._other
        os.environ["XIAOYING_LOG_DIR"] = other
        app_log.info("unit-test", "第二处")
        self._flush()
        self.assertTrue(list(Path(other).glob("app_*.log")), "换目录后应写到新目录")

    def test_other_handlers_are_not_wiped(self):
        import logging
        extra = logging.NullHandler()
        lg = logging.getLogger("xiaoying")
        lg.addHandler(extra)
        try:
            app_log.info("unit-test", "别摘别人的 handler")
            self.assertIn(extra, lg.handlers)
        finally:
            lg.removeHandler(extra)

    def test_reset_allows_rebuild(self):
        app_log.info("unit-test", "随便")
        app_log.reset()
        self.assertIsNone(app_log._logger)


if __name__ == "__main__":
    unittest.main()