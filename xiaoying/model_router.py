# -*- coding: utf-8 -*-
"""模型分层路由（P1-1）。

按任务特征把每一步决策分到「简单档 / 复杂档」：
- 简单档：单步点击、输入、按键、滚动、等待等明确操作，走默认视觉/对话端点；
- 复杂档：数据提取、汇总对比、长文本/代码生成、重规划兜底、连续失败后兜底，
  走 `endpoints.complex`（大模型兜底端点）；未配置 complex 端点时，
  LLM 层会自动回落到默认端点，行为与改造前一致。

纯规则判定，无模型依赖、无外部副作用，便于离线自测。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

# 命中即判为复杂任务的关键词（中英混排，小写匹配）
COMPLEX_KEYWORDS = (
    "提取", "整理", "汇总", "对比", "导出", "统计", "分析", "生成", "写文件",
    "总结", "归纳", "批量", "报表", "html", "svg", "代码", "表格", "清单",
    "report", "extract", "compare", "summarize", "generate",
)

COMPLEX_TASK = "complex"


def _has_complex_keyword(prompt: str) -> bool:
    low = prompt.lower()
    return any(k in low for k in COMPLEX_KEYWORDS)


def route_task(prompt: str, base_task: str = "vision",
               replanned: bool = False, fail_streak: int = 0,
               prompt_len: Optional[int] = None) -> str:
    """返回本次决策应使用的端点 task key。

    :param base_task: 默认端点（vision / chat / ground）；
    :param replanned: 是否处于重规划轮（卡住后回到目标重拆）；
    :param fail_streak: 连续失败步数；
    :param prompt_len: 指令长度，缺省取 len(prompt)。
    """
    p = str(prompt or "")
    n = len(p) if prompt_len is None else int(prompt_len)

    complex_ = bool(replanned) or fail_streak >= 1 or n > 60 or _has_complex_keyword(p)
    return COMPLEX_TASK if complex_ else base_task


def complex_endpoint_configured(cfg: Dict[str, Any]) -> bool:
    """配置里是否真的配了 complex（大模型兜底）端点。"""
    llm = (cfg or {}).get("llm", {}) or {}
    ep = (llm.get("endpoints") or {}).get(COMPLEX_TASK) or {}
    return bool(ep.get("base_url") and ep.get("model"))
