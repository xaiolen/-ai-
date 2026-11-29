# -*- coding: utf-8 -*-
"""GitHub Actions 侧的任务执行器（纯数据/网页任务）。

由 .github/workflows/xiaoying-task.yml 调用：
    python scripts/github_task_runner.py
环境变量：
    XY_TASK_ID       任务 ID
    XY_PAYLOAD_B64   base64(JSON: {task_id, workflow, variables})
输出：
    runtime/remote_result/result.json
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from xiaoying.config import load_config
from xiaoying.ops import Ctx
from xiaoying.workflow import Runner, Step, Workflow


def main():
    task_id = os.environ.get("XY_TASK_ID") or "task"
    raw = base64.b64decode(os.environ.get("XY_PAYLOAD_B64") or "")
    payload = json.loads(raw.decode("utf-8"))
    wf_dict = payload.get("workflow") or {}
    variables = payload.get("variables") or {}
    logs = []
    ctx = Ctx(load_config(), log=lambda m, lv="info": logs.append({"level": lv, "msg": m}))
    ctx.vars.update(variables)
    wf = Workflow(name=wf_dict.get("name") or "云端任务")
    wf.steps = [Step.from_dict(s) for s in (wf_dict.get("steps") or [])]
    t0 = time.time()
    result = Runner(ctx, on_step=lambda i, s, r: logs.append(
        {"level": "ok" if r.ok else "error", "msg": f"{s.display()} → {r.message}"})).run(wf)
    rows = []
    for v in ctx.vars.values():
        if isinstance(v, list) and v and isinstance(v[0], dict) and len(v) > 1:
            rows = v
            break
    out_dir = ROOT / "runtime" / "remote_result"
    out_dir.mkdir(parents=True, exist_ok=True)
    def clean(x):
        try:
            json.dumps(x)
            return x
        except Exception:
            return str(x)
    data = {
        "task_id": task_id,
        "ok": bool(result.get("ok")),
        "seconds": round(time.time() - t0, 1),
        "rows": clean(rows),
        "results": clean(result.get("results") or []),
        "variables": {k: clean(v) for k, v in ctx.vars.items() if not k.startswith("__")},
        "logs": logs[-300:],
    }
    (out_dir / "result.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[cloud] 任务 {task_id} 完成，ok={data['ok']}，rows={len(rows)}")
    if not data["ok"]:
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        out = ROOT / "runtime" / "remote_result"
        out.mkdir(parents=True, exist_ok=True)
        (out / "result.json").write_text(json.dumps(
            {"ok": False, "error": traceback.format_exc(limit=4)}, ensure_ascii=False), encoding="utf-8")
        sys.exit(1)
