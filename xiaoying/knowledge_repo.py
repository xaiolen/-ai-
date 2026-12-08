# -*- coding: utf-8 -*-
"""在线仓库知识库（GitHub / Gitee 静态仓库）检索。

定位（和本地 memory_store 分工）：
- memory_store：本机长期偏好与经验，离线读写 runtime/memory.json；
- 本模块：知识文档放在网上公开/私有仓库，运行时联网抓 raw 文本，
  按关键词召回相关片段，拼进本地模型上下文；仓库未配置或抓取失败时
  静默返回空串，回落本地记忆，不卡死主流程。

口径约束：
- 只做关键词/段落级匹配，不做语义向量检索；文档标题与小标题写清楚才召得准；
- 不把整段对话/决策发给外部，只取回知识片段；
- 任何异常（未配置、网络失败、解析失败）都静默降级为空串。
"""
from __future__ import annotations

import json
import re
import threading
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import ROOT

_LOCK = threading.RLock()
_CACHE: Dict[str, str] = {}  # url -> 文本，本轮进程内缓存，避免重复抓同一文件
_CACHE_MAX = 64  # 单条文本可达 MB 级，封顶防配置仓库文件过多把内存攒起来

_STOPWORDS = {
    "怎么", "什么", "为什么", "可以", "我们", "你们", "这个", "那个", "一个",
    "现在", "没有", "以及", "但是", "如果", "需要", "帮忙", "一下", "进行",
    "问题", "方法", "时候", "这样", "那样", "请问", "如何", "哪里", "多少",
    "商品", "产品", "选择", "筛选", "查看", "页面", "数据",
}


def _norm(text: Any) -> str:
    return re.sub(r"[\s\u00a0:：]+", "", str(text or "")).lower()


def _keywords(query: str) -> List[str]:
    blob = str(query or "").lower()
    words = re.findall(r"[a-z0-9]+|[\u4e00-\u9fa5]{2,}", blob)
    seen: List[str] = []
    for w in words:
        if len(w) >= 2 and w not in seen and w not in _STOPWORDS:
            seen.append(w)
    return seen[:12]


def build_raw_url(platform: str, owner: str, repo: str, branch: str, path: str) -> str:
    """拼 GitHub / Gitee 的 raw 文本直链；参数缺失返回空串。"""
    owner = str(owner or "").strip().strip("/")
    repo = str(repo or "").strip().strip("/")
    branch = str(branch or "main").strip().strip("/")
    path = str(path or "").strip().lstrip("/")
    if not owner or not repo or not path:
        return ""
    platform = str(platform or "gitee").lower()
    if platform == "github":
        return f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}"
    # 默认 Gitee
    return f"https://gitee.com/{owner}/{repo}/raw/{branch}/{path}"


def _fetch(url: str, token: str, timeout: float) -> str:
    if not url:
        return ""
    with _LOCK:
        if url in _CACHE:
            val = _CACHE.pop(url)
            _CACHE[url] = val
            return val
    headers = {"User-Agent": "Mozilla/5.0 (Xiaoying-KnowledgeRepo)"}
    token = str(token or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=max(3.0, float(timeout or 12))) as resp:
        raw = resp.read(4_000_000)
    text = raw.decode("utf-8", "ignore")
    with _LOCK:
        _CACHE[url] = text
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)), None)
    return text


def _passages(text: str) -> List[str]:
    """按 Markdown 标题/空行切段，保留小标题上下文；过短片段丢弃。"""
    blocks: List[str] = []
    cur: List[str] = []
    heading = ""
    for line in str(text or "").splitlines():
        s = line.strip()
        if s.startswith("#"):
            if cur:
                blocks.append((heading + " " + " ".join(cur)).strip())
                cur = []
            heading = s.lstrip("# ").strip()
        elif not s:
            if cur:
                blocks.append((heading + " " + " ".join(cur)).strip())
                cur = []
        else:
            cur.append(s)
    if cur:
        blocks.append((heading + " " + " ".join(cur)).strip())
    return [b for b in blocks if len(b) >= 4]


def _score(passage: str, kws: List[str]) -> float:
    if not kws:
        return 0.0
    blob = _norm(passage)
    hit = 0
    for kw in kws:
        k = _norm(kw)
        if k and (k in blob):
            hit += 2
    return float(hit)


def _config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return dict((cfg or {}).get("knowledge") or {})


def configured(cfg: Dict[str, Any]) -> bool:
    k = _config(cfg)
    return bool(k.get("enabled")) and bool(k.get("owner")) and bool(k.get("repo")) \
        and bool(k.get("files"))


def retrieve(cfg: Dict[str, Any], query: str = "", limit: Optional[int] = None,
             max_chars: Optional[int] = None) -> str:
    """召回仓库知识片段，拼成可直接追加到 prompt 的段落；不可用返回空串。

    任何异常都静默降级为空串，不影响主流程。
    """
    try:
        k = _config(cfg)
        if not configured(cfg):
            return ""
        platform = k.get("platform") or "gitee"
        owner = k.get("owner")
        repo = k.get("repo")
        branch = k.get("branch") or "main"
        token = k.get("token") or ""
        timeout = float(k.get("timeout") or 12)
        top_k = int(limit or k.get("top_k") or 3)
        cap = int(max_chars or k.get("max_chars") or 4000)
        files = [str(f).strip() for f in (k.get("files") or []) if str(f or "").strip()]

        kws = _keywords(query)
        passages: List[str] = []
        for path in files:
            url = build_raw_url(platform, owner, repo, branch, path)
            try:
                text = _fetch(url, token, timeout)
            except Exception:
                continue
            if text:
                passages.extend(_passages(text))
        if not passages:
            return ""

        if kws:
            scored = [(_score(p, kws), p) for p in passages]
            scored = [(s, p) for s, p in scored if s > 0]
            scored.sort(key=lambda x: x[0], reverse=True)
            picked = [p for _, p in scored[:top_k]]
        else:
            picked = passages[:top_k]
        if not picked:
            return ""

        lines = ["【仓库知识库参考（来自在线仓库，与当前页面冲突时以当前为准）】"]
        used = 0
        for p in picked:
            if used >= cap:
                break
            piece = p[: max(120, cap - used)]
            lines.append("- " + piece)
            used += len(piece)
        return "\n".join(lines)
    except Exception:
        return ""


def clear_cache() -> None:
    with _LOCK:
        _CACHE.clear()
