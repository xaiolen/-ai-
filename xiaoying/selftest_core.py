# -*- coding: utf-8 -*-
"""核心链路最小回归测试（不依赖 Tk、不联网）。

覆盖本轮优化/修复的关键路径：
- 时钟直答正则：时间/星期/日期命中，闲聊不误伤
- RunStore 自愈：正常建表读写
- 单实例锁：获取/释放/重复获取
- proc_util：进程枚举不报错
直接运行：py\\python.exe -m xiaoying.selftest_core
"""
from __future__ import annotations

import re
import sys
from datetime import datetime


def _clock_hits(text: str) -> bool:
    return bool(re.search(
        r"(星期几|周几|今天几号|今日几号|现在几号|几点|几点钟|几点了|"
        r"(今天|现在|今日).*(星期|周几|几号|日期|时间))", text))


def test_clock_regex() -> None:
    should_hit = ["今天星期几", "几点了", "准确几点钟", "现在几点", "今天几号",
                  "今天是什么日期", "周几", "现在时间"]
    should_miss = ["帮我打开浏览器", "你好", "选一下热销榜", "打开 FastMoss"]
    for t in should_hit:
        assert _clock_hits(t), f"应命中时钟直答：{t}"
    for t in should_miss:
        assert not _clock_hits(t), f"不应命中时钟直答：{t}"
    now = datetime.now()
    hm = now.strftime("%H:%M")
    assert re.match(r"^\d{2}:\d{2}$", hm), hm
    print("[ok] 时钟直答正则")


def test_runstore() -> None:
    from xiaoying.run_state import RunStore
    s = RunStore()
    tables = [r[0] for r in s._q("SELECT name FROM sqlite_master WHERE type='table'")]
    for t in ("runs", "events", "idem", "approvals"):
        assert t in tables, f"缺表 {t}: {tables}"
    s.close()
    print("[ok] RunStore 建表/读写")


def test_instance_lock() -> None:
    from xiaoying.instance_lock import InstanceLock
    a = InstanceLock()
    assert a.acquire() is True
    b = InstanceLock()
    assert b.acquire() is False  # 同进程第二次必判占用
    a.release()
    c = InstanceLock()
    assert c.acquire() is True
    c.release()
    print("[ok] 单实例锁 获取/占用/释放")


def test_proc_util() -> None:
    from xiaoying.proc_util import list_python_procs
    procs = list_python_procs()
    assert isinstance(procs, list)
    print(f"[ok] 进程枚举（当前 {len(procs)} 个 python 进程）")


def test_config_profile() -> None:
    from . import config
    cfg = config.load_config()
    assert cfg.get("llm", {}).get("_profile"), "配置未 materialize 档位"
    name = cfg["llm"]["_profile"]
    # 切换到另一档位后端点应跟随；保留温度等运行参数
    cfg2 = config.apply_active_profile(cfg, None)
    assert cfg2["llm"]["_profile"] == name
    print("[ok] 配置档位加载/应用")


def test_retention_cleanup() -> None:
    from . import config, cache_cleaner, selection_store
    from .run_state import RunStore
    cfg = config.load_config()
    days = (cfg.get("cache") or {}).get("keep_days")
    assert days in cache_cleaner.KEEP_DAYS_CHOICES, f"保留期非法: {days}"
    assert cache_cleaner.DEFAULT_KEEP_DAYS == 15
    # 非法/空值回落默认 15 天
    assert cache_cleaner._keep_days({"cache": {"keep_days": 99}}) == 15
    assert cache_cleaner._keep_days(None) == 15
    assert "exports" in cache_cleaner.stats(), "统计缺少导出快照类别"
    assert hasattr(selection_store, "prune_old"), "选品库缺少按时间清理函数"
    assert hasattr(RunStore, "prune_finished"), "运行库缺少按时间清理方法"
    # 30 天口径跑一遍，近期数据不被误删，且不抛错
    db = cache_cleaner.clean_db_history(30)
    assert isinstance(db, dict) and "selection" in db and "runs" in db
    print("[ok] 爬虫产物保留期自动清理（7/15/30 天）")


def test_validate_schema() -> None:
    from .assistant import validate
    schema = {"type": "object", "required": ["action"],
              "properties": {"action": {"type": "string", "enum": ["click", "type"]},
                             "count": {"type": "integer"}}}
    ok = validate(schema, {"action": "click", "count": 2})
    assert ok == [], f"应通过: {ok}"
    bad = validate(schema, {"action": "hover", "count": "x"})
    assert len(bad) >= 2, f"应报类型/枚举错: {bad}"
    missing = validate(schema, {})
    assert any("action" in e for e in missing), missing
    print("[ok] schema 校验：通过/类型错/缺字段")


def test_risky_step() -> None:
    from .assistant import is_risky_step
    assert is_risky_step({"step_type": "click_text", "params": {"text": "确认付款"}})
    assert is_risky_step({"step_type": "click_text", "params": {"text": "加入购物车"}, "need_confirm": True})
    assert not is_risky_step({"step_type": "click_text", "params": {"text": "下一步"}})
    print("[ok] 风险步骤判定：资金/确认拦截，普通步骤放行")


def test_profit_fields() -> None:
    from . import profit_ui
    in_keys = {k for k, *_ in profit_ui.INPUTS}
    out_keys = {k for k, *_ in profit_ui.OUTPUTS}
    # 已按要求删除：月订单、固定成本，以及依赖它们的月度净利/盈亏平衡订单量
    for dropped in ("orders", "fixed", "monthly", "be_orders"):
        assert dropped not in in_keys and dropped not in out_keys, f"利润页残留已删字段 {dropped}"
    # 核心单件口径仍在
    for kept in ("price", "p", "profit", "margin", "be_price", "be_roas", "status"):
        assert kept in in_keys or kept in out_keys, f"利润页缺少保留字段 {kept}"
    assert profit_ui._parse("18.5%", "pct") == 0.185
    assert profit_ui._parse("65.90", "money") == 65.90
    assert profit_ui._fmt(0.185, "pct") == "18.5%"
    print("[ok] 利润页字段裁剪与数值解析")


