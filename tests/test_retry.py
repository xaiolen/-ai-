# -*- coding: utf-8 -*-
"""统一退避重试：等多久、重几次、失败怎么报，都要可预测。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import retry, retry_policy  # noqa: E402


class TestBackoff(unittest.TestCase):
    def test_grows_and_caps(self):
        d1 = retry.backoff_delay(1, base=1.0, factor=2.0, cap=5.0, jitter=0)
        d2 = retry.backoff_delay(2, base=1.0, factor=2.0, cap=5.0, jitter=0)
        d5 = retry.backoff_delay(5, base=1.0, factor=2.0, cap=5.0, jitter=0)
        self.assertAlmostEqual(d1, 1.0)
        self.assertAlmostEqual(d2, 2.0)
        self.assertLessEqual(d5, 5.0)

    def test_jitter_is_bounded(self):
        for _ in range(50):
            d = retry.backoff_delay(2, base=1.0, factor=2.0, cap=8.0, jitter=0.2)
            self.assertGreaterEqual(d, 2.0)
            self.assertLessEqual(d, 2.4 + 0.001)


class TestCallWithRetry(unittest.TestCase):
    def test_succeeds_after_failures(self):
        calls = {"n": 0}
        waited = []

        def flaky():
            calls["n"] += 1
            if calls["n"] < 3:
                raise TimeoutError("还没好")
            return "ok"

        ok, value, reason = retry.call_with_retry(
            flaky, tries=3, base=0.01, jitter=0, sleep=waited.append)
        self.assertTrue(ok)
        self.assertEqual(value, "ok")
        self.assertEqual(calls["n"], 3)
        self.assertEqual(len(waited), 2, "两次失败之间各等一次")

    def test_gives_up_with_reason(self):
        def always_fail():
            raise ConnectionError("断网")

        ok, value, reason = retry.call_with_retry(
            always_fail, tries=2, base=0.01, jitter=0, sleep=lambda s: None)
        self.assertFalse(ok)
        self.assertIn("ConnectionError", reason)

    def test_none_and_false_are_failures(self):
        ok, _v, reason = retry.call_with_retry(
            lambda: None, tries=2, base=0.01, jitter=0, sleep=lambda s: None)
        self.assertFalse(ok)
        self.assertIn("返回空", reason)

    def test_on_retry_hook_called(self):
        seen = []

        def boom():
            raise ValueError("x")

        retry.call_with_retry(boom, tries=3, base=0.01, jitter=0, sleep=lambda s: None,
                              on_retry=lambda attempt, exc, delay: seen.append(attempt))
        self.assertEqual(seen, [1, 2])

    def test_single_try_never_sleeps(self):
        waited = []
        retry.call_with_retry(lambda: None, tries=1, sleep=waited.append)
        self.assertEqual(waited, [])


class TestRetryPolicyGuards(unittest.TestCase):
    def test_should_retry_non_dict_policy(self):
        for bad in (None, 1, "x", [], 3.5):
            self.assertFalse(retry_policy.should_retry(3, "e", bad))

    def test_fatal_reason_never_retries(self):
        self.assertFalse(retry_policy.should_retry(1, "401 未授权", {}))


if __name__ == "__main__":
    unittest.main()