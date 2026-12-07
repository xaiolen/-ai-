# -*- coding: utf-8 -*-
"""日志落盘与全局异常钩子：崩了要能在文件里看到栈，而不是只在界面闪一下。"""
import logging
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import logsetup  # noqa: E402


class TestLogSetup(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="xy_log_")
        self._env_backup = os.environ.get("XIAOYING_LOG_DIR")
        os.environ["XIAOYING_LOG_DIR"] = self._tmp.name
        # 每个用例都当成「首次安装」来测
        logsetup._configured = False
        logsetup._LOG_PATH = None
        self._handlers_backup = list(logging.getLogger("xiaoying").handlers)

    def tearDown(self):
        log = logging.getLogger("xiaoying")
        for h in list(log.handlers):
            if h not in self._handlers_backup:
                try:
                    h.close()
                except Exception:
                    pass
                log.removeHandler(h)
        if self._env_backup is None:
            os.environ.pop("XIAOYING_LOG_DIR", None)
        else:
            os.environ["XIAOYING_LOG_DIR"] = self._env_backup
        logsetup._configured = False
        logsetup._LOG_PATH = None
        self._tmp.cleanup()

    def test_writes_to_file(self):
        path = logsetup.setup()
        logsetup.get_logger("test").info("落盘测试消息 %s", 12345)
        for h in logging.getLogger("xiaoying").handlers:
            try:
                h.flush()
            except Exception:
                pass
        text = Path(path).read_text(encoding="utf-8")
        self.assertIn("落盘测试消息 12345", text)

    def test_setup_is_idempotent(self):
        a = logsetup.setup()
        n = len(logging.getLogger("xiaoying").handlers)
        b = logsetup.setup()
        self.assertEqual(a, b)
        self.assertEqual(n, len(logging.getLogger("xiaoying").handlers), "重复 setup 不应重复挂 handler")

    def test_thread_hook_records_traceback(self):
        path = logsetup.setup()
        args = type("Args", (), {})()
        args.thread = threading.current_thread()
        try:
            raise RuntimeError("子线程炸了")
        except RuntimeError:
            args.exc_type, args.exc_value, args.exc_traceback = sys.exc_info()
        threading.excepthook(args)
        for h in logging.getLogger("xiaoying").handlers:
            try:
                h.flush()
            except Exception:
                pass
        text = Path(path).read_text(encoding="utf-8")
        self.assertIn("子线程炸了", text)
        self.assertIn("RuntimeError", text)

    def test_log_exception_helper(self):
        path = logsetup.setup()
        try:
            raise ValueError("手工记录")
        except ValueError as e:
            logsetup.log_exception("测试点", e)
        for h in logging.getLogger("xiaoying").handlers:
            try:
                h.flush()
            except Exception:
                pass
        self.assertIn("测试点", Path(path).read_text(encoding="utf-8"))

    def test_crash_snapshot_written(self):
        """崩了要留一份自包含快照，客户机不用再手动跑 diag_pack。"""
        logsetup.setup()
        try:
            raise KeyError("缺字段")
        except KeyError:
            t, v, tb = sys.exc_info()
            path = logsetup.write_crash(t, v, tb, "worker-1")
        self.assertTrue(path, "应写出崩溃快照")
        text = Path(path).read_text(encoding="utf-8")
        self.assertIn("KeyError", text)
        self.assertIn("缺字段", text)
        self.assertIn("版本", text)
        self.assertIn("worker-1", text)

    def test_crash_snapshot_keeps_only_ten(self):
        logsetup.setup()
        d = logsetup.crash_dir()
        for i in range(13):
            (d / f"crash-2020010{i}-000000.txt").write_text("old", "utf-8")
        try:
            raise RuntimeError("触发清理")
        except RuntimeError:
            t, v, tb = sys.exc_info()
            logsetup.write_crash(t, v, tb)
        left = sorted(d.glob("crash-*.txt"))
        self.assertLessEqual(len(left), 10, "崩溃快照只留最近 10 份")

    def test_crash_snapshot_can_be_disabled(self):
        logsetup.setup()
        os.environ["XIAOYING_CRASH_SNAPSHOT"] = "0"
        try:
            try:
                raise RuntimeError("不该落盘")
            except RuntimeError:
                t, v, tb = sys.exc_info()
                self.assertEqual(logsetup.write_crash(t, v, tb), "")
        finally:
            os.environ.pop("XIAOYING_CRASH_SNAPSHOT", None)


if __name__ == "__main__":
    unittest.main()