# -*- coding: utf-8 -*-
"""选择器仓库：一条业务元素对应多套候选定位，命中后自动重排（自愈）。

- 元素不再把定位写死在单个步骤里，而是引用 selector_ref；
- 每个候选分别记录成功/失败次数，成功的候选自动升为首选；
- 首选失效时自动尝试次选、坐标兜底，并把新可用候选顶上来；
- 仓库持久化在 runtime/selectors.json，元素库删除时同步删除。
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import ROOT

STORE_PATH = ROOT / "runtime" / "selectors.json"
_LOCK = threading.RLock()


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _clean_candidate(d: Dict[str, Any], kind: str, priority: int) -> Dict[str, Any]:
    out = {"id": "c_" + uuid.uuid4().hex[:8], "kind": kind, "priority": int(priority),
           "ok": 0, "fail": 0, "last_ok": "", "last_fail": ""}
    for k in ("name", "automation_id", "class_name", "control_type", "index",
              "rect", "anchor", "text", "css", "xpath", "tag", "role", "attr",
              "value", "label", "placeholder", "url"):
        if d.get(k) not in (None, "", [], 0):
            out[k] = d.get(k)
    return out


def _candidates_from_element(item: Dict[str, Any]) -> List[Dict[str, Any]]:
    sel = dict(item.get("selector") or {})
    rect = item.get("rect") or sel.get("rect") or []
    anchor = item.get("anchor") or sel.get("anchor") or []
    cands: List[Dict[str, Any]] = []
    if item.get("source") == "web":
        text = str(sel.get("text") or item.get("name") or "").strip()
        tag = str(sel.get("tag") or "").strip().lower()
        # 1) id / data-testid / name / aria-label 这类稳定属性
        if sel.get("css"):
            cands.append(_clean_candidate({"css": sel["css"]}, "web", 0))
        if sel.get("css_path"):
            cands.append(_clean_candidate({"css": sel["css_path"]}, "web", 1))
        # 2) XPath 兜底，CSS 改版时仍有救
        if sel.get("xpath"):
            cands.append(_clean_candidate({"xpath": sel["xpath"]}, "web", 2))
        # 3) 文本 + 标签，适合按钮/链接
        if text:
            c = _clean_candidate({"text": text}, "web", 3)
            if tag and tag in ("a", "button", "label", "span", "div"):
                c["tag"] = tag
            cands.append(c)
        # 4) 文本 + 标签，适合按钮/链接
        if text:
            c = _clean_candidate({"text": text}, "web", 4)
            if tag and tag in ("a", "button", "label", "span", "div"):
                c["tag"] = tag
            cands.append(c)
    if item.get("source") == "uia":
        base = {k: sel.get(k) for k in ("name", "automation_id", "class_name", "control_type", "index")}
        # 1) 最严格：全部可用标识 + 类型
        strict = {k: v for k, v in base.items() if v not in (None, "")}
        if len(strict) >= 2:
            cands.append(_clean_candidate(strict, "uia", 0))
        # 2) AutomationId 优先，网站/软件升级时最稳
        if base.get("automation_id"):
            cands.append(_clean_candidate({"automation_id": base["automation_id"],
                                           "control_type": base.get("control_type")}, "uia", 1))
        # 3) Name + 类型
        if base.get("name"):
            cands.append(_clean_candidate({"name": base["name"],
                                           "control_type": base.get("control_type")}, "uia", 2))
        # 4) ClassName + 类型
        if base.get("class_name"):
            cands.append(_clean_candidate({"class_name": base["class_name"],
                                           "control_type": base.get("control_type")}, "uia", 3))
        # 5) 纯类型（最后兜底，可能选中同类多个，只在前面的都失效时用）
        if base.get("control_type") and not cands:
            cands.append(_clean_candidate({"control_type": base["control_type"]}, "uia", 4))
    if (rect or anchor) and item.get("source") != "web":
        cands.append(_clean_candidate({"rect": rect, "anchor": anchor}, "coord", 9))
    # 去重（相同标识）
    seen = set()
    out = []
    for c in cands:
        key = json.dumps({k: v for k, v in c.items()
                          if k not in ("id", "ok", "fail", "last_ok", "last_fail", "priority")},
                         sort_keys=True, ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


class SelectorStore:
    def __init__(self, path: Path = STORE_PATH):
        self.path = Path(path)

    def _read(self) -> List[Dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _write(self, data: List[Dict[str, Any]]) -> None:
        _atomic_write(self.path, json.dumps(data, ensure_ascii=False, indent=2))

    def list(self) -> List[Dict[str, Any]]:
        with _LOCK:
            return self._read()

    def get(self, ref: str) -> Optional[Dict[str, Any]]:
        if not ref:
            return None
        with _LOCK:
            for s in self._read():
                if s.get("id") == ref or s.get("element_id") == ref or s.get("name") == ref:
                    return s
        return None

    def ensure_from_element(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """把元素库条目同步成选择器仓库条目；已存在则原样返回。"""
        eid = str(item.get("id") or "")
        with _LOCK:
            data = self._read()
            for s in data:
                if eid and s.get("element_id") == eid:
                    return s
            sid = "sel_" + uuid.uuid4().hex[:10]
            entry = {
                "id": sid,
                "name": str(item.get("name") or eid or "未命名元素"),
                "element_id": eid,
                "source": item.get("source") or "coord",
                "window": item.get("window") or {},
                "url": str((item.get("selector") or {}).get("url") or ""),
                "candidates": _candidates_from_element(item),
                "preferred": "",
                "ok": 0,
                "fail": 0,
                "last_ok": "",
                "health": "new",
                "created": _now(),
                "version": 1,
            }
            data.append(entry)
            self._write(data)
            return entry

    def sync_all(self, elements: List[Dict[str, Any]]) -> int:
        n = 0
        for e in elements:
            self.ensure_from_element(e)
            n += 1
        return n

    def ordered(self, ref: str) -> List[Dict[str, Any]]:
        entry = self.get(ref) or {}
        cands = [dict(c) for c in (entry.get("candidates") or [])]
        if not cands:
            return []
        preferred = entry.get("preferred") or ""

        def score(c: Dict[str, Any]):
            is_pref = 0 if c.get("id") == preferred else 1
            return (is_pref, -int(c.get("ok") or 0) + int(c.get("fail") or 0) * 2,
                    int(c.get("priority") or 99))

        return sorted(cands, key=score)

    def record(self, ref: str, ok: bool, candidate_id: str = "", note: str = "") -> Dict[str, Any]:
        with _LOCK:
            data = self._read()
            for s in data:
                if not (s.get("id") == ref or s.get("element_id") == ref or s.get("name") == ref):
                    continue
                s["ok"] = int(s.get("ok") or 0) + (1 if ok else 0)
                s["fail"] = int(s.get("fail") or 0) + (0 if ok else 1)
                s["last_used"] = _now()
                if ok:
                    s["last_ok"] = _now()
                else:
                    s["last_fail"] = _now()
                cands = s.get("candidates") or []
                for c in cands:
                    if candidate_id and c.get("id") != candidate_id:
                        continue
                    c["ok"] = int(c.get("ok") or 0) + (1 if ok else 0)
                    c["fail"] = int(c.get("fail") or 0) + (0 if ok else 1)
                    if ok:
                        c["last_ok"] = _now()
                    else:
                        c["last_fail"] = _now()
                    break
                if ok:
                    first = cands[0] if cands else {}
                    old = s.get("preferred") or ""
                    s["preferred"] = candidate_id or old
                    s["health"] = "healthy" if candidate_id == (first.get("id") or "") else "healed"
                else:
                    s["health"] = "degraded"
                if note:
                    s["last_note"] = str(note)[:200]
                s["version"] = int(s.get("version") or 1) + 1
                self._write(data)
                return dict(s)
        return {}

    def bundle(self) -> Dict[str, Any]:
        """可跨节点传输的选择器包（含统计与首选，节点执行前后同步）。"""
        with _LOCK:
            data = self._read()
            ver = max([int(s.get("version") or 1) for s in data] or [1])
            return {"schema": "xiaoying/selectors/v1", "version": ver,
                    "updated": _now(), "entries": data}

    def replace_bundle(self, bundle: Any) -> int:
        """整体替换（节点侧使用）；接受 bundle / entries / list。"""
        entries = bundle.get("entries") if isinstance(bundle, dict) else bundle
        if not isinstance(entries, list):
            return 0
        clean = [e for e in entries if isinstance(e, dict) and e.get("id")]
        with _LOCK:
            self._write(clean)
        return len(clean)

    def merge_bundle(self, bundle: Any) -> Dict[str, Any]:
        """把节点回传的选择器包合并回本地，只接受版本更高的动态字段。"""
        entries = bundle.get("entries") if isinstance(bundle, dict) else bundle
        if not isinstance(entries, list):
            return {"merged": 0, "added": 0}
        merged = added = 0
        with _LOCK:
            data = self._read()
            index = {s.get("id"): i for i, s in enumerate(data)}
            for remote in entries:
                if not isinstance(remote, dict) or not remote.get("id"):
                    continue
                rid = remote["id"]
                if rid not in index:
                    data.append(remote)
                    index[rid] = len(data) - 1
                    added += 1
                    continue
                local = data[index[rid]]
                if int(remote.get("version") or 1) > int(local.get("version") or 1):
                    for k in ("preferred", "ok", "fail", "last_ok", "last_fail", "last_used",
                              "health", "candidates", "version", "last_note", "url"):
                        if k in remote:
                            local[k] = remote[k]
                    merged += 1
            if merged or added:
                self._write(data)
        return {"merged": merged, "added": added}

    def delete(self, ref: str) -> bool:
        with _LOCK:
            data = self._read()
            keep = [s for s in data if not (s.get("id") == ref or s.get("element_id") == ref)]
            if len(keep) == len(data):
                return False
            self._write(keep)
            return True

    def reset(self, ref: str) -> bool:
        with _LOCK:
            data = self._read()
            for s in data:
                if s.get("id") == ref or s.get("element_id") == ref:
                    for c in s.get("candidates") or []:
                        c["ok"] = 0
                        c["fail"] = 0
                        c["last_ok"] = ""
                        c["last_fail"] = ""
                    s["preferred"] = ""
                    s["ok"] = 0
                    s["fail"] = 0
                    s["health"] = "new"
                    self._write(data)
                    return True
        return False


_STORE: Optional[SelectorStore] = None
_STORE_LOCK = threading.Lock()


def get_store(path: Optional[Path] = None) -> SelectorStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None or (path and Path(path) != _STORE.path):
            _STORE = SelectorStore(path or STORE_PATH)
        return _STORE
