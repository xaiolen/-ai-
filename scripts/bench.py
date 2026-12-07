# -*- coding: utf-8 -*-
"""性能基准：改代码前先量一遍，改完再量一遍，别靠体感。

之前「表格滚一帧 9.1ms」只量过一次、脚本没进仓库，下次改坏了也没人发现。
这里把几处真正影响流畅度的热点固化成可复跑的基准：

    py\\python.exe scripts\\bench.py            # 跑一遍打印
    py\\python.exe scripts\\bench.py --save     # 同时把结果写 runtime/bench/baseline.json

关注的热点：
1. parse_detail_text —— 271 行、复杂度 137，站点一改版就改它；
2. ai_judge + estimate_profit —— 每条商品都要过一遍（现在只算一次）；
3. product_key —— 入库前每条都算；
4. SelectionStore.upsert 攒批 —— 写库是否还卡在 fsync 上。
"""
from __future__ import annotations

import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from xiaoying import selection_data, selection_store  # noqa: E402

DETAIL_SAMPLE = """商品名称：便携折叠收纳箱 45L
售价：RM 39.90 - RM 49.90
近7天销量：1,286
总销量：8,432
近7天销售额：RM 52,301.40
总销售额：RM 344,880.00
佣金比例：8%
关联达人：126
视频数：84
商品分类：家居收纳
所属店铺：MY Home Store
SKU数：6
商品卡占比：42%
视频占比：31%
直播占比：27%
广告流量占比：12%
物流类型：本地仓
运费：RM 3.50
商品简介：加厚牛津布，可折叠，承重 25kg，适合衣柜/车内/宿舍收纳。
""" * 3


def timeit(fn, repeat: int = 5) -> float:
    """跑 repeat 次取中位数（毫秒），避开首次预热与偶发卡顿。"""
    samples = []
    for _ in range(repeat):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000)
    return round(statistics.median(samples), 3)


def make_rows(n: int = 200):
    return [{"排名": i + 1, "标题": f"商品{i}", "售价下限": 20 + i, "售价上限": 30 + i,
             "佣金比例": 8, "近7天销量": 300 + i, "总销量": 5000 + i,
             "商品卡占比": 40, "视频占比": 30, "直播占比": 20,
             "关联达人": 50, "视频数": 20, "SKU数": 3, "商品简介": "x",
             "国家/地区": "马来西亚", "店铺": "店", "1688采购价": 12.0}
            for i in range(n)]


def bench_store(rows) -> float:
    tmp = tempfile.TemporaryDirectory(prefix="xy_bench_")
    backup = selection_store.DB_PATH
    selection_store.DB_PATH = Path(tmp.name) / "b.db"
    try:
        selection_store.init_db()
        st = selection_store.SelectionStore("fastmoss", "bench")

        def run_batch():
            for r in rows:
                st.upsert(r, commit=False)
            st.commit()

        ms = timeit(run_batch, repeat=3)
        st.close()
        return ms
    finally:
        selection_store.DB_PATH = backup
        tmp.cleanup()


def main() -> int:
    rows = make_rows()
    results = {}

    results["parse_detail_text_ms"] = timeit(lambda: selection_data.parse_detail_text(DETAIL_SAMPLE, "fastmoss"), 7)
    results["ai_judge_ms"] = timeit(lambda: [selection_data.ai_judge(r) for r in rows], 5)
    results["estimate_profit_ms"] = timeit(
        lambda: [selection_data.estimate_profit(r, {"fx_cny_per_local": 1.6}) for r in rows], 5)
    results["product_key_ms"] = timeit(
        lambda: [selection_store.product_key("fastmoss", r) for r in rows], 5)
    results["store_upsert_200_rows_ms"] = bench_store(rows)

    print(f"（{len(rows)} 行样本，单位毫秒，取中位数）")
    for k, v in results.items():
        print(f"  {k:<28} {v:>8.2f}")

    if "--save" in sys.argv:
        out = ROOT / "runtime" / "bench"
        out.mkdir(parents=True, exist_ok=True)
        p = out / "baseline.json"
        p.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写入 {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())