def test_yingdao_lib() -> None:
    from . import yingdao_lib
    rows = yingdao_lib.load_blocks()
    assert len(rows) > 0, "影刀指令目录为空"
    ids = [b["id"] for b in rows]
    assert len(ids) == len(set(ids)), "指令 ID 有重复"
    for b in rows:
        assert b.get("name") and b.get("category"), f"缺名称/分类: {b.get('id')}"
        for p in b.get("inputs", []):
            assert p.get("name") and p.get("type"), f"参数缺字段: {b['id']}"
    groups = yingdao_lib.tree_groups()
    assert groups, "一级分组为空"
    flat = sum(len(bl) for _, subs in groups for _, bl in subs)
    assert flat == len(rows), f"分组条数 {flat} 与目录 {len(rows)} 不一致"
    # 已知接入映射仍可转出步骤
    op_type, params, errs = yingdao_lib.to_step("win32.send_keys")
    assert op_type and not errs, (op_type, errs)
    print(f"[ok] 影刀指令库：{len(rows)} 条 / {len(groups)} 一级类目 / 分组一致")


def test_yingdao_exec() -> None:
    from . import yingdao_lib
    from . import yingdao_exec
    rows = yingdao_lib.load_blocks()
    assert rows, "影刀指令目录为空"
    missing = [b["id"] for b in rows if yingdao_lib.readiness(b["id"]) == "missing"]
    assert not missing, f"存在未注册执行器的指令：{missing[:5]}"
    ready = [b["id"] for b in rows if yingdao_lib.readiness(b["id"]) == "ready"]
    not_ready = [b["id"] for b in rows if yingdao_lib.readiness(b["id"]) == "not_ready"]
    assert ready, "没有本地可执行指令"
    for i in not_ready:
        assert yingdao_lib.readiness_note(i), f"未就绪指令缺原因：{i}"
    # 手机类必须归为未就绪，不得伪装可执行
    mobile = [b["id"] for b in rows if b["id"].startswith("mobile.")]
    assert all(yingdao_lib.readiness(i) == "not_ready" for i in mobile)
    # 已知接入映射仍可转出步骤
    op_type, _, errs = yingdao_lib.to_step("win32.send_keys")
    assert op_type and not errs
    print(f"[ok] 影刀执行层：本地可执行 {len(ready)} · 未就绪 {len(not_ready)} · 占位 "
          f"{len(rows) - len(ready) - len(not_ready)}")


def test_memory_store() -> None:
    import tempfile
    from pathlib import Path
    from . import memory_store
    p = Path(tempfile.gettempdir()) / "selftest_memory.json"
    if p.exists():
        p.unlink()
    ms = memory_store.MemoryStore(p)
    ms.set_preference("目标市场", "马来西亚（MY）")
    ms.set_preference("利润率阈值", "18% 以上")
    assert ms.get_preference("目标市场") == "马来西亚（MY）"
    ms.add_lesson("地区切换", "先点下拉再在浮层选马来西亚，直接搜文本易 no-row",
                  ok=True, query="地区 马来西亚")
    ms.add_lesson("登录墙", "遇到登录提示不绕过，提示人工登录", ok=False, query="登录")
    hit = [l["scene"] for l in ms.relevant_lessons("怎么切到马来西亚地区")]
    assert "地区切换" in hit, f"相关经验未命中：{hit}"
    seg = ms.segment("选马来西亚品")
    assert "目标市场" in seg and "利润率阈值" in seg and "地区切换" in seg, seg
    # 密钥类内容必须脱敏落盘
    ms.set_preference("测试", "password=abc123 token=xyz")
    assert "[已脱敏]" in ms.get_preference("测试")
    p.unlink()
    print("[ok] 长期记忆：偏好/经验读写、相关检索、段生成、脱敏")


def test_observation() -> None:
    from .observation import summarize_ocr, observation_brief
    items = [
        {"text": "热销榜", "x": 200, "y": 30, "score": 0.95,
         "box": [[80, 16], [360, 16], [360, 44], [80, 44]]},
        {"text": "商品", "x": 120, "y": 130, "score": 0.9,
         "box": [[100, 120], [160, 120], [160, 140], [100, 140]]},
        {"text": "价格", "x": 300, "y": 130, "score": 0.9,
         "box": [[280, 120], [330, 120], [330, 140], [280, 140]]},
        {"text": "销量", "x": 470, "y": 130, "score": 0.9,
         "box": [[450, 120], [500, 120], [500, 140], [450, 140]]},
    ]
    s = summarize_ocr(items, img_w=1280, img_h=720)
    assert s["title"] == "热销榜", s
    assert "商品" in s["header"] and "价格" in s["header"] and "销量" in s["header"], s
    brief = observation_brief(items, img_w=1280, img_h=720)
    assert "页面标题：热销榜" in brief and "表头/栏目" in brief, brief
    assert observation_brief([]) == ""
    print("[ok] 观察摘要：标题/表头/正文行提取，空输入兜底")


def test_task_state() -> None:
    from .task_state import TaskStateMachine
    sm = TaskStateMachine()
    sm.note_action("click", "保存", True)
    assert sm.stall_reason() is None
    sm.note_action("click", "提交", False)
    sm.note_action("click", "提交", False)
    assert "连续 2 步" in (sm.stall_reason() or "")
    assert sm.can_replan()
    sm.mark_replanned()
    sm.mark_replanned()
    assert not sm.can_replan()

    sm2 = TaskStateMachine()
    for _ in range(3):
        sm2.note_action("click", "登录", True)
    assert "原地打转" in (sm2.stall_reason() or "")

    sm3 = TaskStateMachine()
    sm3.note_subgoals(["打开榜单", "记录前5"])
    assert "打开榜单" in sm3.progress_brief()
    print("[ok] 任务状态机：连续失败/重复打转检测、重规划次数、子目标")


