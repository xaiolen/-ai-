# -*- coding: utf-8 -*-
"""v3 自测：不依赖真实 GPU/模型，用假目标与假引擎验证闭环。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from xiaoying import gpu, local_runtime, perf
from xiaoying.config import load_config
from xiaoying.minimind import MiniMindPlanner, heuristic_action
from xiaoying.autopilot import Autopilot, WindowEngine
from xiaoying.action_protocol import execute as execute_action
from xiaoying.vision import _norm_rapid
from xiaoying.screen import Shot


class FakeLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0
        self.ready = True

    def vision(self, image, prompt, system=None, max_tokens=700, task="vision"):
        self.calls += 1
        if self.responses:
            r = self.responses.pop(0)
            if isinstance(r, str):
                return r
            return json.dumps(r, ensure_ascii=False)
        return json.dumps({"action": "done", "result": "fallback done"}, ensure_ascii=False)


class FakeEngine:
    def __init__(self):
        self.clicks = []
        self.texts = [{"text": "确定", "x": 20, "y": 30}]

    def get_all_screen_texts(self, image=None):
        return list(self.texts)

    def click_xy(self, x, y):
        self.clicks.append((x, y))
        return {"status": "success", "method": "fake", "pos": [x, y]}

    def smart_click_text(self, *_a, **_k):
        return {"status": "failed", "reason": "fake"}

    def input_text(self, text, press_enter=False):
        return {"status": "success", "method": "fake"}

    def hotkey(self, keys):
        return {"status": "success"}

    def press(self, key):
        return {"status": "success"}

    def scroll(self, amount):
        return {"status": "success"}


class FakeTarget:
    def __init__(self, img=None):
        self.img = img or Image.new("RGB", (100, 100), "white")
        self.mode = "host"

    def info(self):
        return {"mode": self.mode, "title": "fake", "rect": [100, 200, 400, 300]}

    def activate(self):
        return True

    def capture(self):
        return Shot(self.img.copy(), 100, 200, self.img.width, self.img.height)


class TestMiniMind(unittest.TestCase):
    def test_click_target_from_goal(self):
        p = MiniMindPlanner({"minimind": {"enabled": False}})
        a = p.decide("点击搜索按钮", ["筛选", "搜索", "价格"])
        self.assertEqual(a["action"], "click")
        self.assertEqual(a["target_text"], "搜索")

    def test_type_text_from_goal(self):
        p = MiniMindPlanner({"minimind": {"enabled": False}})
        a = p.decide("在搜索框输入汽车手机支架", ["搜索框", "搜索"])
        self.assertEqual(a["action"], "type")
        self.assertEqual(a["text"], "汽车手机支架")

    def test_irreversible_asks(self):
        a = heuristic_action("提交订单", ["提交订单", "支付"])
        self.assertEqual(a["action"], "ask")

    def test_config_has_minimind(self):
        cfg = load_config()
        self.assertIn("minimind", cfg)
        self.assertIn("model", cfg["minimind"])

    def test_missing_target_asks_instead_of_first_item(self):
        p = MiniMindPlanner({"minimind": {"enabled": False}})
        a = p.decide("点击一个不存在的按钮", ["首页", "设置", "消息"])
        self.assertEqual(a["action"], "ask")
        self.assertNotIn("target_text", a)

    def test_first_product_is_clickable(self):
        p = MiniMindPlanner({"minimind": {"enabled": False}})
        a = p.decide("点击第一个商品", ["商品B ¥49.9", "商品C ¥59.9", "商品A ¥39.9"])
        self.assertEqual(a["action"], "click")
        self.assertIn("商品B", a["target_text"])

    def test_explicit_type_precedes_model_collapse(self):
        p = MiniMindPlanner({"minimind": {"enabled": False}})
        a = p.decide("在搜索框输入汽车手机支架", ["搜索框", "首页"])
        self.assertEqual(a["action"], "type")
        self.assertEqual(a["text"], "汽车手机支架")

class TestGPU(unittest.TestCase):
    def test_5060_recommends_b8(self):
        with patch.object(gpu, "nvidia_smi", return_value="nvidia-smi"), \
             patch.object(gpu, "_run", return_value="0, NVIDIA GeForce RTX 5060, 8151, 610.88, 12.0"):
            r = gpu.recommend()
        self.assertEqual(r["profile"], "B8")
        self.assertEqual(r["gpu"]["memory_mb"], 8151)
        self.assertIn("单模型", " ".join(r["warnings"]))

    def test_24g_recommends_b24(self):
        with patch.object(gpu, "nvidia_smi", return_value="nvidia-smi"), \
             patch.object(gpu, "_run", return_value="0, NVIDIA GeForce RTX 5090, 32760, 1, 12.0"):
            r = gpu.recommend()
        self.assertEqual(r["profile"], "B24")

    def test_no_gpu_falls_back_a(self):
        with patch.object(gpu, "nvidia_smi", return_value=None):
            r = gpu.recommend()
        self.assertEqual(r["profile"], "A")


class TestProfiles(unittest.TestCase):
    def test_b8_profile_materialized(self):
        cfg = {"model_profiles": {}}
        local_runtime.apply_profile(cfg, "B8")
        self.assertEqual(cfg["active_profile"], "B8")
        self.assertEqual(cfg["llm"]["endpoints"]["ground"]["model"], "qwen2.5vl:7b")
        self.assertEqual(cfg["llm"]["endpoints"]["vision"]["base_url"], "http://127.0.0.1:11434/v1")

    def test_b8_fallback_name(self):
        cfg = {"model_profiles": {}}
        local_runtime.apply_profile(cfg, "B8", model="qwen2.5vl:3b")
        self.assertEqual(cfg["llm"]["model"], "qwen2.5vl:3b")


class TestPerf(unittest.TestCase):
    def _cfg(self):
        return {"runtime": {"low_spec": "auto", "screenshot_max_width": 1280,
                            "max_agent_steps": 12, "action_delay": 0.35},
                "ocr": {"rapidocr": {"max_side": 1600}},
                "llm": {"max_image_width": 1280},
                "autopilot": {"max_steps": 20}}

    def test_low_spec_downsamples(self):
        with patch.object(perf, "detect", return_value={"cpu": 4, "ram_gb": 16,
                                                        "gpu": None, "low_spec": True}):
            cfg = self._cfg()
            info = perf.apply(cfg)
        self.assertTrue(info["applied"])
        self.assertEqual(cfg["runtime"]["screenshot_max_width"], 1024)
        self.assertEqual(cfg["llm"]["max_image_width"], 1024)
        self.assertGreaterEqual(cfg["runtime"]["action_delay"], 0.5)

    def test_gpu_machine_not_downsized(self):
        with patch.object(perf, "detect", return_value={"cpu": 12, "ram_gb": 32,
                                                        "gpu": {"name": "RTX 5060"}, "low_spec": False}):
            cfg = self._cfg()
            info = perf.apply(cfg)
        self.assertFalse(info["applied"])
        self.assertEqual(cfg["runtime"]["screenshot_max_width"], 1280)


class TestActionProtocol(unittest.TestCase):
    def test_type_does_not_paste_when_field_missing(self):
        class E(FakeEngine):
            pass
        a = {"action": "type", "params": {"target_text": "不存在的输入框", "text": "hello"}}
        r = execute_action(a, E(), Shot(Image.new("RGB", (100, 100)), 0, 0, 100, 100))
        self.assertEqual(r["status"], "failed")
        self.assertIn("输入框未定位", r["reason"])

    def test_sensitive_ask_then_allow(self):
        class E(FakeEngine):
            def smart_click_text(self, *_a, **_k):
                return {"status": "success", "method": "fake", "pos": [10, 10]}
        a = {"action": "click", "params": {"target_text": "删除"}}
        r = execute_action(a, E(), None)
        self.assertEqual(r["status"], "ask")
        r = execute_action(a, E(), None, allow_sensitive=True)
        self.assertEqual(r["status"], "success")

    def test_rapidocr_scale_maps_back_to_original(self):
        rows = [[[[0, 0], [100, 0], [100, 50], [0, 50]], "搜索", 0.9]]
        words = _norm_rapid(rows, scale=0.5)
        self.assertEqual(words[0].left, 0)
        self.assertEqual(words[0].width, 200)
        self.assertEqual(words[0].height, 100)


class TestAutopilot(unittest.TestCase):
    def test_click_then_done(self):
        llm = FakeLLM([
            {"thought": "点确定", "action": "click", "x": 500, "y": 500},
            {"thought": "完成", "action": "done", "result": "已点确定"},
        ])
        engine = FakeEngine()
        with tempfile.TemporaryDirectory() as d:
            ap = Autopilot({}, llm, engine=engine, target=FakeTarget(), root=d)
            r = ap.run("点确定", max_steps=3)
        self.assertTrue(r["ok"])
        self.assertEqual(r["status"], "ok")
        self.assertEqual(engine.clicks, [(150, 250)])
        self.assertIn("已点确定", r["message"])

    def test_sensitive_action_asks(self):
        llm = FakeLLM([{"thought": "删除", "action": "click", "target_text": "删除"}])
        engine = FakeEngine()
        with tempfile.TemporaryDirectory() as d:
            ap = Autopilot({}, llm, engine=engine, target=FakeTarget(), root=d)
            r = ap.run("删除文件", max_steps=3)
        self.assertEqual(r["status"], "ask")
        self.assertTrue(r["need_confirm"])

    def test_invalid_json_three_times(self):
        llm = FakeLLM(["not json", "still not json", "nope"])
        engine = FakeEngine()
        with tempfile.TemporaryDirectory() as d:
            ap = Autopilot({}, llm, engine=engine, target=FakeTarget(), root=d)
            r = ap.run("做点什么", max_steps=4)
        self.assertEqual(r["status"], "error")

    def test_window_engine_offsets_ocr(self):
        base = FakeEngine()
        target = FakeTarget()
        we = WindowEngine(base, target)
        items = we.get_all_screen_texts()
        self.assertEqual(items[0]["x"], 120)  # 20 + 100
        self.assertEqual(items[0]["y"], 230)  # 30 + 200
        r = we.smart_click_text("确定")
        self.assertEqual(r["status"], "success")
        self.assertEqual(base.clicks[-1], (120, 230))

    def test_stop_event(self):
        llm = FakeLLM([{"action": "click", "x": 1, "y": 1}])
        engine = FakeEngine()
        with tempfile.TemporaryDirectory() as d:
            ap = Autopilot({}, llm, engine=engine, target=FakeTarget(), root=d)
            ap.stop()
            r = ap.run("停", max_steps=3)
        self.assertEqual(r["status"], "stopped")


if __name__ == "__main__":
    unittest.main(verbosity=2)
