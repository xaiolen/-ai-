# -*- coding: utf-8 -*-
"""小莹 CUA 动作协议：解析、规范化、校验、执行。

模型只输出 JSON，执行层必须再校验一次，避免坐标越界、缺字段、误点敏感按钮。
坐标统一 0-1000，相对当前截图；执行时再换算成屏幕绝对像素。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List

SENSITIVE_WORDS = ("支付", "付款", "提交订单", "转账", "退款", "删除", "发送", "确认支付")


class ActionError(ValueError):
    pass


def _balance_brackets(s: str) -> str:
    """模型输出被截断时，末尾缺多少闭合括号就补多少，尽量拼成可解析 JSON。"""
    stack: List[str] = []
    in_str = False
    esc = False
    for ch in s:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if stack:
                stack.pop()
    for op in reversed(stack):
        s += "}" if op == "{" else "]"
    return s


def _fix_bare_newlines(s: str) -> str:
    """JSON 字符串字面量里的真实换行转义成 \\n，避免裸换行导致解析失败。"""
    out: List[str] = []
    in_str = False
    esc = False
    for ch in s:
        if in_str:
            if esc:
                out.append(ch)
                esc = False
            elif ch == "\\":
                out.append(ch)
                esc = True
            elif ch == '"':
                out.append(ch)
                in_str = False
            elif ch in "\r\n":
                out.append("\\n")
            else:
                out.append(ch)
        else:
            if ch == '"':
                in_str = True
            out.append(ch)
    return "".join(out)


def _regex_extract(s: str) -> Dict[str, Any]:
    """最后兜底：括号/转义都救不回来时，按字段名把常见动作字段抠出来。"""
    data: Dict[str, Any] = {}

    def _str_field(key: str) -> None:
        m = re.search(r'"' + re.escape(key) + r'"\s*:\s*"((?:[^"\\]|\\.)*)"', s, re.S)
        if m:
            data[key] = m.group(1).encode("utf-8").decode("unicode_escape", errors="replace")

    for k in ("thought", "action", "target_text", "text", "key", "question", "result", "answer",
              "path", "content"):
        _str_field(k)
    for k in ("x", "y", "amount", "seconds"):
        m = re.search(r'"' + re.escape(k) + r'"\s*:\s*(-?\d+(?:\.\d+)?)', s)
        if m:
            data[k] = float(m.group(1))
    if "action" not in data:
        raise ActionError("模型返回的动作 JSON 无法识别")
    return data


def parse_json_loose(text: str) -> Dict[str, Any]:
    s = str(text or "").strip()
    s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
    s = s.replace("```", "").strip()
    try:
        data = json.loads(s)
    except Exception:
        data = None
    if data is None:
        m = re.search(r"\{[\s\S]*\}", s)
        cand = m.group(0) if m else s
        for variant in (cand, _fix_bare_newlines(cand), _balance_brackets(_fix_bare_newlines(cand))):
            try:
                data = json.loads(variant)
                break
            except Exception:
                continue
    if data is None:
        try:
            data = _regex_extract(s)
        except ActionError:
            raise ActionError("无法解析模型返回的动作 JSON（内容可能被输出长度截断）")
    if not isinstance(data, dict):
        raise ActionError("模型返回的不是 JSON 对象")
    return data


def _num(v: Any, name: str) -> float:
    try:
        n = float(v)
    except Exception:
        raise ActionError(f"{name} 必须是数字，实际 {v!r}")
    if n != n or n in (float("inf"), float("-inf")):
        raise ActionError(f"{name} 不是有限数字")
    return n


def _norm_action_name(action: str) -> str:
    a = str(action or "").strip().lower()
    aliases = {
        "input": "type", "type_text": "type", "doubleclick": "double_click",
        "rightclick": "right_click", "double": "double_click",
        "keypress": "key", "press": "key", "finish": "done",
    }
    return aliases.get(a, a)


ALLOWED = {
    "click", "double_click", "right_click", "type", "key", "hotkey",
    "scroll", "drag", "wait", "done", "ask", "write_file",
}


def normalize(data: Dict[str, Any]) -> Dict[str, Any]:
    """把老/新两种模型输出统一成一套动作结构。"""
    if not isinstance(data, dict):
        raise ActionError("动作必须是 JSON 对象")
    action = _norm_action_name(str(data.get("action") or ""))
    if action not in ALLOWED:
        raise ActionError(f"不支持的动作：{action or '(空)'}")

    out: Dict[str, Any] = {
        "thought": str(data.get("thought") or ""),
        "action": action,
        "params": {},
        "done": bool(data.get("done", False)),
        "answer": str(data.get("answer") or data.get("result") or ""),
        # 置信度是模型自报的“这一步有多确定”，不是装饰字段。
        # 缺失时保持 None，交给执行器按“无置信度”处理，绝不伪造 1.0。
        "confidence": None,
        "raw": data,
    }
    raw_conf = data.get("confidence", data.get("action_confidence"))
    if raw_conf is not None:
        out["confidence"] = max(0.0, min(1.0, _num(raw_conf, "confidence")))
    p = out["params"]

    # 兼容扁平字段：target_text / x / y / text / keys / amount / seconds
    if data.get("target_text"):
        p["target_text"] = str(data.get("target_text"))
    if data.get("x") is not None:
        p["x"] = _num(data.get("x"), "x")
    if data.get("y") is not None:
        p["y"] = _num(data.get("y"), "y")
    if data.get("text") is not None:
        p["text"] = str(data.get("text"))
    # 兼容模型常见的同义字段，避免 type 因字段名不同被判成“缺少 text”
    for _alias in ("content", "value", "input_text", "input_value", "string"):
        if data.get(_alias) is not None and "text" not in p:
            p["text"] = str(data.get(_alias))
    if data.get("key") is not None:
        p["key"] = str(data.get("key"))
    if data.get("keys") is not None:
        p["keys"] = data.get("keys")
    if data.get("press_enter") is not None:
        p["press_enter"] = bool(data.get("press_enter"))
    if data.get("amount") is not None:
        p["amount"] = _num(data.get("amount"), "amount")
    if data.get("seconds") is not None:
        p["seconds"] = _num(data.get("seconds"), "seconds")
    if data.get("question") is not None:
        p["question"] = str(data.get("question"))
    if data.get("path") is not None:
        p["path"] = str(data.get("path"))
    if data.get("content") is not None:
        p["content"] = str(data.get("content"))
    if data.get("result") is not None:
        out["answer"] = str(data.get("result"))
    if isinstance(data.get("params"), dict):
        for k, v in data["params"].items():
            if k in ("x", "y", "amount", "seconds"):
                p[k] = _num(v, k)
            else:
                p[k] = v

    if action in ("click", "double_click", "right_click"):
        has_xy = p.get("x") is not None and p.get("y") is not None
        if action == "click":
            if not has_xy and not p.get("target_text"):
                raise ActionError("click 需要 target_text 或 x/y")
        elif not has_xy:
            raise ActionError(f"{action} 需要 x/y")
    if action == "type":
        if "text" not in p:
            raise ActionError("type 需要 text")
        p["text"] = str(p["text"])
    if action == "write_file":
        if not str(p.get("path") or "").strip():
            raise ActionError("write_file 需要 path")
        if "content" not in p:
            raise ActionError("write_file 需要 content")
        p["path"] = str(p["path"]).strip()
        p["content"] = str(p["content"])
    if action == "key":
        p["key"] = str(p.get("key") or "enter")
    if action == "hotkey":
        keys = p.get("keys") or []
        if isinstance(keys, str):
            keys = [x.strip() for x in re.split(r"[+,]", keys) if x.strip()]
        if not isinstance(keys, list) or not keys:
            raise ActionError("hotkey 需要 keys 数组")
        p["keys"] = [str(x) for x in keys]
    if action == "scroll":
        p["amount"] = int(p.get("amount", -600))
    if action == "drag":
        for k in ("x1", "y1", "x2", "y2"):
            if p.get(k) is None:
                raise ActionError(f"drag 缺少 {k}")
            p[k] = _num(p[k], k)
    if action == "wait":
        p["seconds"] = max(0.2, min(10.0, float(p.get("seconds", 1.2))))
    if action == "done":
        out["done"] = True
    if action == "ask":
        p["question"] = str(p.get("question") or out["answer"] or "需要确认后继续")
    return out


def validate(action: Dict[str, Any]) -> List[str]:
    errs: List[str] = []
    if not isinstance(action, dict):
        return ["动作不是对象"]
    a = action.get("action")
    if a not in ALLOWED:
        return [f"动作不允许：{a}"]
    p = action.get("params") or {}
    for k in ("x", "y", "x1", "y1", "x2", "y2"):
        if k not in p:
            continue
        try:
            v = float(p[k])
        except (TypeError, ValueError):
            errs.append(f"{k} 不是数字：{p[k]!r}")
            continue
        if v != v or v in (float("inf"), float("-inf")) or not (0 <= v <= 1000):
            errs.append(f"{k}={p[k]} 超出 0-1000")
    if a == "type" and len(str(p.get("text", ""))) > 20000:
        errs.append("输入文本超过 20000 字符")
    if a == "write_file" and len(str(p.get("content", ""))) > 100000:
        errs.append("写入内容超过 100000 字符")
    c = action.get("confidence")
    if c is not None:
        try:
            c = float(c)
            if not (0.0 <= c <= 1.0):
                errs.append(f"confidence={c} 超出 0-1")
        except Exception:
            errs.append(f"confidence 不是数字：{action.get('confidence')!r}")
    return errs


def parse(raw: str) -> Dict[str, Any]:
    return normalize(parse_json_loose(raw))


def _safe_write_path(path: str) -> Path:
    home = Path.home().resolve()
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = home / "Desktop" / p
    p = p.resolve()
    blocked = ("windows", "program files", "system32", "programdata")
    low = str(p).lower()
    if any(b in low for b in blocked):
        raise ActionError("禁止写入系统/程序目录")
    if home != p and home not in p.parents:
        raise ActionError("写入路径超出用户目录范围")
    return p


def is_sensitive(action: Dict[str, Any]) -> bool:
    """动作是否可能造成不可逆副作用。

    以前只看 target_text，模型改用坐标点击“支付”按钮就能绕过去。
    这里把 thought 也纳入判断（带“不要/取消/勿”等否定词的句子不算），
    执行层仍然只把它当“需要人工确认”，不会直接执行。
    """
    if action.get("action") not in ("click", "double_click", "right_click"):
        return False
    p = action.get("params") or {}
    target = str(p.get("target_text") or "")
    question = str(p.get("question") or "")
    if any(w in target for w in SENSITIVE_WORDS) or any(w in question for w in SENSITIVE_WORDS):
        return True
    thought = str(action.get("thought") or "")
    if any(w in thought for w in SENSITIVE_WORDS):
        # “不要点支付”“取消发送”不是风险动作。
        if not any(w in thought for w in ("不要", "别", "勿", "取消", "避免", "不能")):
            return True
    return False


def execute(action: Dict[str, Any], engine: Any, shot: Any = None,
            dry_run: bool = False, allow_sensitive: bool = False) -> Dict[str, Any]:
    """执行一个已校验动作。engine 需提供 smart_click_text/click_xy/input_text/hotkey/press/scroll。
    allow_sensitive=False 时，敏感点击只返回 ask，不执行；这是执行层最后一道闸。
    """
    errs = validate(action)
    if errs:
        return {"status": "failed", "reason": "；".join(errs)}
    if is_sensitive(action) and not allow_sensitive:
        target = str((action.get("params") or {}).get("target_text") or "")
        return {"status": "ask", "reason": f"敏感目标「{target}」需要人工确认"}
    a = action["action"]
    p = action.get("params") or {}
    if a == "done":
        return {"status": "success", "method": "done", "result": action.get("answer", ""), "dry_run": dry_run}
    if a == "ask":
        return {"status": "ask", "reason": p.get("question", "需要确认")}
    if a == "write_file":
        if dry_run:
            return {"status": "success", "method": "dry_run", "action": a, "params": p}
        try:
            fpath = _safe_write_path(str(p.get("path") or ""))
            fpath.parent.mkdir(parents=True, exist_ok=True)
            fpath.write_text(str(p.get("content") or ""), encoding="utf-8")
            return {"status": "success", "method": "write_file", "path": str(fpath)}
        except ActionError:
            raise
        except Exception as e:
            return {"status": "failed", "reason": str(e)}
    if dry_run:
        return {"status": "success", "method": "dry_run", "action": a, "params": p}
    if a == "click":
        if p.get("target_text"):
            r = engine.smart_click_text(str(p["target_text"]))
            if r.get("status") == "success":
                return r
        if p.get("x") is None or p.get("y") is None:
            return {"status": "failed", "reason": "缺少坐标"}
        x, y = shot.norm_to_abs(float(p["x"]), float(p["y"])) if shot else (p["x"], p["y"])
        return engine.click_xy(x, y)
    if a == "double_click":
        x, y = shot.norm_to_abs(float(p["x"]), float(p["y"])) if shot else (p["x"], p["y"])
        try:
            import pyautogui
            pyautogui.doubleClick(int(x), int(y))
            return {"status": "success", "method": "double_click", "pos": [int(x), int(y)]}
        except Exception as e:
            return {"status": "failed", "reason": str(e)}
    if a == "right_click":
        x, y = shot.norm_to_abs(float(p["x"]), float(p["y"])) if shot else (p["x"], p["y"])
        try:
            import pyautogui
            pyautogui.rightClick(int(x), int(y))
            return {"status": "success", "method": "right_click", "pos": [int(x), int(y)]}
        except Exception as e:
            return {"status": "failed", "reason": str(e)}
    if a == "type":
        placed = True
        if p.get("target_text"):
            placed = engine.smart_click_text(str(p["target_text"]))
            if placed.get("status") != "success":
                return {"status": "failed", "reason": f"输入框未定位：{placed.get('reason', p['target_text'])}"}
        elif p.get("x") is not None and p.get("y") is not None:
            x, y = shot.norm_to_abs(float(p["x"]), float(p["y"])) if shot else (p["x"], p["y"])
            placed = engine.click_xy(x, y)
            if placed.get("status") != "success":
                return {"status": "failed", "reason": f"输入框点击失败：{placed.get('reason', '')}"}
        if not placed:
            return {"status": "failed", "reason": "输入框未定位"}
        time.sleep(0.2)
        try:
            return engine.input_text(str(p.get("text", "")), press_enter=bool(p.get("press_enter")))
        except TypeError:
            if p.get("press_enter"):
                engine.input_text(str(p.get("text", "")))
                return engine.press("enter")
            return engine.input_text(str(p.get("text", "")))
    if a == "key":
        return engine.press(str(p.get("key", "enter")))
    if a == "hotkey":
        return engine.hotkey([str(k) for k in p.get("keys", [])])
    if a == "scroll":
        return engine.scroll(int(p.get("amount", -600)))
    if a == "drag":
        try:
            import pyautogui
            if shot:
                x1, y1 = shot.norm_to_abs(float(p["x1"]), float(p["y1"]))
                x2, y2 = shot.norm_to_abs(float(p["x2"]), float(p["y2"]))
            else:
                x1, y1, x2, y2 = p["x1"], p["y1"], p["x2"], p["y2"]
            pyautogui.moveTo(x1, y1)
            pyautogui.dragTo(x2, y2, duration=0.7)
            return {"status": "success", "method": "drag"}
        except Exception as e:
            return {"status": "failed", "reason": str(e)}
    if a == "wait":
        time.sleep(float(p.get("seconds", 1.2)))
        return {"status": "success", "method": "wait"}
    return {"status": "failed", "reason": f"未实现动作：{a}"}