def test_model_router() -> None:
    from .model_router import route_task, complex_endpoint_configured, COMPLEX_TASK
    assert route_task("点一下保存按钮") == "vision"
    assert route_task("提取前10名商品导出表格") == COMPLEX_TASK
    assert route_task("打开首页", replanned=True) == COMPLEX_TASK
    assert route_task("点登录", fail_streak=1) == COMPLEX_TASK
    assert not complex_endpoint_configured({"llm": {"endpoints": {}}})
    assert complex_endpoint_configured({"llm": {"endpoints": {"complex": {"base_url": "http://x", "model": "g"}}}})
    print("[ok] 模型路由：简单/复杂档判定、兜底端点配置识别")


def test_agent_review() -> None:
    import tempfile, shutil
    from pathlib import Path
    from . import agent_review
    assert agent_review.review("ok", "支架 RM12.90")["verdict"] == "ok"
    assert agent_review.review("ok", "已完成")["verdict"] == "weak_ok"
    assert agent_review.review("stall", "")["verdict"] == "fail_stall"
    assert agent_review.review("ask", "")["verdict"] == "fail_ask"
    assert agent_review.is_empty_result("好的")
    assert not agent_review.is_empty_result("支架 12.90 销量 2.3k")
    root = Path(tempfile.gettempdir()) / "selftest_review_root"
    cfg = {"_root": str(root)}
    agent_review.record_run(cfg, "提取前5", "ok", result="支架 12.90", steps=3)
    agent_review.record_run(cfg, "点登录", "error", message="失败", steps=2)
    st = agent_review.run_stats(cfg)
    assert st["runs"] == 2 and st["success_rate"] == 50.0, st
    assert len(agent_review.eval_cases()) >= 3
    shutil.rmtree(root, ignore_errors=True)
    print("[ok] 反思自评：归因/弱成功判定、运行指标落盘、回归评测集")


def test_agent_eval() -> None:
    import tempfile, shutil
    from pathlib import Path
    from . import agent_eval
    r = agent_eval.run_replay()
    assert r["cases"] >= 4 and r["pass_rate"] == 100.0, r
    bad = agent_eval.judge_case(
        {"expect_action": ["click"], "expect_target": ["保存"]},
        {"action": "type", "target_text": "搜索框"})
    assert not bad["action_hit"] and not bad["target_hit"] and not bad["passed"]
    root = Path(tempfile.gettempdir()) / "selftest_eval_root"
    cfg = {"_root": str(root)}
    rec = agent_eval.save_candidate(cfg, "点保存", observation="有保存按钮",
                                    action="click", target_text="保存", result="", verdict="ok")
    assert rec["ok"]
    cases = agent_eval.load_cases(cfg)
    assert any(c["id"] == rec["id"] and not c["reviewed"] for c in cases)
    shutil.rmtree(root, ignore_errors=True)
    print("[ok] 回放评测集：种子全过、命中判定、候选样本落盘")


def test_subgoal_split() -> None:
    from .task_state import TaskStateMachine, split_subgoals
    goals = split_subgoals("打开榜单，然后点进第一名，接着记录价格，最后导出表格")
    assert len(goals) == 4, goals
    sm = TaskStateMachine()
    sm.note_subgoals(goals)
    assert sm.current_subgoal() == goals[0]
    sm.note_subgoal_done()
    assert sm.current_subgoal() == goals[1]
    brief = sm.progress_brief()
    assert "第 2/4 个" in brief, brief
    print("[ok] 子目标规则拆解与进度指针推进")


def test_trail_compaction() -> None:
    from .ai_agent_xiaoying import _trail_brief
    assert _trail_brief([]) == "（还没有动作）"
    logs = [{"step": k, "action": "click", "result": f"r{k}"} for k in range(1, 10)]
    brief = _trail_brief(logs, recent=6)
    assert "更早 3 步" in brief and "click→click→click" in brief, brief
    assert "第9步" in brief and "第1步" not in brief, brief
    print("[ok] 轨迹滚动压缩：旧步压成概览，最近步保留明细")


def test_subgoal_rule() -> None:
    from .task_state import TaskStateMachine
    sm = TaskStateMachine()
    sm.note_subgoals(["打开热销榜单", "导出商品表格"])
    assert sm.rule_goal_done("无关结果", "", "") is False
    assert sm.rule_goal_done("已进入热销榜单页面", "榜单", "页面标题：热销榜") is True
    sm.note_subgoal_done()
    assert sm.current_subgoal() == "导出商品表格"
    # 多词目标只命中一个核心词不推进，避免规则误跳过
    assert sm.rule_goal_done("商品列表已显示") is False
    print("[ok] 子目标规则兜底：核心词命中才推进，缺信号不强行跳过")


def test_success_conclusion() -> None:
    from .ai_agent_xiaoying import _success_conclusion
    assert _success_conclusion("", [{"ok": True}]) == ""
    assert _success_conclusion("支架 12.90", [{"ok": False}]) == ""
    concl = _success_conclusion("支架 12.90 销量 2.3k",
                                [{"ok": True, "action": "click"},
                                 {"ok": True, "action": "type"}])
    assert concl.startswith("成功：") and "click→type" in concl, concl
    print("[ok] 成功经验摘要：空结果/无成功动作不写，路径可追溯")


