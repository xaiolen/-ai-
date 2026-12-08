# -*- coding: utf-8 -*-
"""体检报告：坏要说坏，好要说好，没数据不能说坏。"""
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from xiaoying import doctor


def _make_db(path: Path, ok: bool = True) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE t (a INTEGER)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    conn.close()
    if not ok:
        # 把文件头写坏，模拟磁盘损坏/断电写坏
        data = bytearray(path.read_bytes())
        for i in range(min(100, len(data))):
            data[i] = 0
        path.write_bytes(bytes(data))


class DatabaseCheckTests(unittest.TestCase):
    def setUp(self):
        self._dirs = []

    def tearDown(self):
        for d in self._dirs:
            shutil.rmtree(d, ignore_errors=True)

    def test_missing_db_is_not_a_failure(self):
        d = Path(tempfile.mkdtemp()); self._dirs.append(d)
        tmp = d / "nope.db"
        item = doctor.check_databases([tmp])
        self.assertEqual(item["级别"], "ok")
        self.assertIn("首次运行", item["说明"])

    def test_good_db_passes(self):
        d = Path(tempfile.mkdtemp()); self._dirs.append(d)
        tmp = d / "good.db"
        _make_db(tmp)
        self.assertEqual(doctor.check_databases([tmp])["级别"], "ok")

    def test_corrupt_db_fails_with_advice(self):
        d = Path(tempfile.mkdtemp()); self._dirs.append(d)
        tmp = d / "bad.db"
        _make_db(tmp, ok=False)
        item = doctor.check_databases([tmp])
        self.assertEqual(item["级别"], "fail")
        self.assertIn("备份", item["建议"])


class LogScanTests(unittest.TestCase):
    def setUp(self):
        self._dirs = []

    def tearDown(self):
        for d in self._dirs:
            shutil.rmtree(d, ignore_errors=True)

    def _dir(self, lines):
        tmp = Path(tempfile.mkdtemp()); self._dirs.append(tmp)
        (tmp / "app_20991231.log").write_text("\n".join(lines), encoding="utf-8")
        return tmp

    def test_counts_errors_and_warns(self):
        tmp = self._dir([
            "10:00:00 [INFO] 正常",
            "10:00:01 [ERROR] [fastmoss] 登录失效",
            "10:00:02 [ERROR] [fastmoss] 登录失效",
            "10:00:03 [WARN] 慢",
        ])
        item = doctor.scan_logs(1, tmp)
        self.assertEqual(item["错误"], 2)
        self.assertEqual(item["警告"], 1)
        self.assertEqual(item["聚类"][0]["n"], 2)
        self.assertEqual(item["级别"], "warn")

    def test_clean_logs_are_ok(self):
        tmp = self._dir(["10:00:00 [INFO] 一切正常"])
        self.assertEqual(doctor.scan_logs(1, tmp)["级别"], "ok")

    def test_missing_dir_is_ok(self):
        d = Path(tempfile.mkdtemp()); self._dirs.append(d)
        item = doctor.scan_logs(1, d / "nope")
        self.assertEqual(item["级别"], "ok")


class VersionTests(unittest.TestCase):
    def setUp(self):
        self._dirs = []

    def tearDown(self):
        for d in self._dirs:
            shutil.rmtree(d, ignore_errors=True)

    def _root(self, init_ver, proj_ver):
        tmp = Path(tempfile.mkdtemp()); self._dirs.append(tmp)
        (tmp / "xiaoying").mkdir()
        (tmp / "xiaoying" / "__init__.py").write_text(
            '__version__ = "%s"\n' % init_ver, encoding="utf-8")
        (tmp / "pyproject.toml").write_text(
            '[project]\nversion = "%s"\n' % proj_ver, encoding="utf-8")
        return tmp

    def test_match_is_ok(self):
        self.assertEqual(doctor.check_version(self._root("1.2.3", "1.2.3"))["级别"], "ok")

    def test_mismatch_fails(self):
        item = doctor.check_version(self._root("1.2.3", "1.2.4"))
        self.assertEqual(item["级别"], "fail")
        self.assertIn("不一致", item["说明"])

    def test_unreadable_is_warn(self):
        d = Path(tempfile.mkdtemp()); self._dirs.append(d)
        self.assertEqual(doctor.check_version(d)["级别"], "warn")


class VerdictTests(unittest.TestCase):
    def test_render_lists_every_item(self):
        result = {"verdict": "warn", "失败": 0, "警告": 1, "时间": "2026-12-08 10:00",
                  "items": [{"key": "db", "标题": "数据库完整性", "级别": "ok",
                             "说明": "1 个库完好", "建议": ""},
                            {"key": "log", "标题": "运行日志", "级别": "warn",
                             "说明": "错误 1 条", "建议": "看看聚类",
                             "聚类": [{"where": "fastmoss", "n": 3, "msg": "登录失效"}]}]}
        text = doctor.render(result)
        self.assertIn("有需要注意的地方", text)
        self.assertIn("数据库完整性", text)
        self.assertIn("×3", text)
        self.assertIn("只读不改", text)

    def test_run_never_raises_and_has_verdict(self):
        result = doctor.run(1)
        self.assertIn(result["verdict"], ("ok", "warn", "fail"))
        self.assertTrue(result["items"])


if __name__ == "__main__":
    unittest.main()