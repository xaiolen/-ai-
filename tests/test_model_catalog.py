# -*- coding: utf-8 -*-
"""模型目录：合法目录名、本地标签提取、下载脚本生成；纯本地不写盘。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import model_catalog as cat  # noqa: E402


class TestFolderName(unittest.TestCase):
    def test_illegal_chars_replaced(self):
        self.assertEqual(cat.folder_name("qwen2.5vl:3b"), "qwen2.5vl·3b")
        self.assertEqual(cat.folder_name("a/b?c"), "a·b·c")

    def test_empty_fallback(self):
        self.assertEqual(cat.folder_name(""), "未命名档位")
        self.assertEqual(cat.folder_name("   "), "未命名档位")


class TestLocalTags(unittest.TestCase):
    def test_local_endpoints_collected(self):
        prof = {
            "base_url": "http://127.0.0.1:11434",
            "endpoints": {"ground": {"model": "qwen:3b"}, "vision": {"model": "qwen:3b"}},
        }
        self.assertEqual(cat._local_tags(prof), ["qwen:3b"])

    def test_remote_base_url_skipped(self):
        prof = {"base_url": "https://api.example.com", "model": "qwen:3b"}
        self.assertEqual(cat._local_tags(prof), [])

    def test_tag_without_colon_skipped(self):
        prof = {"base_url": "localhost:11434", "model": "plainname"}
        self.assertEqual(cat._local_tags(prof), [])


class TestBatScript(unittest.TestCase):
    def test_contains_pull(self):
        out = cat._bat(["qwen:3b"])
        self.assertIn("pull qwen:3b", out)
        self.assertIn("OLLAMA_MODELS", out)


if __name__ == "__main__":
    unittest.main()