def test_workflow_templates() -> None:
    from . import workflow_templates as wt
    from .ops import OP_MAP
    tpls = wt.list_templates()
    assert len(tpls) >= 6
    keys = [t["key"] for t in tpls]
    for k in ("api_product_scan", "browser_product_scan",
              "feigua_scan", "kaogujia_scan", "ali1688_scan",
              "multi_keyword_scan"):
        assert k in keys, k

    # 每条模板生成的节点都已在注册表，且 Workflow 可序列化。
    for t in tpls:
        wf = wt.build_workflow(t["key"], {})
        types = [s.type for s in wf.steps]
        assert types, t["key"]
        assert all(x in OP_MAP for x in types), (t["key"], types)
        wf.to_dict()

    api = wt.build_workflow("api_product_scan",
                            {"keywords": "car mount", "top": "5"}).steps
    assert api[0].type == "fastmoss_api_status"
    assert api[1].params["keywords"] == "car mount"
    assert api[1].params["save_to"] == "products"
    clean = [s for s in api if s.type == "product_clean"][0]
    assert clean.params["top"] == "5" and clean.params["save_to"] == "products_clean"

    br = wt.build_workflow("browser_product_scan",
                           {"keywords": "dash cam", "region": "US"}).steps
    assert br[0].type == "browser_open"
    assert "region=US" in br[0].params["url"] and "dash%20cam" in br[0].params["url"]
    assert br[2].type == "browser_products"

    # 第三方数据站榜单采集：默认市场 CN，清洗段按站点标注。
    site_cases = [
        ("feigua_scan", "feigua.cn", "飞瓜"),
        ("kaogujia_scan", "kaogujia.com", "考古加"),
    ]
    for tkey, domain, plat in site_cases:
        st = wt.build_workflow(tkey, {"keywords": "衣架"}).steps
        assert st[0].type == "browser_open"
        assert domain in st[0].params["url"], (tkey, st[0].params["url"])
        clean = [s for s in st if s.type == "product_clean"][0]
        assert clean.params["platform"] == plat and clean.params["market"] == "CN", tkey

    # 1688 货源比价：关键词拼进搜索 URL，清洗段标注 1688、市场 CN。
    ali = wt.build_workflow("ali1688_scan", {"keywords": "手机支架"}).steps
    assert ali[0].type == "browser_open"
    assert "1688.com" in ali[0].params["url"] and "%E6%89%8B%E6%9C%BA" in ali[0].params["url"]
    ali_clean = [s for s in ali if s.type == "product_clean"][0]
    assert ali_clean.params["platform"] == "1688" and ali_clean.params["market"] == "CN"

    # 多关键词轮询：逗号拆成 3 词，各存 products_i，merge_lists 合并到 products，再接清洗段。
    mk = wt.build_workflow("multi_keyword_scan",
                           {"keywords": "phone holder, car mount, dash cam", "region": "MY"}).steps
    opens = [s for s in mk if s.type == "browser_open"]
    prods = [s for s in mk if s.type == "browser_products"]
    assert len(opens) == 3 and len(prods) == 3
    assert [p.params["save_to"] for p in prods] == ["products_1", "products_2", "products_3"]
    assert "words=phone%20holder" in opens[0].params["url"]
    assert "words=car%20mount" in opens[1].params["url"]
    assert "words=dash%20cam" in opens[2].params["url"]
    merger = [s for s in mk if s.type == "merge_lists"][0]
    assert merger.params["sources"] == "products_1,products_2,products_3"
    assert merger.params["save_to"] == "products"
    mk_clean = [s for s in mk if s.type == "product_clean"][0]
    assert mk_clean.params["source"] == "products"

    # 超 8 词截断到 8；单词也正常落 products_1。
    many = wt.build_workflow("multi_keyword_scan",
                             {"keywords": ",".join(f"kw{i}" for i in range(12))}).steps
    assert len([s for s in many if s.type == "browser_products"]) == 8
    one = wt.build_workflow("multi_keyword_scan", {"keywords": "solo"}).steps
    assert [s for s in one if s.type == "browser_products"][0].params["save_to"] == "products_1"

    # 参数规整：非法枚举回落默认；负数/越界 clamp；价格区间反向纠正；非整数回落默认。
    n = wt.normalize_params({
        "region": "XX", "sort_by": "乱序", "commission_min": "-5",
        "price_min": "200", "price_max": "50", "top": "abc", "wait": "999",
    })
    assert n["region"] == "MY" and n["sort_by"] == "近7天GMV"
    assert n["commission_min"] == "0"
    assert n["price_min"] == "50" and n["price_max"] == "200"
    assert n["top"] == "10" and n["wait"] == "120"
    # 合法枚举与数值原样保留。
    n2 = wt.normalize_params({"region": "JP", "sort_by": "近7天销量", "top": "8"})
    assert n2["region"] == "JP" and n2["sort_by"] == "近7天销量" and n2["top"] == "8"

    # 自然语言关键词分流：平台专属词优先，通用选品词兜底，问答/空句不命中。
    assert wt.match_template_by_text("帮我在1688找一下车支架货源") == "ali1688_scan"
    assert wt.match_template_by_text("飞瓜数据选品") == "feigua_scan"
    assert wt.match_template_by_text("考古加好货库") == "kaogujia_scan"
    assert wt.match_template_by_text("多个关键词轮询选品") == "multi_keyword_scan"
    assert wt.match_template_by_text("用 FastMoss API 直连选品") == "api_product_scan"
    assert wt.match_template_by_text("帮我找爆款商品") == "browser_product_scan"
    assert wt.match_template_by_text("飞瓜是什么") is None, "提问句不应触发模板"
    assert wt.match_template_by_text("你好") is None
    assert wt.match_template_by_text("") is None

    try:
        wt.build_workflow("not_exists")
        assert False, "未知模板应抛 ValueError"
    except ValueError:
        pass

    # merge_lists 执行器：多来源拼接、按标题+链接去重、缺失变量兜底；可关闭去重。
    from types import SimpleNamespace
    from .ops_std import run_merge_lists
    ctx = SimpleNamespace(vars={
        "products_1": [{"标题": "A", "商品链接": "l1"}, {"标题": "B", "商品链接": "l2"}],
        "products_2": [{"标题": "A", "商品链接": "l1"}, {"标题": "C", "商品链接": "l3"}],
    }, log=lambda *a, **k: None)
    r = run_merge_lists(ctx, {"sources": "products_1,products_2,missing",
                              "save_to": "products", "dedupe": "true"})
    assert r.ok and r.data["count"] == 3 and len(ctx.vars["products"]) == 3
    ctx2 = SimpleNamespace(vars={"a": [{"标题": "X"}], "b": [{"标题": "X"}]},
                           log=lambda *a, **k: None)
    r2 = run_merge_lists(ctx2, {"sources": "a,b", "save_to": "m", "dedupe": "false"})
    assert r2.ok and r2.data["count"] == 2
    print("[ok] 流程模板库：多条选品链路固化、节点已注册、参数覆盖、未知模板兜底")


