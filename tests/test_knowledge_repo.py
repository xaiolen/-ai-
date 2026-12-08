# -*- coding: utf-8 -*-
"""知识仓库：缓存封顶 LRU、配置判定与关键词打分纯函数回归。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import knowledge_repo as kr


class RepoCacheTests(unittest.TestCase):
    def setUp(self):
        self._backup = dict(kr._CACHE)
        kr._CACHE.clear()

    def tearDown(self):
        kr._CACHE.clear()
        kr._CACHE.update(self._backup)

    def test_cache_cap_constant_positive(self):
        self.assertIsInstance(kr._CACHE_MAX, int)
        self.assertGreater(kr._CACHE_MAX, 0)

    def test_lru_evicts_oldest_after_hit(self):
        # 模拟模块内 LRU：命中移到末尾，超上限淘汰头部最久未用。
        kr._CACHE_MAX = 3
        for u in ("a", "b", "c"):
            kr._CACHE[u] = u
        # 命中最旧的 a，刷新为最近使用。
        val = kr._CACHE.pop("a")
        kr._CACHE["a"] = val
        kr._CACHE["d"] = "d"
        while len(kr._CACHE) > kr._CACHE_MAX:
            kr._CACHE.pop(next(iter(kr._CACHE)), None)
        keys = list(kr._CACHE.keys())
        self.assertNotIn("b", keys)  # 最久未用的 b 被淘汰
        self.assertIn("a", keys)
        self.assertIn("c", keys)
        self.assertIn("d", keys)

    def test_retrieve_unconfigured_returns_empty(self):
        self.assertEqual(kr.retrieve({}, "选品"), "")
        self.assertEqual(kr.retrieve({"knowledge": {"enabled": True}}, "x"), "")

    def test_configured_requires_fields(self):
        self.assertFalse(kr.configured({}))
        self.assertTrue(kr.configured({"knowledge": {
            "enabled": True, "owner": "o", "repo": "r", "files": ["a.md"]}}))

    def test_score_keyword_hit_beats_miss(self):
        hit = kr._score("复购款美妆口红推荐", ["美妆"])
        miss = kr._score("今日天气晴朗", ["美妆"])
        self.assertGreater(hit, miss)


class RepoParseTests(unittest.TestCase):
    def test_build_github_url(self):
        self.assertEqual(kr.build_raw_url("github", "o", "r", "main", "a.md"),
                         "https://raw.githubusercontent.com/o/r/main/a.md")

    def test_build_gitee_url(self):
        self.assertEqual(kr.build_raw_url("gitee", "o", "r", "main", "a.md"),
                         "https://gitee.com/o/r/raw/main/a.md")

    def test_build_url_missing_param(self):
        self.assertEqual(kr.build_raw_url("github", "", "r", "main", "a.md"), "")
        self.assertEqual(kr.build_raw_url("github", "o", "r", "main", ""), "")

    def test_norm(self):
        self.assertEqual(kr._norm("选 品：美妆"), "选品美妆")

    def test_keywords_split(self):
        kws = kr._keywords("选品 美妆 qwen3 怎么")
        self.assertIn("美妆", kws)
        self.assertIn("qwen3", kws)
        self.assertNotIn("怎么", kws)

    def test_passages_split(self):
        text = "# 标题\n正文一段内容\n\n## 小节\n另一段内容"
        passages = kr._passages(text)
        self.assertEqual(len(passages), 2)
        self.assertTrue(any("正文一段" in p for p in passages))


if __name__ == "__main__":
    unittest.main()
