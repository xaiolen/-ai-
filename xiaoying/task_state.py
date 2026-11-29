# -*- coding: utf-8 -*-
"""任务状态机（P0-2）。

解决旧闭环「只靠超步数中止、跑偏了不会自我纠偏」的问题：
- 记录子目标清单（模型可选给出 subgoals）；
- 检测两类卡住：连续失败、反复操作同一目标；
- 卡住时先进入「重规划」：要求模型回到任务指令换路径，而不是立刻中止；
- 重规划次数耗尽仍卡住，才判定 stall 中止。

纯规则、无模型依赖、无外部副作用，便于离线自测。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

# 顺序连接词：用于把一句模糊指令规则拆成弱子目标草案（模型没给 subgoals 时兜底）
_SPLIT_MARKS = re.compile(r"(?:然后|接着|接下来|再然后|最后|之后|并|并且|，|,|；|;)")


def _norm_target(action: str, target: str) -> Tuple[str, str]:
    t = " ".join(str(target or "").strip().lower().split())
    return str(action or "").strip().lower(), t


def split_subgoals(text: str, limit: int = 5) -> List[str]:
    """规则兜底拆子目标：按顺序连接词/标点切分，过滤过短与停用项；纯函数。"""
    blob = str(text or "").strip()
    if not blob:
        return []
    parts = [p.strip(" ，。.!！?？、:：") for p in _SPLIT_MARKS.split(blob)]
    stop = {"帮我", "请", "一下", "然后", "接着", "最后", "再", "和", "与", "的", "了", "吗"}
    out: List[str] = []
    for p in parts:
        p = p.strip()
        if len(p) < 2 or p in stop:
            continue
        if p not in out:
            out.append(p)
        if len(out) >= limit:
            break
    return out


# 子目标关键词抽取时剔除的泛动作词；命中判断只看有实际指向的核心词。
_GOAL_STOP = {
    "打开", "点击", "点", "记录", "导出", "输入", "填写", "选择", "查看", "找到",
    "查看", "然后", "接着", "最后", "一个", "一下", "这个", "那个", "按钮", "页面",
}


def goal_keywords(goal: str) -> List[str]:
    """从子目标短语抽核心关键词（英文/数字串 + 剔停用词后的中文片段），去重去短。"""
    blob = str(goal or "").lower()
    out: List[str] = []
    for w in re.findall(r"[a-z0-9]+", blob):
        if len(w) >= 2 and w not in _GOAL_STOP and w not in out:
            out.append(w)
    # 中文无空格：先把泛动作停用词替换成空格，再切段保留剩余有指向的片段。
    zh = blob
    for stop in _GOAL_STOP:
        zh = zh.replace(stop, " ")
    for seg in re.split(r"\s+", zh):
        seg = seg.strip()
        if len(seg) >= 2 and seg not in _GOAL_STOP and seg not in out:
            out.append(seg)
    return out[:4]


class TaskStateMachine:
    def __init__(self, fail_threshold: int = 2, repeat_threshold: int = 3,
                 replan_limit: int = 2):
        self.fail_threshold = fail_threshold
        self.repeat_threshold = repeat_threshold
        self.replan_limit = replan_limit
        self.fail_streak = 0
        self.trail: List[Tuple[str, str]] = []
        self.subgoals: List[str] = []
        self.subgoal_index = 0
        self.replans = 0
        self.last_stall = ""

    # -------------------------------------------------- 子目标
    def note_subgoals(self, goals: Any) -> None:
        """收录模型首轮给出的子目标清单（可选，丢弃非列表/空项）。"""
        if not isinstance(goals, list):
            return
        cleaned = [str(g).strip() for g in goals if str(g or "").strip()]
        if cleaned:
            self.subgoals = cleaned[:10]
            self.subgoal_index = 0

    def current_subgoal(self) -> str:
        if not self.subgoals:
            return ""
        idx = min(self.subgoal_index, len(self.subgoals) - 1)
        return self.subgoals[idx]

    def note_subgoal_done(self) -> None:
        """标记当前子目标完成，指针推进到下一个。"""
        if self.subgoals and self.subgoal_index < len(self.subgoals) - 1:
            self.subgoal_index += 1

    def rule_goal_done(self, *texts: Any) -> bool:
        """规则兜底判断当前子目标是否已在最近结果/观察文本里出现。

        保守策略：仅在动作成功后由调用方传入最近动作结果、thought、页面观察；
        核心词命中达到阈值才返回 True；抽不出关键词或文本为空一律返回 False，
        不强行推进，避免规则误判把没做完的子目标跳过。模型显式 subgoal_done 仍优先。
        """
        if not self.subgoals or self.subgoal_index >= len(self.subgoals):
            return False
        kws = goal_keywords(self.current_subgoal())
        if not kws:
            return False
        blob = " ".join(str(t or "") for t in texts).lower()
        if not blob.strip():
            return False
        hits = sum(1 for k in kws if k in blob)
        need = 1 if len(kws) <= 1 else min(2, len(kws))
        return hits >= need

    # -------------------------------------------------- 动作记录
    def note_action(self, action: str, target: str, ok: bool) -> None:
        act, tgt = _norm_target(action, target)
        self.trail.append((act, tgt))
        if ok:
            self.fail_streak = 0
        else:
            self.fail_streak += 1

    # -------------------------------------------------- 卡住检测
    def stall_reason(self) -> Optional[str]:
        """返回当前卡住原因；None 表示正常。"""
        if self.fail_streak >= self.fail_threshold:
            self.last_stall = f"连续 {self.fail_streak} 步操作失败"
            return self.last_stall

        # 同一动作 + 同一目标重复出现达到阈值
        if self.trail:
            act, tgt = self.trail[-1]
            if tgt:
                cnt = sum(1 for a, t in self.trail if a == act and t == tgt)
                if cnt >= self.repeat_threshold:
                    self.last_stall = f"反复操作同一目标「{tgt}」{cnt} 次，疑似原地打转"
                    return self.last_stall
        return None

    def can_replan(self) -> bool:
        return self.replans < self.replan_limit

    def mark_replanned(self) -> None:
        self.replans += 1

    # -------------------------------------------------- prompt 文案
    def progress_brief(self) -> str:
        """子目标进度段；无子目标返回空串。"""
        if not self.subgoals:
            return ""
        n = len(self.subgoals)
        cur = self.current_subgoal()
        head = f"【子目标进度】第 {min(self.subgoal_index + 1, n)}/{n} 个：{cur}"
        rest = "；".join(self.subgoals)
        return f"{head}\n【子目标清单】：{rest}\n"

    def replan_brief(self, reason: str) -> str:
        """卡住时注入决策 prompt 的重规划提示。"""
        return (
            "【进度自检】：" + reason + "，当前路径可能走偏了。\n"
            "请重新对照上方任务指令，判断哪些子目标已完成、哪些还没做；"
            "换一种操作方式（换入口/换文字定位/滚动查找），若确实需要人工介入就用 ask 提问，不要重复刚才的动作。"
        )