def test_backoff() -> None:
    import random
    from . import backoff

    # 指数退避 + 封顶：jitter 关闭，数值确定。
    pol = backoff.BackoffPolicy(base_delay=1.0, factor=2.0, max_delay=10.0, jitter=0.0)
    assert pol.delay(1) == 1.0
    assert pol.delay(2) == 2.0
    assert pol.delay(3) == 4.0
    assert pol.delay(4) == 8.0
    assert pol.delay(5) == 10.0  # 封顶
    # 步骤级 base 覆盖，仍受同一封顶约束。
    assert pol.delay(3, base=2.0) == 8.0

    # 抖动：固定随机源，结果落在 ±jitter 区间内，且不超封顶。
    polj = backoff.BackoffPolicy(base_delay=2.0, factor=1.0, max_delay=10.0,
                                 jitter=0.25, rng=random.Random(7))
    for attempt in (1, 2, 3):
        d = polj.delay(attempt)
        assert 1.5 <= d <= 2.5 and d <= 10.0

    # 站点标识抽取。
    assert backoff.site_key("browser_open", {"url": "https://us.fastmoss.com/x?a=1"}) == "us.fastmoss.com"
    assert backoff.site_key("api_search", {"platform": "ozon"}) == "ozon"
    assert backoff.site_key("desktop_click", {}) == ""

    # 站点冷却：注入时钟，连续失败达阈值进入冷却，成功清零。
    now = [0.0]
    cd = backoff.SiteCooldown(enabled=True, strikes=2, base=5.0, factor=2.0,
                              max_cooldown=20.0, clock=lambda: now[0])
    k = "us.fastmoss.com"
    cd.record_failure(k)
    assert not cd.cooled(k)
    cd.record_failure(k)
    assert cd.cooled(k) and 4.9 <= cd.remaining(k) <= 5.1
    now[0] += 3.0
    assert 1.9 <= cd.remaining(k) <= 2.1
    cd.record_success(k)
    assert not cd.cooled(k)
    # 禁用开关：不进入冷却。
    cd2 = backoff.SiteCooldown(enabled=False, strikes=1, clock=lambda: now[0])
    cd2.record_failure(k)
    assert not cd2.cooled(k)

    # 从配置构造。
    cfg = {"runtime": {"retry_delay": 2.0, "retry_backoff": 3.0, "retry_max_delay": 15.0,
                      "cooldown_strikes": 4}}
    assert backoff.BackoffPolicy.from_cfg(cfg).base == 2.0
    assert backoff.SiteCooldown.from_cfg(cfg).strikes == 4
    print("[ok] 风控退避：指数退避封顶/抖动、站点冷却计数与短路、配置读取")


def test_complex_endpoint() -> None:
    from . import config
    from .vision import LLM
    cfg = config.load_config()
    config.apply_active_profile(cfg, "cloud")
    llm = LLM(cfg)
    cx = llm.endpoint("complex")
    assert cx["base_url"].startswith("https://") and cx["model"], cx
    config.apply_active_profile(cfg, "B8")
    local = LLM(cfg)
    lcx = local.endpoint("complex")
    assert "127.0.0.1" in lcx["base_url"], lcx  # 未独立配置时继承本地 chat
    assert cfg["llm"].get("secret_portable") is False
    print("[ok] complex 端点：云端档指向云端、本地档继承本地、便携开关默认关")


def test_knowledge_repo() -> None:
    from . import knowledge_repo
    # raw 直链拼接：Gitee / GitHub / 缺参兜底
    assert knowledge_repo.build_raw_url(
        "gitee", "owner", "repo", "main", "knowledge/sop.md"
    ) == "https://gitee.com/owner/repo/raw/main/knowledge/sop.md"
    assert knowledge_repo.build_raw_url(
        "github", "owner", "repo", "main", "a.md"
    ) == "https://raw.githubusercontent.com/owner/repo/main/a.md"
    assert knowledge_repo.build_raw_url("gitee", "", "repo", "main", "a.md") == ""
    # 未配置时不联网、返回空串
    assert knowledge_repo.retrieve({"knowledge": {"enabled": False}}, "马来西亚") == ""
    assert not knowledge_repo.configured({"knowledge": {"enabled": True, "owner": "", "repo": "r", "files": ["a"]}})
    # 片段打分：命中关键词的段落应排在前
    passages = knowledge_repo._passages(
        "# 无关\n今天天气不错。\n\n# 马来西亚选品\n汽车支架佣金不低于 18%，优先高销量。")
    kws = knowledge_repo._keywords("马来西亚 汽车支架 佣金")
    scored = sorted(((knowledge_repo._score(p, kws), p) for p in passages),
                    key=lambda x: x[0], reverse=True)
    assert "马来西亚选品" in scored[0][1], scored
    print("[ok] 仓库知识库：raw 链接拼接/配置判定/片段召回排序/空配置静默回落")


def test_browser_profile_proxy() -> None:
    from . import browser
    from .config import ROOT
    base = ROOT / "runtime" / "browser_data"
    assert browser.profile_storage("") == base
    assert browser.profile_storage("shopA") == base / "shopA"
    # 非法目录字符被净化
    assert browser.profile_storage("shop/A B").name == "shopAB"
    # 代理参数：空/非法/越界端口 -> None；合法 host:port 与带协议前缀均可解析
    assert browser.proxy_arg("") is None
    assert browser.proxy_arg("bad-proxy") is None
    assert browser.proxy_arg("1.2.3.4:99999") is None
    assert browser.proxy_arg("127.0.0.1:7890") == "--proxy-server=127.0.0.1:7890"
    assert browser.proxy_arg("http://127.0.0.1:7890") == "--proxy-server=127.0.0.1:7890"
    # 配置规整：非法代理回落空、profile 净化、UA 原样、超时 clamp 5..120、缺省回落默认。
    n = browser.normalize_browser_cfg({
        "proxy": "bad-proxy", "profile": "shop/A B", "user_agent": "UA-XYZ", "call_timeout": "999",
    })
    assert n["proxy"] == "" and n["profile"] == "shopAB" and n["user_agent"] == "UA-XYZ"
    assert n["call_timeout"] == "120"
    n2 = browser.normalize_browser_cfg({
        "proxy": "127.0.0.1:7890", "profile": "shopA", "user_agent": "", "call_timeout": "3",
    })
    assert n2["proxy"] == "127.0.0.1:7890" and n2["profile"] == "shopA" and n2["call_timeout"] == "5"
    n3 = browser.normalize_browser_cfg({}, defaults={"call_timeout": "30"})
    assert n3["call_timeout"] == "30" and n3["proxy"] == "" and n3["profile"] == ""
    # 启动失败归类：缺运行时/组件缺失给人话提示，其余原样兜底。
    d1 = browser.describe_startup_error(
        "System.Runtime.InteropServices.COMException (0x80070002): Could not find the Edge WebView2 Runtime")
    assert "WebView2 运行时" in d1 and "0x80070002" in d1
    d2 = browser.describe_startup_error("Could not load file or assembly 'Microsoft.Web.WebView2.Core'")
    assert "组件缺失" in d2
    d3 = browser.describe_startup_error("内置浏览器进程已退出")
    assert d3 == "内置浏览器进程已退出"
    print("[ok] 浏览器：profile 隔离目录派生、代理参数解析与非法兜底、连接配置规整、启动失败归类")


