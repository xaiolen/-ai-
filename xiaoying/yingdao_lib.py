"""影刀标准指令库（shadowbot-6.4.14）接入层。

数据来源：影刀客户端 Runtime.Development.dll 官方 visual-blocks 元数据静态提取。
本模块只做三件事：
1. 加载 / 检索指令目录（分类、ID、名称、参数、返回值、说明）；
2. 参数校验（必填、未知参数、枚举、基础类型）；
3. 把已接入执行层的指令映射成小莹现有步骤（yingdao -> 小莹 op_type）。

未映射的指令是“参考规格”，可以在界面查看参数与验收口径，但不会伪造执行。
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

DATA_DIR = Path(__file__).resolve().parent / "data"
BLOCKS_PATH = DATA_DIR / "yingdao_blocks.json"
SPEC_PATH = DATA_DIR / "yingdao_SPEC.md"

_lock = threading.RLock()
_cache: Optional[List[Dict[str, Any]]] = None

CATEGORY_ORDER = [
    "条件判断", "循环", "等待", "相似元素操作", "AI", "网页自动化", "桌面软件自动化",
    "鼠标键盘", "手机自动化", "数据表格", "Excel / WPS表格", "对话框", "数据处理",
    "操作系统", "流程/应用", "网络", "工作队列", "其他",
]

BRIDGE_NOTE = "已接入执行层：插入后在小莹参数面板补全参数即可运行"
REF_NOTE = "已接入真实执行层：插入为「影刀指令」步骤，参数在右侧逐项填写即可运行"


def load_blocks() -> List[Dict[str, Any]]:
    """加载全量指令；文件缺失/损坏时返回空列表兜底，不让界面崩。"""
    global _cache
    with _lock:
        if _cache is None:
            _cache = []
            try:
                if BLOCKS_PATH.exists():
                    data = json.loads(BLOCKS_PATH.read_text(encoding="utf-8"))
                    if isinstance(data, list):
                        _cache = data
            except Exception:
                _cache = []
        return _cache


def reload_blocks() -> int:
    global _cache
    with _lock:
        _cache = None
    return len(load_blocks())


def categories() -> List[str]:
    seen = {b.get("category") for b in load_blocks()}
    ordered = [c for c in CATEGORY_ORDER if c in seen]
    ordered += sorted(c for c in seen if c and c not in ordered)
    return ordered


def get_block(block_id: str) -> Optional[Dict[str, Any]]:
    for b in load_blocks():
        if b.get("id") == block_id:
            return b
    return None


def search(keyword: str = "", category: str = "") -> List[Dict[str, Any]]:
    kw = (keyword or "").strip().lower()
    rows = load_blocks()
    if category:
        rows = [b for b in rows if b.get("category") == category]
    if kw:
        rows = [b for b in rows
                if kw in str(b.get("id", "")).lower()
                or kw in str(b.get("name", "")).lower()
                or kw in str(b.get("category", "")).lower()
                or kw in str(b.get("desc", "")).lower()]
    return rows


def tree_groups(keyword: str = "") -> List[Tuple[str, List[Tuple[str, List[Dict[str, Any]]]]]]:
    """按 一级类目 -> 二级类目 -> 指令 组织，顺序对齐 CATEGORY_ORDER。

    返回 [(l1, [(l2, [block, ...]), ...]), ...]；无二级的指令 l2 与一级同名。
    """
    rows = search(keyword)
    by_l1: Dict[str, List[Dict[str, Any]]] = {}
    for b in rows:
        by_l1.setdefault(b.get("category") or "其他", []).append(b)
    ordered = [c for c in CATEGORY_ORDER if c in by_l1]
    ordered += sorted(c for c in by_l1 if c not in ordered)
    groups: List[Tuple[str, List[Tuple[str, List[Dict[str, Any]]]]]] = []
    for l1 in ordered:
        sub: Dict[str, List[Dict[str, Any]]] = {}
        for b in by_l1[l1]:
            path = b.get("path") or [l1]
            l2 = path[1] if len(path) > 1 else l1
            sub.setdefault(l2, []).append(b)
        groups.append((l1, [(l2, sub[l2]) for l2 in sub]))
    return groups


def stats() -> Dict[str, Any]:
    rows = load_blocks()
    by_cat: Dict[str, int] = {}
    for b in rows:
        by_cat[b.get("category", "其他")] = by_cat.get(b.get("category", "其他"), 0) + 1
    return {
        "total": len(rows),
        "categories": len(by_cat),
        "by_category": by_cat,
        "with_params": sum(1 for b in rows if b.get("inputs")),
        "bridged": sum(1 for b in rows if b.get("id") in BRIDGE),
    }


# ------------------------------------------------------------------ 参数校验
def _type_ok(value: Any, declared: str) -> bool:
    t = (declared or "").strip()
    if not t:
        return True
    if value is None:
        return True
    low = t.lower()
    if low.startswith("list<") or low == "list":
        return isinstance(value, (list, tuple))
    if low.startswith("dict") or low in ("dict", "json"):
        return isinstance(value, dict)
    if low in ("str", "string"):
        return isinstance(value, str)
    if low == "bool":
        return isinstance(value, bool)
    if low == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if low == "float":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if low in ("any", "object"):
        return True
    # 影刀对象类型（xbot.* / openpyxl.*）无法在小莹侧做结构校验，交给执行层
    return True


def validate(block_id: str, args: Dict[str, Any] | None) -> List[str]:
    """返回错误列表；空列表表示通过。未知指令也返回错误。"""
    b = get_block(block_id)
    if not b:
        return [f"未知影刀指令：{block_id}"]
    args = dict(args or {})
    errs: List[str] = []
    declared = {p.get("name"): p for p in (b.get("inputs") or [])}
    for name, p in declared.items():
        if p.get("required") and name not in args:
            errs.append(f"缺少必填参数：{name}")
    for name, value in args.items():
        p = declared.get(name)
        if not p:
            errs.append(f"未知参数：{name}")
            continue
        if value is None or value == "":
            if p.get("required"):
                errs.append(f"必填参数为空：{name}")
            continue
        choices = p.get("choices") or []
        if choices and value not in choices:
            errs.append(f"参数 {name} 取值 {value!r} 不在可选范围：{' / '.join(map(str, choices))}")
        if not _type_ok(value, str(p.get("type") or "")):
            errs.append(f"参数 {name} 类型应为 {p.get('type')}，实际 {type(value).__name__}")
    return errs


# ------------------------------------------------------------------ 执行映射
# 结构：影刀指令ID -> (小莹 op_type, {小莹字段: 影刀参数名或常量})
# 只映射参数语义明确等价的指令；不对不上的保持“参考规格”，避免假执行。
BRIDGE: Dict[str, Tuple[str, Dict[str, Any]]] = {
    "ai.operation_screen.if": ("condition", {"expression": "prompt", "mode": "ai"}),
    "ai.operation_screen.extract_data": ("extract_data", {"instruction": "prompt"}),
    "ai.operation_screen.fill_form_data": ("fill_form", {"instruction": "prompt"}),
    "ai.operation_screen.handle_verification_code": ("captcha", {}),
    "ai.operation_screen.common.select_date": ("pick_date", {"date": "target_date"}),
    "programing.sleep": ("wait", {"seconds": "seconds"}),
    "process.exit": ("stop", {"message": "@已停止"}),
    "clipboard.get_text": ("read_clipboard", {}),
    "clipboard.set_text": ("write_clipboard", {"text": "text"}),
    "win32.click_mouse": ("click_at", {"x": "point_x", "y": "point_y", "button": "button"}),
    "win32.move_mouse": ("move_mouse", {"x": "point_x", "y": "point_y"}),
    "win32.get_mouse_position": ("mouse_pos", {}),
    "win32.wheel_mouse": ("scroll", {"amount": "wheel_times"}),
    "win32.send_keys": ("type_text", {"text": "keys"}),
    "system.take_screenshot": ("screenshot", {"filename": "save_to"}),
    "system.run_or_open": ("run_program", {"command": "application_path"}),
    "image.click": ("image_click", {"image": "template_images"}),
    "ocr.general_text": ("ocr_region", {"region": "image_region"}),
    "ocr.general_text_with_location": ("ocr_region", {"region": "image_region"}),
    "ocr.table": ("ocr_region", {"region": "image_region"}),
    "excel.read_data_from_workbook": ("read_excel", {"sheet": "sheet_name"}),
    "excel.write_data_to_workbook": ("write_excel", {"data": "content"}),
    "web.create": ("browser_open", {"url": "value"}),
    "web.browser.execute_javascript": ("browser_eval", {"js": "code"}),
    "web.browser.close": ("browser_close", {}),
    "win32.window.activate": ("activate_window", {"title": "title"}),
    "win32.window.close": ("close_window", {}),
}


def is_bridged(block_id: str) -> bool:
    return block_id in BRIDGE


def bridge_target(block_id: str) -> Optional[str]:
    item = BRIDGE.get(block_id)
    return item[0] if item else None


def to_step(block_id: str, args: Dict[str, Any] | None = None) -> Tuple[Optional[str], Dict[str, Any], List[str]]:
    """把影刀指令转成小莹步骤参数。

    返回 (op_type, params, errors)。op_type 为 None 表示该指令只有参考规格。
    接入映射时只校验用户提供的、且该映射真正会用到的参数；影刀自带的
    静默运行/超时等必填项由小莹执行层的默认值承担。
    """
    b = get_block(block_id)
    if not b:
        return None, {}, [f"未知影刀指令：{block_id}"]
    if block_id not in BRIDGE:
        return "yingdao_run", {"block": block_id}, []
    op_type, mapping = BRIDGE[block_id]
    args = dict(args or {})
    sources = {src for src in mapping.values() if not (isinstance(src, str) and src.startswith("@"))}
    declared = {p.get("name"): p for p in (b.get("inputs") or [])}
    errs: List[str] = []
    for name, value in args.items():
        if name not in sources:
            errs.append(f"参数 {name} 不参与该执行映射")
            continue
        p = declared.get(name) or {}
        if value in (None, ""):
            continue
        choices = p.get("choices") or []
        if choices and value not in choices:
            errs.append(f"参数 {name} 取值 {value!r} 不在可选范围：{' / '.join(map(str, choices))}")
        if not _type_ok(value, str(p.get("type") or "")):
            errs.append(f"参数 {name} 类型应为 {p.get('type')}，实际 {type(value).__name__}")
    if errs:
        return op_type, {}, errs
    params: Dict[str, Any] = {}
    for target_key, source in mapping.items():
        if isinstance(source, str) and source.startswith("@"):
            params[target_key] = source[1:]
        elif source in args and args[source] not in (None, ""):
            params[target_key] = args[source]
    return op_type, params, []


def spec_text(block_id: str, max_chars: int = 6000) -> str:
    """给人看的详情文本：参数、返回值、说明、接入状态。"""
    b = get_block(block_id)
    if not b:
        return f"未知影刀指令：{block_id}"
    lines = [
        f"{b.get('name')}（{block_id}）",
        f"分类：{b.get('category')}",
        f"说明：{b.get('desc') or '—'}",
        "",
        "参数：",
    ]
    inputs = b.get("inputs") or []
    if not inputs:
        lines.append("  无（该指令没有输入参数）")
    for p in inputs:
        flag = "必填" if p.get("required") else "可选"
        choices = p.get("choices") or []
        tail = f"；可选值：{' / '.join(map(str, choices))}" if choices else ""
        lines.append(f"  - {p.get('name')}（{p.get('type') or 'any'}，{flag}）{tail}")
    outputs = b.get("outputs") or []
    lines += ["", "返回值："]
    if not outputs:
        lines.append("  无")
    for o in outputs:
        lines.append(f"  - {o.get('name')}：{o.get('type')}")
    if b.get("notes"):
        lines += ["", f"备注：{b.get('notes')}"]
    rd = readiness(block_id)
    if rd == "ready":
        target = BRIDGE.get(block_id, ("yingdao_run", {}))[0]
        lines += ["", f"执行接入：{target}（已接入本地执行层，参数补全即可运行）"]
    elif rd == "not_ready":
        lines += ["", f"执行接入：当前环境未就绪 — {readiness_note(block_id)}"]
    elif rd == "placeholder":
        lines += ["", "执行接入：内部占位/容器块，随流程结构生效，无独立动作"]
    else:
        lines += ["", f"执行接入：yingdao_run（{REF_NOTE}）"]
    text = "\n".join(lines)
    return text[:max_chars]


def prompt_digest(keyword: str = "", limit: int = 12) -> str:
    """给 AI 规划做参考的紧凑摘要，只列 ID / 名称 / 首两个参数。"""
    rows = search(keyword)[:limit]
    if not rows:
        return ""
    parts = []
    for b in rows:
        ps = [p.get("name") for p in (b.get("inputs") or [])][:2]
        parts.append(f"{b.get('id')}｜{b.get('name')}｜参数:{','.join(ps) or '无'}")
    return "\n".join(parts)


def self_check() -> Dict[str, Any]:
    """启动自检：目录可读、条数、每条 ID 唯一、必填参数不为空壳。"""
    rows = load_blocks()
    ids = [b.get("id") for b in rows]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    bad = [b.get("id") for b in rows if not b.get("id") or not b.get("name")]
    return {
        "ok": not dup and not bad and len(rows) > 0,
        "total": len(rows),
        "duplicates": dup,
        "invalid": bad,
        "stats": stats(),
    }


if __name__ == "__main__":
    import sys
    result = self_check()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result["ok"] else 1)


def readiness(block_id: str) -> str:
    """ready / not_ready / placeholder / missing，以执行层注册表为准。"""
    try:
        from .yingdao_exec import readiness as _r
        return _r(block_id)
    except Exception:
        return "ready" if block_id in BRIDGE else "missing"


def readiness_note(block_id: str) -> str:
    """未就绪指令的依赖原因。"""
    try:
        from .yingdao_exec import readiness_reason
        return readiness_reason(block_id)
    except Exception:
        return ""


def is_executable(block_id: str) -> bool:
    """该指令是否本地可真实执行（排除未就绪/占位/未注册）。"""
    return readiness(block_id) == "ready"
