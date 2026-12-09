# -*- coding: utf-8 -*-
"""结果表灌行 / 利润估算 / 进度节流 —— 三个曾经出过真事故的点。"""
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import selection_data  # noqa: E402


class FakeTree:
    def __init__(self):
        self.rows = []

    def insert(self, parent, where, values=None, tags=None):
        self.rows.append(values)
        return f"I{len(self.rows)}"

    def item(self, iid, **kw):
        return None


def make_workbench():
    """不建真窗口，只把 _insert_values 需要的东西塞齐。"""
    import xiaoying.selection_ui as ui

    cls = None
    for name in dir(ui):
        obj = getattr(ui, name)
        if isinstance(obj, type) and "_insert_values" in obj.__dict__:
            cls = obj
            break
    if cls is None:  # pragma: no cover - 结构变了才走到
        raise RuntimeError("找不到持有 _insert_values 的类")
    obj = object.__new__(cls)
    obj.tree = FakeTree()
    obj._row_data = {}
    obj._thumb_placeholder = None
    obj._fit_px = lambda text, role="": str(text or "")
    obj._delta = lambda v: ""
    return obj


class TestInsertValues(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.wb = make_workbench()

    def test_percent_commission_does_not_raise(self):
        """佣金写成 "12%" 曾让 float() 抛错 → 整表 0 行且无提示。"""
        row = {"排名": 1, "标题": "t", "佣金比例": "12%", "售价下限": "39.9",
               "售价上限": "49.9", "币种": "RM"}
        iid = self.wb._insert_values(row)
        self.assertTrue(iid)

    def test_thousand_separator_price(self):
        self.wb._insert_values({"排名": 2, "标题": "t", "售价下限": "1,299", "币种": "RM"})

    def test_all_empty_row(self):
        self.wb._insert_values({"排名": 3, "标题": "t", "佣金比例": "", "售价下限": None})

    def test_commission_text(self):
        self.wb._insert_values({"排名": 4, "标题": "t", "佣金比例": "8%"})
        values = self.wb.tree.rows[-1]
        self.assertIn("8%", values)


class TestEstimateProfit(unittest.TestCase):
    def test_missing_price(self):
        out = selection_data.estimate_profit({"售价下限": 0})
        self.assertFalse(out["可估算"])
        self.assertEqual(out["估算净利率"], "")

    def test_1688_cost_uses_fx(self):
        row = {"售价下限": 39.9, "佣金比例": 10, "1688采购价": 12.0,
               "国家/地区": "马来西亚"}
        cheap = selection_data.estimate_profit(row, {"fx_cny_per_local": 1.60, "enabled": True})
        dear = selection_data.estimate_profit(row, {"fx_cny_per_local": 2.00, "enabled": True})
        self.assertIn("1688", cheap["利润口径"])
        # 本币更贵（1 本币换更多 CNY）→ 同样的人民币采购价折成本币更少 → 利润更高
        self.assertGreater(dear["估算净利率"], cheap["估算净利率"])

    def test_no_fx_falls_back_to_assumption(self):
        row = {"售价下限": 39.9, "佣金比例": 10, "1688采购价": 12.0, "国家/地区": "火星"}
        out = selection_data.estimate_profit(row, {"fx_cny_per_local": 0})
        self.assertNotIn("1688", out["利润口径"], "缺汇率时不能假装用了真实采购价")

    def test_margin_is_ratio(self):
        out = selection_data.estimate_profit({"售价下限": 100, "佣金比例": 5})
        self.assertLessEqual(abs(out["估算净利率"]), 1.0)


class TestProgressThrottle(unittest.TestCase):
    def test_throttled(self):
        from xiaoying import selection_pipeline as sp

        p = object.__new__(sp.SelectionPipeline)
        p._last_progress_ts = 0.0
        self.assertTrue(p._progress_due(), "第一次应放行")
        self.assertFalse(p._progress_due(), "紧接着第二次应被节流")
        time.sleep(0.13)
        self.assertTrue(p._progress_due(), "过了 0.12 秒应再次放行")


class TestProfitSig(unittest.TestCase):
    def test_sig_ignores_output_fields(self):
        from xiaoying import selection_pipeline as sp

        p = object.__new__(sp.SelectionPipeline)
        a = {"售价下限": 30, "近7天销量": 100}
        b = dict(a, AI分=55, 估算净利率=0.2, 更新状态="新增")
        self.assertEqual(p._profit_sig(a), p._profit_sig(b),
                         "AI 分/利润这类派生字段不应进入签名，否则永远算两遍")
        c = dict(a, 近7天销量=999)
        self.assertNotEqual(p._profit_sig(a), p._profit_sig(c))


class TestCfgValidation(unittest.TestCase):
    def _p(self, cfg):
        from xiaoying import selection_pipeline as sp

        p = object.__new__(sp.SelectionPipeline)
        p.cfg = cfg
        return p

    def test_plain_int(self):
        self.assertEqual(self._p({"start_rank": 12})._int_cfg("start_rank", 1, 1, 500), 12)

    def test_text_with_number(self):
        self.assertEqual(self._p({"start_rank": "第3页"})._int_cfg("start_rank", 1, 1, 500), 3)

    def test_empty_uses_default(self):
        self.assertEqual(self._p({"start_rank": "  "})._int_cfg("start_rank", 7, 1, 500), 7)

    def test_out_of_range_raises_chinese(self):
        with self.assertRaises(ValueError) as ctx:
            self._p({"start_rank": 900})._int_cfg("start_rank", 1, 1, 500)
        self.assertIn("1~500", str(ctx.exception))

    def test_garbage_raises_chinese(self):
        with self.assertRaises(ValueError) as ctx:
            self._p({"start_rank": "随便"})._int_cfg("start_rank", 1, 1, 500)
        self.assertIn("应填整数", str(ctx.exception))


class TestEta(unittest.TestCase):
    def test_eta_after_three_rows(self):
        from xiaoying import selection_pipeline as sp

        logs = []
        p = object.__new__(sp.SelectionPipeline)
        p.emit = lambda e: logs.append(e.get("text", ""))
        p.platform = "fastmoss"
        p.run_id = "t"
        p.processed = 10
        p.stage_time = {"page": 2.0, "table": 1.0, "prefetch": 1.0,
                        "detail": 90.0, "row": 6.0, "gap": 0.0}
        p._log_eta(100)
        joined = " ".join(logs)
        self.assertIn("进度预估", joined)
        self.assertIn("均摊 10.0s", joined)

    def test_eta_silent_when_too_few(self):
        from xiaoying import selection_pipeline as sp

        logs = []
        p = object.__new__(sp.SelectionPipeline)
        p.emit = lambda e: logs.append(e.get("text", ""))
        p.platform = "fastmoss"
        p.run_id = "t"
        p.processed = 2
        p.stage_time = {"page": 0.0, "table": 0.0, "prefetch": 0.0,
                        "detail": 9.0, "row": 1.0, "gap": 0.0}
        p._log_eta(100)
        self.assertEqual(logs, [])


class TestAuditAndDecisions(unittest.TestCase):
    def _p(self, rows):
        from xiaoying import selection_pipeline as sp

        logs = []
        p = object.__new__(sp.SelectionPipeline)
        p.emit = lambda e: logs.append((e.get("level"), e.get("text", "")))
        p.platform = "fastmoss"
        p.run_id = "t"
        p.rows = rows
        p.decisions = []
        p.logs = logs
        return p

    def test_audit_counts_missing_fields(self):
        rows = [
            {"主图": "http://x/1.jpg", "佣金比例": 8, "近7天销量": 100,
             "商品链接": "http://p/1", "店铺": "店A"},
            {"主图": "", "佣金比例": 0, "近7天销量": 0, "商品链接": "", "店铺": ""},
        ]
        p = self._p(rows)
        p._audit_rows()
        text = p.logs[-1][1]
        self.assertIn("缺主图 1", text)
        self.assertIn("缺佣金 1", text)
        self.assertIn("缺链接 1", text)

    def test_audit_all_good_is_ok_level(self):
        rows = [{"主图": "a", "佣金比例": 8, "近7天销量": 9, "商品链接": "b", "店铺": "c"}]
        p = self._p(rows)
        p._audit_rows()
        self.assertEqual(p.logs[-1][0], "ok")

    def test_note_decision_collects(self):
        p = self._p([])
        p._note_decision("净利率", "低于下限", 37, "商品37", detail={"margin": 0.1})
        self.assertEqual(len(p.decisions), 1)
        self.assertEqual(p.decisions[0]["rank"], 37)
        self.assertEqual(p.decisions[0]["stage"], "净利率")
        self.assertEqual(p.decisions[0]["detail"]["margin"], 0.1)


class TestIncompleteNotice(unittest.TestCase):
    def test_summary_warns_when_incomplete(self):
        from xiaoying import selection_pipeline as sp

        logs = []
        p = object.__new__(sp.SelectionPipeline)
        p.emit = lambda e: logs.append(e.get("text", ""))
        p.platform = "fastmoss"
        p.run_id = "t"
        p.rows = [1, 2]
        p.produced = 2
        p.new_count = 2
        p.update_count = 0
        p.rejected_by_threshold = 0
        p.rejected_by_shop = 0
        p.dup_skipped = 0
        p.failed_rows = 0
        p.incomplete = "第 3 页翻页失败"
        p.stage_time = {"page": 1.0, "table": 1.0, "prefetch": 0.0,
                        "detail": 8.0, "row": 1.0, "gap": 0.0}
        p._log_run_summary()
        joined = " ".join(logs)
        self.assertIn("未采完", joined)
        self.assertIn("第 3 页翻页失败", joined)


class TestRunControls(unittest.TestCase):
    """空跑 / 总时长 / 详情等待 / 断点续采：四个开关都要能被配置真的拨动。"""

    def _bare(self, cfg=None):
        from xiaoying import selection_pipeline as sp

        p = object.__new__(sp.SelectionPipeline)
        p.cfg = cfg or {}
        p.platform = "fastmoss"
        p.run_id = "t"
        p.rows = []
        p.decisions = []
        p._seen = set()
        logs = []
        p.emit = lambda e: logs.append((e.get("level"), e.get("text", "")))
        p.log = lambda text, level="info": logs.append((level, text))
        p.logs = logs
        p.store = None
        p.store_error = False
        p._pending_commits = 0
        p.new_count = 0
        p.update_count = 0
        p.produced = 0
        p.profit_cfg = {}
        p.profit_enabled = False
        p.min_margin = 0
        p.min_commission = 0
        p.shop_profile = {}
        p.shop_strict = False
        p.rejected_by_threshold = 0
        p.rejected_by_shop = 0
        p.dup_skipped = 0
        p.failed_rows = 0
        p.resume_skip = 0
        p.resume_run_id = ""
        return p

    def test_bool_cfg_accepts_common_forms(self):
        p = self._bare({"dry_run": "on"})
        self.assertTrue(p._bool_cfg("dry_run"))
        p.cfg = {"dry_run": "false"}
        self.assertFalse(p._bool_cfg("dry_run"))
        p.cfg = {"dry_run": True}
        self.assertTrue(p._bool_cfg("dry_run"))
        p.cfg = {}
        self.assertFalse(p._bool_cfg("dry_run"))

    def test_int_cfg_ranges(self):
        p = self._bare({"max_seconds": "600", "detail_wait": 20})
        self.assertEqual(p._int_cfg("max_seconds", 0, 0, 86400), 600)
        self.assertEqual(p._int_cfg("detail_wait", 20, 5, 90), 20)
        p.cfg = {"detail_wait": 999}
        with self.assertRaises(ValueError):
            p._int_cfg("detail_wait", 20, 5, 90)

    def test_dry_run_does_not_touch_store(self):
        p = self._bare()
        p.dry_run = True
        row = {"排名": 1, "标题": "测试品", "售价": "29.9", "佣金比例": 8}
        p._add_row(row)
        self.assertIsNone(p.store, "空跑不能建库连接")
        self.assertEqual(p.rows[-1].get("更新状态"), "空跑")

    def test_resume_skips_done_ranks(self):
        from xiaoying import selection_store

        p = self._bare()
        p.start_rank = 1
        p.end_rank = 100
        p.country = "马来西亚"
        p.rank_type = "销量榜"
        p.category = "美妆"
        orig = selection_store.last_unfinished_run
        selection_store.last_unfinished_run = lambda *a, **k: {
            "run_id": "20261207_x", "done": 30, "total": 100, "status": "stopped",
            "started_at": "2026-12-07 10:00", "country": "马来西亚",
            "rank_type": "销量榜", "category": "美妆"}
        try:
            p._attach_resume()
        finally:
            selection_store.last_unfinished_run = orig
        self.assertEqual(p.resume_skip, 30)
        self.assertEqual(p.resume_run_id, "20261207_x")
        self.assertIn("第 31 名", " ".join(t for _l, t in p.logs))

    def test_resume_empty_when_nothing_to_continue(self):
        from xiaoying import selection_store

        p = self._bare()
        p.start_rank = 1
        p.end_rank = 100
        p.country = "马来西亚"
        p.rank_type = "销量榜"
        p.category = "美妆"
        orig = selection_store.last_unfinished_run
        selection_store.last_unfinished_run = lambda *a, **k: None
        try:
            p._attach_resume()
        finally:
            selection_store.last_unfinished_run = orig
        self.assertEqual(p.resume_skip, 0)


class TestBlockMessage(unittest.TestCase):
    def _msg(self, text):
        from xiaoying import selection_pipeline as sp
        return sp._block_message(text)

    def test_legacy_block_hint_still_hits(self):
        self.assertIn("登录", self._msg("请先登录后查看"))
        self.assertIn("验证", self._msg("请完成滑块验证"))

    def test_self_heal_quota_and_forbidden(self):
        self.assertIn("额度", self._msg("今日次数已用完，配额已耗尽"))
        self.assertIn("权限", self._msg("暂无权限查看该店铺"))

    def test_self_heal_blocked_and_empty(self):
        self.assertIn("限流", self._msg("操作频繁，请稍后再试"))
        self.assertIn("空", self._msg("暂无数据，换个类目试试"))

    def test_normal_page_not_blocked(self):
        self.assertEqual(self._msg("商品 店铺 销量 售价 佣金 排行 排名"), "")

    def test_garbage_input_not_raise(self):
        for bad in (None, 0, "", [], {}):
            self.assertEqual(self._msg(bad), "")


class TestAuthProbeDispatch(unittest.TestCase):
    """探测结论回主线程分流：已登录开跑，未登录摆登录面板；标志必须复位。"""

    def _make(self):
        import xiaoying.selection_ui as ui
        cls = None
        for name in dir(ui):
            obj = getattr(ui, name)
            if isinstance(obj, type) and "_after_auth_probe" in obj.__dict__:
                cls = obj
                break
        if cls is None:  # pragma: no cover - 结构变了才走到
            raise RuntimeError("找不到持有 _after_auth_probe 的类")
        wb = object.__new__(cls)
        wb._auth_probing = True
        return wb

    def test_logged_in_goes_launch(self):
        wb = self._make()
        calls = {"launch": 0, "login": 0}
        wb._launch_pipeline = lambda cfg: calls.__setitem__("launch", calls["launch"] + 1)
        wb._auto_login_then_run = lambda cfg: calls.__setitem__("login", calls["login"] + 1)
        wb._after_auth_probe({"k": 1}, True)
        self.assertEqual(calls["launch"], 1)
        self.assertEqual(calls["login"], 0)
        self.assertFalse(wb._auth_probing)

    def test_not_logged_goes_login(self):
        wb = self._make()
        calls = {"launch": 0, "login": 0}
        wb._launch_pipeline = lambda cfg: calls.__setitem__("launch", calls["launch"] + 1)
        wb._auto_login_then_run = lambda cfg: calls.__setitem__("login", calls["login"] + 1)
        wb._after_auth_probe({"k": 1}, False)
        self.assertEqual(calls["login"], 1)
        self.assertEqual(calls["launch"], 0)
        self.assertFalse(wb._auth_probing)


if __name__ == "__main__":
    unittest.main()