def test_threshold_parse() -> None:
    from .selection_pipeline import SelectionPipeline
    assert SelectionPipeline._parse_pct("18%") == 18.0
    assert SelectionPipeline._parse_pct("≥18.5%") == 18.5
    assert SelectionPipeline._parse_pct("佣金不低于 20") == 20.0
    assert SelectionPipeline._parse_pct("") == 0.0
    print("[ok] 佣金/利润阈值百分比解析")


def test_profit_estimate() -> None:
    from . import selection_data, config
    from .selection_pipeline import SelectionPipeline
    profit = (config.load_config().get("profit") or {})
    assert profit.get("enabled") is False, "估算净利率过滤默认应关闭，不改变旧行为"
    assert abs(float(profit.get("min_margin")) - 0.18) < 1e-9

    row = {"售价下限": 65.9, "佣金比例": 10}
    est = selection_data.estimate_profit(row)
    assert est["可估算"] is True
    assert isinstance(est["估算单件净利"], float)
    assert -1.0 <= est["估算净利率"] <= 1.0
    assert "估算" in est["利润口径"]

    missing = selection_data.estimate_profit({"售价下限": "", "佣金比例": 10})
    assert missing["可估算"] is False
    assert missing["估算单件净利"] == "" and missing["估算净利率"] == ""
    assert "售价缺失" in missing["利润口径"]

    high_cost = selection_data.estimate_profit(row, {"goods_cost_ratio": 0.85, "ad_cost_myr": 0})
    assert high_cost["估算净利率"] < 0, "高成本假设下应为负毛利"

    # 阈值归一：带百分号 18% -> 0.18；小数 0.15 保持小数；裸数字 20 -> 0.20。
    p = SelectionPipeline.__new__(SelectionPipeline)
    p._prefs = {}
    p.profit_cfg = {"min_margin": 0.18}
    p.cfg = {"min_margin": "18%"}
    assert abs(p._resolve_min_margin() - 0.18) < 1e-9
    p.cfg = {"min_margin": "0.15"}
    assert abs(p._resolve_min_margin() - 0.15) < 1e-9
    p.cfg = {"min_margin": "20"}
    assert abs(p._resolve_min_margin() - 0.20) < 1e-9

    # 成本假设配置规整：百分数/小数归一、越界 clamp、非法回落默认、开关布尔化。
    norm = selection_data.normalize_profit_cfg({
        "enabled": "1", "min_margin": "18%", "goods_cost_ratio": "30",
        "platform_rate": "0.06", "ad_cost_myr": "-3", "return_rate": "乱填",
    })
    assert norm["enabled"] is True
    assert abs(norm["min_margin"] - 0.18) < 1e-9
    assert abs(norm["goods_cost_ratio"] - 0.30) < 1e-9
    assert abs(norm["platform_rate"] - 0.06) < 1e-9
    assert norm["ad_cost_myr"] == 0.0, "负费用回落 0"
    assert 0.0 <= norm["return_rate"] <= 1.0, "非法退货率回落默认且在区间内"
    bad = selection_data.normalize_profit_cfg({"min_margin": "150"})
    assert bad["min_margin"] == 1.0, "比率越顶 clamp 到 1"
    print("[ok] 估算利润口径：缺售价回落、成本假设估算、净利率阈值归一、假设配置规整")


def test_selection_table() -> None:
    from xiaoying import selection_store, selection_ui
    import inspect
    assert callable(selection_store.clear_runs), "存储层缺 clear_runs 接口"
    src = inspect.getsource(selection_ui)
    # 主表新列就位：总GMV/总销量/热度人气/带货达人/物流/运费。
    for col in ("gmv", "sold", "pop", "creators", "logistics", "shipping"):
        assert f'"{col}"' in src, f"主表缺列 {col}"
    # 主表不再保留估算净利率列与旧达人列。
    assert '"margin": "估算净利率"' not in src, "主表估算净利率列未移除"
    assert '"creator"' not in src, "主表旧达人列未清理"
    # 全选 / 清理历史方法挂接。
    assert "def _select_all" in src
    assert "def _clear_run_history" in src
    print("[ok] 选品台账：新列就位、净利率列移除、全选/清理历史方法挂接")


