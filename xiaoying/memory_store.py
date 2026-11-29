# -*- coding: utf-8 -*-
"""长期记忆层：跨会话沉淀用户偏好与可复用经验。

定位（和现有两套存储分工，不重复造轮子）：
- `model_eval`：人工「纠正」少样本（goal → correction，按调用方取最近几条）。
- `selector_store`：页面元素候选定位与成败自愈。
- 本模块 `memory_store`：稳定的**用户偏好**（目标市场、类目、阈值、风格要求）
  和跨会话的**经验条目**（某场景下什么做法有效 / 什么坑要避开），每轮注入提示词。

数据落 `runtime/memory.json`，只在本机、不上传；JSON 追加/覆盖 + 原子写，
RLock 保护多线程读写；容量超限淘汰最旧条目，避免提示词被撑爆。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import ROOT

MEMORY_PATH = ROOT / "runtime" / "memory.json"
_LOCK = threading.RLock()

MAX_PREFS = 50
MAX_LESSONS = 300
MAX_PREF_LEN = 300
MAX_LESSON_LEN = 300

# 与 assistant 侧一致的最小脱敏：记忆里不落密码 / 验证码 / 卡号 / token。
_SCRUB = (
    (re.compile(r"(密码|password|pwd)\s*[=:：]\s*\S+", re.I), r"\1=[已脱敏]"),
    (re.compile(r"(验证码|captcha)\s*[=:：]\s*\S+", re.I), r"\1=[已脱敏]"),
    (re.compile(r"\b\d{17}[\dXx]\b"), "[身份证已脱敏]"),
    (re.compile(r"\b\d{16,19}\b"), "[卡号已脱敏]"),
    (re.compile(r"(token=)[^\s&]+", re.I), r"\1[已脱敏]"),
    (re.compile(r"(api_key=)[^\s&]+", re.I), r"\1[已脱敏]"),
)


def _scrub(text: Any) -> str:
    out = str(text or "")
    for pat, rep in _SCRUB:
        out = pat.sub(rep, out)
    return out.strip()


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _empty() -> Dict[str, Any]:
    return {"schema": "xiaoying/memory/v1", "updated": "", "preferences": {}, "lessons": []}


def _read(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("preferences"), dict) \
                and isinstance(data.get("lessons"), list):
            return data
    except Exception:
        pass
    return _empty()


_STOPWORDS = {
    "怎么", "什么", "为什么", "可以", "我们", "你们", "这个", "那个", "一个",
    "现在", "没有", "以及", "但是", "如果", "需要", "帮忙", "一下", "进行",
    "问题", "方法", "时候", "这样", "那样", "请问", "如何", "哪里", "多少",
}


def _keywords(*parts: str) -> List[str]:
    """从文本里抽可用于匹配的短词：连续中文/英文/数字串，过滤过短词与停用词。"""
    blob = " ".join(str(p or "") for p in parts).lower()
    words = re.findall(r"[a-z0-9]+|[\u4e00-\u9fa5]{2,}", blob)
    seen: List[str] = []
    for w in words:
        if len(w) >= 2 and w not in seen and w not in _STOPWORDS:
            seen.append(w)
    return seen[:12]


class MemoryStore:
    def __init__(self, path: Path = MEMORY_PATH):
        self.path = Path(path)

    # ------------------------------------------------------------ 读写
    def _load(self) -> Dict[str, Any]:
        return _read(self.path)

    def _save(self, data: Dict[str, Any]) -> None:
        data["updated"] = _now()
        _atomic_write(self.path, json.dumps(data, ensure_ascii=False, indent=2))

    # ------------------------------------------------------------ 偏好
    def set_preference(self, key: str, value: Any, note: str = "",
                       source: str = "user") -> Dict[str, Any]:
        key = _scrub(key)[:40]
        if not key:
            return {"ok": False, "error": "偏好键为空"}
        value = _scrub(value)[:MAX_PREF_LEN]
        note = _scrub(note)[:120]
        with _LOCK:
            data = self._load()
            prefs = data["preferences"]
            # 容量上限：超出时先删最旧（按 updated 排序）
            if key not in prefs and len(prefs) >= MAX_PREFS:
                oldest = sorted(prefs.items(), key=lambda kv: kv[1].get("updated", ""))[0][0]
                prefs.pop(oldest, None)
            prefs[key] = {"value": value, "note": note, "source": source,
                          "updated": _now()}
            self._save(data)
        return {"ok": True, "key": key, "value": value}

    def get_preference(self, key: str) -> Optional[str]:
        key = _scrub(key)[:40]
        with _LOCK:
            entry = self._load()["preferences"].get(key)
        return str(entry["value"]) if isinstance(entry, dict) and entry.get("value") else None

    def all_preferences(self) -> Dict[str, str]:
        with _LOCK:
            prefs = self._load()["preferences"]
        return {k: str(v.get("value") or "") for k, v in prefs.items() if v.get("value")}

    def clear_preference(self, key: str) -> bool:
        key = _scrub(key)[:40]
        with _LOCK:
            data = self._load()
            if key in data["preferences"]:
                data["preferences"].pop(key, None)
                self._save(data)
                return True
        return False

    # ------------------------------------------------------------ 经验
    def add_lesson(self, scene: str, conclusion: str, keywords: Optional[List[str]] = None,
                   ok: bool = True, source: str = "user", query: str = "") -> Dict[str, Any]:
        scene = _scrub(scene)[:160]
        conclusion = _scrub(conclusion)[:MAX_LESSON_LEN]
        if not conclusion:
            return {"ok": False, "error": "经验结论为空"}
        kws = [str(k).lower() for k in (keywords or []) if str(k).strip()]
        kws += _keywords(scene, query)
        kws = list(dict.fromkeys(kws))[:12]
        with _LOCK:
            data = self._load()
            lessons = data["lessons"]
            # 同场景 + 同结论去重合并，累计次数而不是重复堆条目
            for ls in lessons:
                if ls.get("scene") == scene and ls.get("conclusion") == conclusion:
                    ls["count"] = int(ls.get("count") or 1) + 1
                    ls["ok"] = bool(ok)
                    ls["updated"] = _now()
                    ls["keywords"] = list(dict.fromkeys((ls.get("keywords") or []) + kws))[:12]
                    self._save(data)
                    return {"ok": True, "merged": True, "id": ls.get("id")}
            entry = {
                "id": "les_" + uuid.uuid4().hex[:8],
                "scene": scene,
                "keywords": kws,
                "conclusion": conclusion,
                "ok": bool(ok),
                "source": source,
                "count": 1,
                "ts": _now(),
                "updated": _now(),
            }
            lessons.append(entry)
            if len(lessons) > MAX_LESSONS:
                lessons.sort(key=lambda x: (int(x.get("count") or 1), x.get("updated", "")))
                del lessons[:len(lessons) - MAX_LESSONS]
            self._save(data)
            return {"ok": True, "merged": False, "id": entry["id"]}

    def _match_score(self, lesson: Dict[str, Any], query: str) -> float:
        q = _scrub(query).lower()
        if not q:
            return 0.0
        hit = 0
        for kw in lesson.get("keywords") or []:
            kw = str(kw).lower()
            if kw and (kw in q or q in kw):
                hit += 2
        blob = (str(lesson.get("scene") or "") + " " + str(lesson.get("conclusion") or "")).lower()
        for token in _keywords(query):
            if token in blob:
                hit += 1
        if hit == 0:
            return 0.0
        # 有命中后再叠加：成功经验略优先，重复被验证的条目更可靠。
        score = float(hit) + (1.0 if lesson.get("ok") else 0.0) \
            + min(int(lesson.get("count") or 1), 5) * 0.1
        return score

    def relevant_lessons(self, query: str = "", limit: int = 4) -> List[Dict[str, Any]]:
        with _LOCK:
            lessons = list(self._load()["lessons"])
        if not query:
            # 无查询时取最近更新的成功经验
            lessons.sort(key=lambda x: x.get("updated", ""), reverse=True)
            return lessons[:max(1, limit)]
        scored = [(self._match_score(ls, query), ls) for ls in lessons]
        scored = [(s, ls) for s, ls in scored if s > 0]
        scored.sort(key=lambda x: (x[0], x[1].get("updated", "")), reverse=True)
        return [ls for _, ls in scored[:max(1, limit)]]

    # ------------------------------------------------------------ 提示词段
    def preference_segment(self) -> str:
        prefs = self.all_preferences()
        if not prefs:
            return ""
        lines = ["【用户长期偏好（与本次要求冲突时，以本次为准）】"]
        for k, v in prefs.items():
            lines.append(f"- {k}：{v}")
        return "\n".join(lines)

    def lesson_segment(self, query: str = "", limit: int = 4) -> str:
        lessons = self.relevant_lessons(query, limit=limit)
        if not lessons:
            return ""
        lines = ["【以往经验（只作参考，遇到变化以当前页面为准）】"]
        for ls in lessons:
            tag = "有效做法" if ls.get("ok") else "踩坑避开"
            scene = str(ls.get("scene") or "").strip()
            concl = str(ls.get("conclusion") or "").strip()
            head = f"- [{tag}] {scene}：" if scene else f"- [{tag}] "
            lines.append(head + concl)
        return "\n".join(lines)

    def segment(self, query: str = "", limit: int = 4,
                include_preferences: bool = True) -> str:
        """拼好可直接追加到 system 提示词的记忆段；无内容返回空串。"""
        parts: List[str] = []
        if include_preferences:
            seg = self.preference_segment()
            if seg:
                parts.append(seg)
        seg = self.lesson_segment(query, limit=limit)
        if seg:
            parts.append(seg)
        return "\n\n".join(parts)


_STORE: Optional[MemoryStore] = None
_STORE_LOCK = threading.Lock()


def get_memory(path: Optional[Path] = None) -> MemoryStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None or (path and Path(path) != _STORE.path):
            _STORE = MemoryStore(path or MEMORY_PATH)
        return _STORE
