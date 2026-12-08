# -*- coding: utf-8 -*-
"""失败现场快照：meta 要带上异常归类，便于事后按状态分组；截图失败不阻断。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import failure_capture  # noqa: E402


class TestCaptureFailure(unittest.TestCase):
    def test_meta_carries_error_class(self):
        out = failure_capture.capture_failure("t-run", 1, None, "额度不足", {"k": "v"})
        try:
            meta = json.loads(Path(out["meta"]).read_text(encoding="utf-8"))
            self.assertEqual(meta["error_class"]["category"], "quota")
            self.assertTrue(meta["error_class"]["label"])
            self.assertEqual(meta["run_id"], "t-run")
        finally:
            Path(out["meta"]).unlink(missing_ok=True)
            if out.get("path"):
                Path(out["path"]).unlink(missing_ok=True)

    def test_garbage_message_still_writes_meta(self):
        out = failure_capture.capture_failure("t-run", 2, None, None, None)
        try:
            meta = json.loads(Path(out["meta"]).read_text(encoding="utf-8"))
            self.assertIn("error_class", meta)
        finally:
            Path(out["meta"]).unlink(missing_ok=True)
            if out.get("path"):
                Path(out["path"]).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