def test_backup_restore() -> None:
    """选品库备份/列备份/恢复/体积接口：在临时目录隔离跑，不碰真实库。"""
    import os
    import tempfile
    from pathlib import Path
    from xiaoying import selection_store
    for fn in ("backup_database", "list_backups", "restore_database", "database_size"):
        assert callable(getattr(selection_store, fn, None)), f"存储层缺 {fn} 接口"
    old_db, old_bak = selection_store.DB_PATH, selection_store.BACKUP_DIR
    tmp = Path(tempfile.mkdtemp())
    selection_store.DB_PATH = tmp / "t.db"
    selection_store.BACKUP_DIR = tmp / "backup"
    try:
        selection_store.init_db()
        s = selection_store.SelectionStore("fastmoss")
        s.upsert({"商品ID": "selftest-1", "标题": "自检品", "国家/地区": "马来西亚",
                  "榜单": "销量榜", "近7天销量": 3})
        s.close()
        bp = selection_store.backup_database()
        assert os.path.exists(bp), "备份文件未生成"
        backups = selection_store.list_backups()
        assert backups and backups[0]["path"] == bp, "备份列表未读到刚生成的备份"
        selection_store.restore_database(bp)
        assert selection_store.database_size() > 0, "恢复后主库为空"
        assert len(selection_store.latest_rows("fastmoss")) == 1, "恢复后数据丢失"
    finally:
        selection_store.DB_PATH, selection_store.BACKUP_DIR = old_db, old_bak
    print("[ok] 选品库：备份/列备份/恢复/体积 接口就位，隔离目录读写正常")


def test_app_log() -> None:
    """落盘日志 info/warn/error 都不反噬主流程，日志目录可创建。"""
    from xiaoying import app_log
    app_log.info("selftest", "日志可写")
    app_log.warn("selftest", RuntimeError("warn 样例"), "不抛异常")
    app_log.error("selftest", RuntimeError("error 样例"), "不抛异常")
    assert app_log.log_dir() is not None
    print("[ok] 落盘日志：info/warn/error 写入不反噬主流程")


def test_ui_backup_actions() -> None:
    """商品库新交互方法挂接：导出/备份/恢复/重试缺图/错误引导。"""
    import inspect
    from xiaoying import selection_ui
    src = inspect.getsource(selection_ui)
    for m in ("_export_products_csv", "_backup_database", "_restore_database",
              "_retry_failed_thumbs", "_guide_for_error"):
        assert f"def {m}" in src, f"商品库 UI 缺方法 {m}"
    print("[ok] 商品库：导出/备份/恢复/重试缺图/错误引导方法挂接")


def test_feigua_platform() -> None:
    from xiaoying.selection_data import PLATFORMS
    from xiaoying.selection_pipeline import SelectionPipeline
    m = PLATFORMS.get("feigua")
    assert m, "飞瓜平台未在 PLATFORMS 注册"
    assert m["name"] == "飞瓜数据"
    assert len(m["rank_types"]) == 8, "飞瓜榜单数量不对"
    assert m["sub_ranks"] == ["全部", "直播", "视频", "商品卡"], "飞瓜子榜单不对"
    assert m["has_api"] is False, "飞瓜不应走接口额度模式"
    # 深链待会员态复测；未配 rank_paths 时兜底商品库首页。
    pipe = SelectionPipeline({"platform": "feigua", "rank_type": "商品销量榜"}, lambda e: None)
    assert pipe._page_url() == "https://dy.feigua.cn/home/Product"
    live = SelectionPipeline({"platform": "feigua", "rank_type": "商品销量榜", "sub_rank": "直播"}, lambda e: None)
    assert live._page_url() == "https://dy.feigua.cn/home/Product"
    print("[ok] 飞瓜数据选品：平台注册、子榜与首页兜底路由就位，网页模式")


def test_feigua_row_mapping() -> None:
    """飞瓜表头别名命中；商品列多行提取标题/价格/店铺；卡片兜底与分页探测 JS 就位。"""
    import inspect
    from xiaoying.selection_data import list_row, _FIELD_ALIASES, num
    for raw, std in (("日销量", "近7天销量"), ("近1年销量", "总销量"), ("浏览量", "人气指标"),
                     ("公开佣金", "佣金比例"), ("关联视频数", "视频数"), ("关联达人数", "关联达人")):
        assert _FIELD_ALIASES.get(raw) == std, f"飞瓜表头别名未命中：{raw}"
    heads = ["商品", "日销量", "销售额", "公开佣金", "浏览量", "关联达人数"]
    cells = ["短袖T恤 纯棉\n¥39.9\n某某旗舰店", "1200", "35000", "20%", "8800", "15"]
    row = list_row(heads, cells, "feigua", rank=1, rank_type="商品销量榜", country="中国")
    assert str(row["标题"]).startswith("短袖T恤"), row["标题"]
    assert "39.9" in str(row["售价文本"]), row["售价文本"]
    assert "旗舰店" in str(row["店铺"]), row["店铺"]
    assert num(row["近7天销量"]) == 1200, row["近7天销量"]
    assert num(row["人气指标"]) == 8800, row["人气指标"]
    from xiaoying import selection_pipeline as sp
    psrc = inspect.getsource(sp)
    assert "_JS_PAGE_STATE_FEIGUA" in psrc, "缺飞瓜分页探测 JS"
    assert "ant-list-item" in psrc and "no-table" in psrc, "缺飞瓜卡片兜底解析"
    print("[ok] 飞瓜：表头别名、商品列价格/店铺提取、卡片兜底与分页探测就位")


