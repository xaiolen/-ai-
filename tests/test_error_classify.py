# -*- coding: utf-8 -*-
"""异常归类：额度/套餐类要单独识别，且属于不该自动重试的致命原因。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import error_classify, retry_policy  # noqa: E402


class TestQuotaClassify(unittest.TestCase):
    def test_quota_recognized(self):
        for text in ("额度不足", "今日次数用完", "余额不足", "配额耗尽", "会员专享内容"):
            res = error_classify.classify(text)
            self.assertEqual(res["category"], "quota", text)
            self.assertTrue(res["label"])

    def test_quota_is_fatal(self):
        self.assertTrue(retry_policy.is_fatal_reason("额度不足"))
        self.assertFalse(retry_policy.should_retry(1, "套餐到期", {}))

    def test_other_categories_still_hit(self):
        self.assertEqual(error_classify.classify("401 未授权")["category"], "unauthorized")
        self.assertEqual(error_classify.classify("滑块验证")["category"], "captcha")
        self.assertEqual(error_classify.classify("操作频繁")["category"], "rate_limit")
        self.assertEqual(error_classify.classify("超时断网")["category"], "network")

    def test_garbage_input(self):
        for bad in (None, 0, "", [], {}):
            res = error_classify.classify(bad)
            self.assertIn("category", res)
            self.assertTrue(res["label"])


if __name__ == "__main__":
    unittest.main()
