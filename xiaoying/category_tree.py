# -*- coding: utf-8 -*-
"""三平台多级类目树（一级 / 二级 / 三级，能到四级就到四级）。

背景
----
选品页原先只到一级类目，无法细分到具体类目。三个平台类目体系互不相同：
- FastMoss（TikTok Shop）：有官方类目接口，可按 category_id 过滤；
- 郑和数据（TikTok Shop）：独立一级类目，网页流水线按名称逐级点击；
- 飞瓜数据（国内抖音）：另一套类目，网页流水线按名称逐级点击。

数据优先级
----------
1. 运行时缓存 ``runtime/data/categories.json``（可由接口 / 网页采集重拉覆盖，不改代码）；
2. 代码内置种子（selection_data 现有一级常量 + FastMoss 现有二三级字典）。

节点结构统一为::

    {"name": str, "id": str, "children": [node, ...]}

``id`` 仅 FastMoss 接口回填（category_id），网页平台留空；查询与点击以名称为准。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import ROOT

CACHE_DIR = ROOT / "runtime" / "data"
CACHE_FILE = CACHE_DIR / "categories.json"
ALL_LABEL = "全部"


# ─────────────────────────── 归一化 ───────────────────────────

def _norm_node(node: Any, depth: int = 0) -> Optional[Dict[str, Any]]:
    """把一条原始类目清洗成标准节点；空名丢弃。"""
    if not isinstance(node, dict):
        return None
    name = str(node.get("name") or node.get("category_name") or "").strip()
    if not name or name == ALL_LABEL:
        return None
    cid = str(node.get("id") or node.get("category_id") or "").strip()
    kids_raw = node.get("children")
    kids: List[Dict[str, Any]] = []
    if isinstance(kids_raw, list):
        for kid in kids_raw:
            n = _norm_node(kid, depth + 1)
            if n is not None:
                kids.append(n)
    return {"name": name, "id": cid, "children": kids}


def _norm_tree(nodes: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not isinstance(nodes, list):
        return out
    for node in nodes:
        n = _norm_node(node)
        if n is not None:
            out.append(n)
    return out


# ─────────────────────────── 种子（代码内置兜底） ───────────────────────────

def _seed(platform: str) -> List[Dict[str, Any]]:
    """从 selection_data 现有常量构造种子树；selection_data 延迟导入避免循环依赖。"""
    from . import selection_data

    meta = selection_data.PLATFORMS.get(platform) or {}
    level1_names = [str(x) for x in (meta.get("categories") or []) if str(x) != ALL_LABEL]
    subs = {}
    if platform == "fastmoss":
        subs = getattr(selection_data, "FASTMOSS_SUBCATEGORIES", {}) or {}

    out: List[Dict[str, Any]] = []
    for name in level1_names:
        kids: List[Dict[str, Any]] = []
        level2 = subs.get(name)
        if isinstance(level2, dict):
            for l2_name, l3_list in level2.items():
                l2_name = str(l2_name).strip()
                if not l2_name:
                    continue
                l3 = [{"name": str(x).strip(), "id": "", "children": []}
                      for x in (l3_list or []) if str(x).strip()]
                kids.append({"name": l2_name, "id": "", "children": l3})
        out.append({"name": name, "id": "", "children": kids})
    return out


# ─────────────────────────── 缓存读写 ───────────────────────────

def _read_cache() -> Dict[str, List[Dict[str, Any]]]:
    if not CACHE_FILE.exists():
        return {}
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        return {str(k): _norm_tree(v) for k, v in data.items()}
    except (OSError, ValueError, TypeError):
        # 缓存损坏不能拖垮选品，回退种子；下次采集再覆盖。
        return {}


def save(platform: str, nodes: List[Dict[str, Any]]) -> Path:
    """把某平台类目树写入缓存 JSON（合并其它平台已有缓存）。

    先写临时文件再 ``os.replace`` 原子替换，避免写到一半崩溃留下半文件坏缓存。
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache = _read_cache()
    cache[platform] = _norm_tree(nodes)
    payload = json.dumps(cache, ensure_ascii=False, indent=2)
    tmp = CACHE_FILE.with_suffix(".json.tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, CACHE_FILE)
    return CACHE_FILE


# ─────────────────────────── 查询接口 ───────────────────────────

def tree(platform: str, use_cache: bool = True) -> List[Dict[str, Any]]:
    """返回某平台标准类目树；缓存缺失 / 损坏时回退种子。"""
    if use_cache:
        cache = _read_cache()
        if platform in cache:
            return cache[platform]
    return _seed(platform)


def level1(platform: str) -> List[str]:
    """一级类目名（不含「全部」）。"""
    return [n["name"] for n in tree(platform)]


def level1_with_all(platform: str) -> List[str]:
    """一级类目名（含「全部」，供前端 chips 直接渲染）。"""
    return [ALL_LABEL] + level1(platform)


def children(platform: str, level1_name: str,
             level2_name: Optional[str] = None) -> List[str]:
    """取某一级下的二级名；再给二级名则取三级名。"""
    node = find(platform, [x for x in (level1_name, level2_name) if x and x != ALL_LABEL])
    if not node:
        return []
    return [c["name"] for c in node.get("children", [])]


def find(platform: str, path: List[str]) -> Optional[Dict[str, Any]]:
    """按名称路径定位节点；路径上的「全部」/空段跳过。"""
    nodes = tree(platform)
    current: Optional[Dict[str, Any]] = None
    for raw in path:
        name = str(raw or "").strip()
        if not name or name == ALL_LABEL:
            continue
        pool = nodes if current is None else current.get("children", [])
        current = next((c for c in pool if c["name"] == name), None)
        if current is None:
            return None
    return current


def category_id(platform: str, path: List[str]) -> str:
    """FastMoss 接口用：按路径取末端 category_id；取不到返回空串。"""
    node = find(platform, path)
    return str(node.get("id", "")) if node else ""


# ─────────────────────────── 采集同步 ───────────────────────────

def _rebuild_tree(flat: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把带 level 的扁平类目列表按深度栈重建成树。"""
    root: List[Dict[str, Any]] = []
    stack: List[List[Any]] = []  # [level, node]
    for item in flat:
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        try:
            lvl = int(str(item.get("level") or "1"))
        except (TypeError, ValueError):
            lvl = 1
        node: Dict[str, Any] = {"name": name, "id": str(item.get("id") or ""), "children": []}
        while stack and stack[-1][0] >= lvl:
            stack.pop()
        if not stack:
            root.append(node)
        else:
            stack[-1][1]["children"].append(node)
        stack.append([lvl, node])
    return root


def sync_fastmoss(region: str = "MY", key: str = "", timeout: float = 20.0) -> Dict[str, Any]:
    """拉取 FastMoss 官方类目树并写入缓存；接口不可用/无 Key 时如实返回状态。"""
    from . import fastmoss_api

    res = fastmoss_api.fetch_categories(region=region, key=key, timeout=timeout)
    if not res.get("ok"):
        return {"ok": False, "platform": "fastmoss",
                "error": res.get("error") or "拉取失败", "count": 0}
    nodes = _rebuild_tree(res.get("categories") or [])
    if nodes:
        save("fastmoss", nodes)
    return {"ok": True, "platform": "fastmoss", "count": len(nodes),
            "cached": str(CACHE_FILE)}


def sync_web(platform: str) -> Dict[str, Any]:
    """郑和 / 飞瓜类目采集入口（预留）。

    两者是网页流水线，类目树必须在已登录的内置浏览器里逐一点开抓取；
    登录态与页面 DOM 未复测前不臆造选择器，先返回待采集状态，避免空跑。
    """
    if platform not in ("zhenghe", "feigua"):
        return {"ok": False, "platform": platform, "error": "仅支持 zhenghe / feigua"}
    return {"ok": False, "pending": True, "platform": platform,
            "reason": "需在内置浏览器登录对应平台后，于类目页逐一点选采集；入口已预留，待真机回填"}


def to_frontend(platform: str) -> List[Dict[str, Any]]:
    """推给网页前端的精简树：name/children（id 不外露，前端只做级联展示）。"""
    def slim(nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [{"name": n["name"], "children": slim(n["children"])} for n in nodes]
    return slim(tree(platform))