def test_selection_brain() -> None:
    """选品大脑：语义补缺、不覆盖规则非空、幻觉数字丢弃、不可用降级、lite/pro 黑名单、改版诊断。"""
    import json as _json
    from xiaoying.selection_brain import SelectionBrain, blacklisted_model

    assert blacklisted_model("qwen2.5-lite")
    assert blacklisted_model("gpt-4o-pro")
    assert not blacklisted_model("qwen2.5-vl-3b")

    cfg = {"llm": {"base_url": "http://127.0.0.1:8081/v1", "model": "qwen2.5-vl-3b"},
           "selection_brain": {"min_missing": 2}}

    def fake_call(messages, max_tokens):
        return _json.dumps({
            "标题": "纯棉短袖T恤", "店铺": "某某旗舰店", "售价文本": "¥39.9",
            "近7天销量": "1200", "关联达人": "99999",  # 99999 原文不存在 → 幻觉丢弃
            "confidence": 0.8}, ensure_ascii=False)

    brain = SelectionBrain(cfg, model_call=fake_call)
    assert brain.available
    row = {"标题": "规则已有标题", "店铺": "", "售价文本": "", "近7天销量": "", "关联达人": ""}
    heads = ["商品", "日销量", "关联达人数"]
    cells = ["纯棉短袖T恤 ¥39.9 某某旗舰店", "1200", "15"]
    filled = brain.fill_list_row(row, heads, cells, "feigua", rank=1)
    assert "店铺" in filled and "售价文本" in filled, filled
    assert row["标题"] == "规则已有标题", "规则非空标题不应被大脑覆盖"
    assert "99999" not in str(row["关联达人"]), "幻觉达人数字应被丢弃"
    assert row["AI补全"] and row["AI置信度"], "应记录 AI 补全字段与置信度"

    # 模型不可用：无注入且 llm 未配置 → 不可用，规则结果原样保留。
    dead = SelectionBrain({"selection_brain": {}})
    assert not dead.available
    row2 = {"店铺": "", "售价文本": ""}
    assert dead.fill_list_row(row2, heads, cells, "feigua") == []
    assert row2["店铺"] == ""

    # 命中 lite/pro 黑名单的模型不作为大脑。
    blk = SelectionBrain({"llm": {"base_url": "http://127.0.0.1:8081/v1", "model": "xxx-lite"}})
    assert not blk.available

    def diag_call(messages, max_tokens):
        return _json.dumps({"verdict": "redesign", "layout": "卡片流",
                            "suggestion": "表头可能改名，需回填选择器", "confidence": 0.7},
                           ensure_ascii=False)
    dbrain = SelectionBrain(cfg, model_call=diag_call)
    d = dbrain.diagnose("商品 价格 销量 ...", "feigua", ["商品"], 0)
    assert d["verdict"] == "redesign" and d["suggestion"], d

    import inspect
    from xiaoying import selection_pipeline as sp
    src = inspect.getsource(sp)
    for token in ("_ensure_brain", "fill_list_row", "fill_detail", "diagnose", "_diagnose_empty"):
        assert token in src, f"pipeline 未接入大脑：{token}"
    print("[ok] 选品大脑：语义补缺/不覆盖规则/幻觉丢弃/降级/黑名单/改版诊断就位")


def test_selection_adaptive() -> None:
    """自适应规则库：回跑命中率校验、采纳门槛、改版基线对比、失败历史、大脑映射对接、回滚。"""
    import tempfile
    from pathlib import Path
    from xiaoying.selection_adaptive import AdaptiveRules, evaluate

    tmp = Path(tempfile.mkdtemp()) / "adaptive_rules.json"
    rules = AdaptiveRules(tmp)
    heads = ["货品名", "店铺名", "挂牌价", "七日走量", "七日销售额", "返佣比例"]
    rows = [["纯棉T恤 ¥39.9 某某旗舰店", "某某旗舰店", "¥39.9", "1200", "35000", "20%"]]

    cmp0 = rules.compare_baseline("feigua", heads)
    assert not cmp0["changed"], "首次无基线不应判改版"

    base = evaluate("feigua", heads, rows)
    assert base["hits"] == 0, base

    low = rules.propose("feigua", {"货品名": "标题"}, 0.3, heads, rows)
    assert not low["accepted"], "低置信应拒绝"
    bad = rules.propose("feigua", {"货品名": "AI分"}, 0.9, heads, rows)
    assert not bad["accepted"], "非法目标字段应拒绝"

    mapping = {"货品名": "标题", "店铺名": "店铺", "挂牌价": "售价文本",
               "七日走量": "近7天销量", "七日销售额": "近7天销售额", "返佣比例": "佣金比例"}
    rep = rules.propose("feigua", mapping, 0.8, heads, rows)
    assert rep["accepted"], rep["reason"]
    ali = rules.aliases("feigua")
    assert ali.get("七日走量") == "近7天销量", ali

    rules.record_success("feigua", heads)
    assert not rules.compare_baseline("feigua", heads)["changed"]
    changed_heads = ["商品", "价格", "销量", "达人", "佣金", "浏览"]
    assert rules.compare_baseline("feigua", changed_heads)["changed"], "表头大改应判改版"

    rules.record_fail("feigua", changed_heads, "redesign", "表头大改")
    hist = rules.history("feigua")
    assert hist and hist[-1]["verdict"] == "redesign"

    import json as _json
    from xiaoying.selection_brain import SelectionBrain

    def fake_call(messages, max_tokens):
        return _json.dumps({"mapping": {"挂牌价": "售价文本"}, "confidence": 0.7,
                            "layout": "cards"}, ensure_ascii=False)
    brain = SelectionBrain(
        {"llm": {"base_url": "http://127.0.0.1:8081/v1", "model": "qwen2.5-vl-3b"}},
        model_call=fake_call)
    prop = brain.propose_head_mapping(heads, rows, "feigua")
    assert prop["mapping"].get("挂牌价") == "售价文本", prop

    rules.reset("feigua")
    assert rules.aliases("feigua") == {}, "reset 后自适应别名应清空"
    print("[ok] 自适应规则库：回跑校验/采纳门槛/改版检测/失败历史/大脑映射对接/回滚就位")


def main() -> int:
    tests = [test_clock_regex, test_runstore, test_instance_lock, test_proc_util,
             test_config_profile, test_validate_schema, test_risky_step, test_profit_fields,
             test_yingdao_lib, test_yingdao_exec, test_memory_store, test_observation,
             test_task_state, test_model_router, test_agent_review,
             test_agent_eval, test_subgoal_split, test_trail_compaction,
             test_subgoal_rule, test_success_conclusion, test_workflow_templates,
             test_complex_endpoint,
             test_threshold_parse, test_profit_estimate, test_knowledge_repo, test_browser_profile_proxy,
             test_backoff, test_selection_table, test_feigua_platform,
             test_retention_cleanup, test_backup_restore, test_app_log,
             test_ui_backup_actions, test_feigua_row_mapping, test_selection_brain,
             test_selection_adaptive]
    failed = 0
    for t in tests:
        try:
            t()
        except Exception as e:
            failed += 1
            print(f"[FAIL] {t.__name__}: {e}")
    if failed:
        print(f"\n{failed} 项失败")
        return 1
    print("\n全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
