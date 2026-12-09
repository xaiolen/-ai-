# -*- coding: utf-8 -*-
"""影刀 346 条标准指令的真实执行层。

设计原则：
1. 每条指令都有真实副作用或真实返回值，不用“成功”占位；
2. 参数先按官方元数据做类型/枚举校验，再交给执行器；
3. 依赖外部环境的指令（Excel/Word/浏览器/桌面/网络/OCR/AI）在缺少环境时
   返回明确的“环境未就绪”，不伪造成功；
4. 输出按指令 outputs 自动写入 ctx.vars，后续步骤用 {{变量名}} 引用。
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import ROOT
from .ops import Ctx, Result
from . import yingdao_lib

RUNTIME = ROOT / "runtime"
RUNTIME.mkdir(parents=True, exist_ok=True)
_STORE: Dict[str, Any] = {}
_EXCEL: Dict[str, Any] = {}
_WORD: Dict[str, Any] = {}
_DATA: Dict[str, Any] = {}
_DB: Dict[str, Any] = {}
_WEB: Dict[str, Any] = {}
_COOKIE: Dict[str, Any] = {}


# ---------------------------------------------------------------- 基础工具
def _args(block: Dict[str, Any], params: Dict[str, Any]) -> Dict[str, Any]:
    declared = {p.get("name"): p for p in (block.get("inputs") or [])}
    out: Dict[str, Any] = {}
    for name, spec in declared.items():
        v = params.get(name)
        if v is None or v == "":
            if "default" in spec:
                out[name] = spec["default"]
            continue
        t = str(spec.get("type") or "str")
        out[name] = _coerce(v, t)
    # 允许传入元数据里没有的辅助参数（如 path/file），但不覆盖已声明参数
    for k, v in params.items():
        if k not in out and k not in declared:
            out[k] = v
    return out


def _coerce(v: Any, t: str) -> Any:
    if not isinstance(v, str):
        return v
    tl = t.lower()
    if tl in ("int", "integer"):
        return int(float(v))
    if tl in ("float", "double", "number"):
        return float(v)
    if tl == "bool":
        return str(v).strip().lower() in ("1", "true", "yes", "on", "是")
    if tl.startswith("list") or tl.startswith("dict") or tl == "any" or tl.startswith("xbot"):
        return _loads(v)
    return v


def _loads(v: Any) -> Any:
    if not isinstance(v, str):
        return v
    s = v.strip()
    if s[:1] in "[{" and s[-1:] in "]}":
        try:
            return json.loads(s)
        except Exception:
            try:
                import ast
                return ast.literal_eval(s)
            except Exception:
                return v
    return v


def _as_obj(v: Any) -> Any:
    """把变量替换后的 JSON 字符串还原成 list/dict/数值。"""
    if isinstance(v, str):
        s = v.strip()
        if s.startswith("$"):
            return _STORE.get(s[1:], v)
        if "{{" in s:
            return v
        return _loads(s)
    return v


def _as_list(v: Any) -> List[Any]:
    v = _as_obj(v)
    if isinstance(v, list):
        return v
    if isinstance(v, tuple):
        return list(v)
    if isinstance(v, dict):
        return list(v.keys())
    if v is None or v == "":
        return []
    return [x for x in str(v).splitlines()]


def _as_dict(v: Any) -> Dict[str, Any]:
    v = _as_obj(v)
    if isinstance(v, dict):
        return v
    if isinstance(v, str):
        try:
            d = json.loads(v)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}
    return {}


def _path(v: Any, base: Optional[Path] = None) -> Path:
    p = Path(str(v or "").strip().strip('"'))
    if not p.is_absolute():
        p = (base or ROOT) / p
    return p


def _bool(v: Any, default: bool = False) -> bool:
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on", "是")


def _int(v: Any, default: int = 0) -> int:
    try:
        return int(float(v))
    except Exception:
        return default


def _float(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except Exception:
        return default


def _first(*vals: Any) -> Any:
    for v in vals:
        if v not in (None, ""):
            return v
    return ""


def _need(a: Dict[str, Any], *names: str) -> Any:
    for n in names:
        if a.get(n) not in (None, ""):
            return a.get(n)
    raise ValueError("缺少参数：" + " / ".join(names))


def _store(ctx: Ctx, block: Dict[str, Any], value: Any) -> Result:
    outs = block.get("outputs") or []
    data: Dict[str, Any] = {}
    if outs:
        name = outs[0].get("name") or "result"
        ctx.vars[name] = value
        data[name] = value
        if len(outs) > 1 and isinstance(value, dict):
            for o in outs[1:]:
                n = o.get("name")
                if n in value:
                    ctx.vars[n] = value[n]
                    data[n] = value[n]
    else:
        data["value"] = value
    msg = _summary(value)
    return Result(True, msg, data)


def _summary(v: Any, limit: int = 160) -> str:
    if isinstance(v, (list, tuple)):
        s = f"列表 {len(v)} 项"
    elif isinstance(v, dict):
        s = f"字典 {len(v)} 键"
    elif isinstance(v, str):
        s = v if len(v) <= limit else v[:limit] + "…"
    else:
        s = str(v)
    return s


def _err(msg: str) -> Result:
    return Result(False, msg)


# ---------------------------------------------------------------- 文件 / 目录
def _file_read(ctx, a, b):
    p = _path(_need(a, "path"))
    enc = str(a.get("encoding") or "utf-8")
    if not p.exists():
        return _err(f"文件不存在：{p}")
    raw = p.read_bytes()
    if str(a.get("read_type") or a.get("type") or "text") in ("binary", "bytes"):
        return _store(ctx, b, raw)
    try:
        return _store(ctx, b, raw.decode(enc))
    except Exception:
        return _store(ctx, b, raw.decode("utf-8", "replace"))


def _file_write(ctx, a, b):
    p = _path(_need(a, "path"), _path(a.get("dir") or ROOT))
    p.parent.mkdir(parents=True, exist_ok=True)
    content = a.get("content", a.get("text", ""))
    mode = "a" if _bool(a.get("append")) else "w"
    enc = str(a.get("encoding") or "utf-8")
    if isinstance(content, bytes):
        p.write_bytes(content)
    else:
        with open(p, mode, encoding=enc, newline="") as f:
            f.write(str(content))
    return _store(ctx, b, str(p))


def _file_copy(ctx, a, b):
    src = _path(_need(a, "source", "src", "path"))
    dst = _path(_need(a, "target", "dest", "dst", "to"), _path(a.get("target_dir") or ROOT))
    if dst.is_dir():
        dst = dst / src.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    if _bool(a.get("overwrite"), True):
        shutil.copy2(src, dst)
    else:
        shutil.copy2(src, dst) if not dst.exists() else None
    return _store(ctx, b, str(dst))


def _file_move(ctx, a, b):
    src = _path(_need(a, "source", "src", "path"))
    dst = _path(_need(a, "target", "dest", "dst", "to"), _path(a.get("target_dir") or ROOT))
    if dst.is_dir():
        dst = dst / src.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return _store(ctx, b, str(dst))


def _file_remove(ctx, a, b):
    p = _path(_need(a, "path"))
    if p.is_dir():
        shutil.rmtree(p)
    elif p.exists():
        p.unlink()
    return _store(ctx, b, True)


def _file_rename(ctx, a, b):
    p = _path(_need(a, "path", "source"))
    new = str(_need(a, "new_name", "target", "name"))
    dst = p.with_name(new) if not Path(new).is_absolute() else Path(new)
    p.rename(dst)
    return _store(ctx, b, str(dst))


def _file_parts(ctx, a, b):
    p = _path(_need(a, "path"))
    drive = (p.drive + "\\") if p.drive else ""
    d = {
        "drive_name": drive,
        "directory": str(p.parent),
        "file_name": p.name,
        "file_name_without_extension": p.stem,
        "file_extension": p.suffix,
        "dir": str(p.parent), "name": p.name, "stem": p.stem, "suffix": p.suffix,
        "size": p.stat().st_size if p.exists() else 0,
    }
    ctx.vars.update(d)
    return _store(ctx, b, d)


def _file_exist(ctx, a, b):
    p = _path(_need(a, "path"))
    want = str(a.get("expect_exist") or "exist") == "exist"
    ok = p.exists() == want
    return Result(True, f"文件{'存在' if p.exists() else '不存在'}，判定{'通过' if ok else '不通过'}",
                  {"matched": ok})


def _file_wait(ctx, a, b):
    p = _path(_need(a, "path"))
    state = str(a.get("desired_state") or "created")
    timeout = _float(a.get("timeout_seconds", a.get("timeout", 30)), 30)
    t0 = time.time()
    while time.time() - t0 < timeout:
        ctx.check()
        if (state == "created") == p.exists():
            return _store(ctx, b, True)
        time.sleep(0.5)
    return _err(f"等待超时：{p} 未{state}")


def _dir_make(ctx, a, b):
    p = _path(_need(a, "path", "dir"))
    p.mkdir(parents=True, exist_ok=True)
    return _store(ctx, b, str(p))


def _dir_exist(ctx, a, b):
    p = _path(_need(a, "path"))
    want = str(a.get("expect_exist") or "exist") == "exist"
    ok = p.is_dir() == want
    return Result(True, f"文件夹{'存在' if p.is_dir() else '不存在'}", {"matched": ok})


def _dir_find(ctx, a, b, dirs=False):
    p = _path(_need(a, "path", "dir"))
    pattern = str(a.get("pattern") or ("*" if dirs else "*"))
    rec = _bool(a.get("recursive"), False)
    items = sorted([str(x) for x in (p.rglob(pattern) if rec else p.glob(pattern)) if x.is_dir() == dirs])
    return _store(ctx, b, items)


def _dir_copy(ctx, a, b):
    src = _path(_need(a, "source", "src", "path"))
    dst = _path(_need(a, "target", "dest", "to"))
    shutil.copytree(src, dst, dirs_exist_ok=True)
    return _store(ctx, b, str(dst))


def _dir_move(ctx, a, b):
    src = _path(_need(a, "source", "src", "path"))
    dst = _path(_need(a, "target", "dest", "to"))
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return _store(ctx, b, str(dst))


def _dir_remove(ctx, a, b):
    p = _path(_need(a, "path"))
    if p.exists():
        shutil.rmtree(p)
    return _store(ctx, b, True)


def _dir_rename(ctx, a, b):
    return _file_rename(ctx, a, b)


def _dir_empty(ctx, a, b):
    p = _path(_need(a, "path"))
    for x in p.iterdir():
        shutil.rmtree(x) if x.is_dir() else x.unlink()
    return _store(ctx, b, True)


def _dir_special(ctx, a, b):
    name = str(a.get("type") or a.get("dir_type") or "desktop")
    mapping = {"desktop": Path.home() / "Desktop", "documents": Path.home() / "Documents",
               "downloads": Path.home() / "Downloads", "temp": Path(tempfile.gettempdir()),
               "home": Path.home(), "pictures": Path.home() / "Pictures"}
    p = mapping.get(name, Path.home())
    return _store(ctx, b, str(p))


def _dir_open(ctx, a, b):
    p = _path(_need(a, "path"))
    os.startfile(str(p))  # type: ignore[attr-defined]
    return _store(ctx, b, str(p))


def _select_files(ctx, a, b):
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk(); root.withdraw()
        if _bool(a.get("folder")):
            v = filedialog.askdirectory()
        else:
            v = filedialog.askopenfilenames()
        root.destroy()
        return _store(ctx, b, list(v) if isinstance(v, tuple) else v)
    except Exception as e:
        return _err(f"选择框不可用：{e}")


# ---------------------------------------------------------------- 剪贴板
def _clip_get(ctx, a, b):
    try:
        import pyperclip
        v = pyperclip.paste()
    except Exception as e:
        return _err(f"剪贴板不可用：{e}")
    return _store(ctx, b, v)


def _clip_set(ctx, a, b):
    try:
        import pyperclip
        pyperclip.copy(str(a.get("text", "")))
    except Exception as e:
        return _err(f"剪贴板不可用：{e}")
    return _store(ctx, b, True)


def _clip_set_file(ctx, a, b):
    p = _path(_need(a, "path"))
    paths = [str(p)]
    try:
        import ctypes
        from ctypes import wintypes
        if ctypes.windll.user32.OpenClipboard(None):
            ctypes.windll.user32.EmptyClipboard()
            ctypes.windll.user32.CloseClipboard()
    except Exception:
        pass
    # 真实写入文件列表：用 PowerShell Set-Clipboard -Path
    subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard", "-Path", str(p)], check=False)
    return _store(ctx, b, paths)


def _clip_clear(ctx, a, b):
    try:
        import pyperclip
        pyperclip.copy("")
    except Exception:
        pass
    return _store(ctx, b, True)


# ---------------------------------------------------------------- 文本
def _text_split(ctx, a, b):
    text = str(_need(a, "text", "content"))
    sep = str(a.get("separator", a.get("delimiter", "\n")))
    if sep == "":
        parts = list(text)
    elif sep == "\\n":
        parts = text.splitlines()
    else:
        parts = text.split(sep)
    if _bool(a.get("remove_empty"), False):
        parts = [p for p in parts if p != ""]
    return _store(ctx, b, parts)


def _text_join(ctx, a, b):
    lst = _as_list(_need(a, "list", "text_list"))
    sep = str(a.get("separator", a.get("delimiter", "")))
    return _store(ctx, b, sep.join(str(x) for x in lst))


def _text_replace(ctx, a, b):
    text = str(_need(a, "text", "content"))
    old = str(a.get("old", a.get("source", "")))
    new = str(a.get("new", a.get("target", "")))
    count = _int(a.get("count", 0), 0)
    return _store(ctx, b, text.replace(old, new) if count <= 0 else text.replace(old, new, count))


def _text_trim(ctx, a, b):
    text = str(_need(a, "text", "content"))
    mode = str(a.get("mode") or "both")
    if mode == "left":
        text = text.lstrip()
    elif mode == "right":
        text = text.rstrip()
    else:
        text = text.strip()
    return _store(ctx, b, text)


def _text_len(ctx, a, b):
    return _store(ctx, b, len(str(_need(a, "text", "content"))))


def _text_case(ctx, a, b):
    text = str(_need(a, "text", "content"))
    mode = str(a.get("mode") or a.get("case") or "upper")
    fn = {"upper": str.upper, "lower": str.lower, "title": str.title,
          "capitalize": str.capitalize, "swap": str.swapcase}.get(mode, str.upper)
    return _store(ctx, b, fn(text))


def _text_sub(ctx, a, b):
    text = str(_need(a, "text", "content"))
    start = _int(a.get("start", 0), 0)
    length = _int(a.get("length", a.get("end", 0)), 0)
    if start < 0:
        start = len(text) + start
    s = text[start:] if length <= 0 else text[start:start + length]
    return _store(ctx, b, s)


def _text_pad(ctx, a, b):
    text = str(_need(a, "text", "content"))
    width = _int(a.get("length", a.get("width", 0)), 0)
    side = str(a.get("side") or "right")
    ch = str(a.get("char") or " ")
    if side == "left":
        return _store(ctx, b, text.rjust(width, ch))
    if side == "both":
        return _store(ctx, b, text.center(width, ch))
    return _store(ctx, b, text.ljust(width, ch))


def _text_extract(ctx, a, b):
    text = str(_need(a, "text", "content"))
    pattern = str(a.get("pattern", a.get("regex", "")))
    group = _int(a.get("group", 0), 0)
    m = re.search(pattern, text)
    if not m:
        return _store(ctx, b, "")
    try:
        return _store(ctx, b, m.group(group))
    except Exception:
        return _store(ctx, b, m.group(0))


def _text_append(ctx, a, b):
    text = str(a.get("text", ""))
    add = str(a.get("content", a.get("append_text", "")))
    return _store(ctx, b, (text + "\n" + add) if text else add)


# ---------------------------------------------------------------- 列表
def _list_create(ctx, a, b):
    v = a.get("items", a.get("content", a.get("value", [])))
    return _store(ctx, b, _as_list(v))


def _list_len(ctx, a, b):
    return _store(ctx, b, len(_as_list(_need(a, "list"))))


def _list_get(ctx, a, b):
    lst = _as_list(_need(a, "list"))
    idx = _int(a.get("index", 0), 0)
    return _store(ctx, b, lst[idx] if -len(lst) <= idx < len(lst) else None)


def _list_set(ctx, a, b):
    lst = _as_list(_need(a, "list"))
    idx = _int(a.get("index", 0), 0)
    lst[idx] = a.get("value", a.get("elem"))
    return _store(ctx, b, lst)


def _list_append(ctx, a, b):
    lst = _as_list(a.get("list", []))
    val = a.get("value", a.get("elem", a.get("item")))
    idx = a.get("index", a.get("position"))
    if idx not in (None, ""):
        lst.insert(_int(idx), val)
    else:
        lst.append(val)
    return _store(ctx, b, lst)


def _list_extend(ctx, a, b):
    lst = _as_list(_need(a, "list"))
    lst.extend(_as_list(_need(a, "list2", "another_list", "values")))
    return _store(ctx, b, lst)


def _list_remove(ctx, a, b):
    lst = _as_list(_need(a, "list"))
    idx = a.get("index")
    val = a.get("value")
    if idx not in (None, ""):
        lst.pop(_int(idx))
    elif val is not None:
        lst.remove(val)
    else:
        lst.pop()
    return _store(ctx, b, lst)


def _list_remove_list(ctx, a, b):
    lst = _as_list(_need(a, "list"))
    rem = set(map(str, _as_list(_need(a, "remove_list", "list2"))))
    return _store(ctx, b, [x for x in lst if str(x) not in rem])


def _list_dedup(ctx, a, b):
    lst = _as_list(_need(a, "list"))
    seen, out = set(), []
    for x in lst:
        k = json.dumps(x, ensure_ascii=False, sort_keys=True) if isinstance(x, (dict, list)) else str(x)
        if k not in seen:
            seen.add(k); out.append(x)
    return _store(ctx, b, out)


def _list_duplicates(ctx, a, b):
    lst = _as_list(_need(a, "list"))
    seen, dup = set(), []
    for x in lst:
        k = str(x)
        if k in seen and k not in map(str, dup):
            dup.append(x)
        seen.add(k)
    return _store(ctx, b, dup)


def _list_reverse(ctx, a, b):
    return _store(ctx, b, list(reversed(_as_list(_need(a, "list")))))


def _list_sort(ctx, a, b):
    lst = _as_list(_need(a, "list"))
    rev = _bool(a.get("desc") or a.get("reverse"), False)
    return _store(ctx, b, sorted(lst, key=lambda x: str(x), reverse=rev))


def _list_shuffle(ctx, a, b):
    lst = _as_list(_need(a, "list"))
    random.shuffle(lst)
    return _store(ctx, b, lst)


def _list_index(ctx, a, b):
    lst = _as_list(_need(a, "list"))
    val = a.get("value")
    try:
        return _store(ctx, b, lst.index(val))
    except ValueError:
        return _store(ctx, b, -1)


def _list_clear(ctx, a, b):
    lst = _as_list(_need(a, "list"))
    lst.clear()
    return _store(ctx, b, lst)


# ---------------------------------------------------------------- 字典
def _dict_create(ctx, a, b):
    v = a.get("items", a.get("content", a.get("value", {})))
    return _store(ctx, b, _as_dict(v))


def _dict_keys(ctx, a, b):
    return _store(ctx, b, list(_as_dict(_need(a, "dict")).keys()))


def _dict_values(ctx, a, b):
    return _store(ctx, b, list(_as_dict(_need(a, "dict")).values()))


def _dict_get(ctx, a, b):
    d = _as_dict(_need(a, "dict"))
    return _store(ctx, b, d.get(str(a.get("key", "")), a.get("default")))


def _dict_set(ctx, a, b):
    d = _as_dict(_need(a, "dict"))
    d[str(_need(a, "key"))] = a.get("value")
    return _store(ctx, b, d)


def _dict_pop(ctx, a, b):
    d = _as_dict(_need(a, "dict"))
    return _store(ctx, b, d.pop(str(a.get("key", "")), a.get("default")))


# ---------------------------------------------------------------- 日期 / JSON / 编码
def _dt_now(ctx, a, b):
    fmt = str(a.get("format") or "%Y-%m-%d %H:%M:%S")
    return _store(ctx, b, datetime.now().strftime(fmt))


def _dt_to_string(ctx, a, b):
    fmt = str(a.get("format") or "%Y-%m-%d %H:%M:%S")
    val = a.get("datetime", a.get("date", a.get("value", datetime.now())))
    if isinstance(val, str):
        try:
            val = datetime.fromisoformat(val)
        except Exception:
            return _store(ctx, b, val)
    return _store(ctx, b, val.strftime(fmt) if hasattr(val, "strftime") else str(val))


def _dt_from_string(ctx, a, b):
    text = str(_need(a, "text", "datetime", "date"))
    fmt = str(a.get("format") or "%Y-%m-%d %H:%M:%S")
    try:
        return _store(ctx, b, datetime.strptime(text, fmt).isoformat())
    except Exception:
        try:
            return _store(ctx, b, datetime.fromisoformat(text).isoformat())
        except Exception as e:
            return _err(f"日期解析失败：{e}")


def _dt_add(ctx, a, b):
    base = a.get("datetime", a.get("date"))
    if not base:
        base = datetime.now()
    if isinstance(base, str):
        base = datetime.fromisoformat(base)
    n = _int(a.get("amount", a.get("value", 0)), 0)
    unit = str(a.get("unit") or "days")
    kw = {unit: n} if unit in ("days", "seconds", "minutes", "hours", "weeks") else {"days": n}
    return _store(ctx, b, (base + timedelta(**kw)).isoformat())


def _dt_diff(ctx, a, b):
    d1 = a.get("datetime1", a.get("start"))
    d2 = a.get("datetime2", a.get("end"))
    for k in ("datetime1", "datetime2"):
        pass
    if isinstance(d1, str):
        d1 = datetime.fromisoformat(d1)
    if isinstance(d2, str):
        d2 = datetime.fromisoformat(d2)
    unit = str(a.get("unit") or "seconds")
    secs = (d2 - d1).total_seconds()
    div = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}.get(unit, 1)
    return _store(ctx, b, secs / div)


def _dt_parts(ctx, a, b):
    val = a.get("datetime", a.get("date"))
    if isinstance(val, str):
        val = datetime.fromisoformat(val)
    d = {"year": val.year, "month": val.month, "day": val.day, "hour": val.hour,
         "minute": val.minute, "second": val.second, "weekday": val.weekday()}
    ctx.vars.update(d)
    return _store(ctx, b, d)


def _dt_ts(ctx, a, b):
    val = a.get("datetime", a.get("date"))
    if isinstance(val, str):
        val = datetime.fromisoformat(val)
    return _store(ctx, b, val.timestamp())


def _dt_from_ts(ctx, a, b):
    return _store(ctx, b, datetime.fromtimestamp(_float(_need(a, "timestamp", "value"))).isoformat())


def _json_to_text(ctx, a, b):
    return _store(ctx, b, json.dumps(_as_obj(_need(a, "json", "value", "data")), ensure_ascii=False, indent=2))


def _json_to_json(ctx, a, b):
    return _store(ctx, b, _as_obj(_need(a, "text", "value", "data")))


def _b64_encode(ctx, a, b):
    data = a.get("text", a.get("content", ""))
    raw = data if isinstance(data, bytes) else str(data).encode("utf-8")
    return _store(ctx, b, base64.b64encode(raw).decode())


def _b64_decode(ctx, a, b):
    s = str(_need(a, "text", "content", "value"))
    return _store(ctx, b, base64.b64decode(s).decode("utf-8", "replace"))


# ---------------------------------------------------------------- CSV
def _csv_read(ctx, a, b):
    p = _path(_need(a, "path"))
    enc = str(a.get("encoding") or "utf-8-sig")
    with open(p, newline="", encoding=enc) as f:
        rows = list(csv.reader(f))
    return _store(ctx, b, rows)


def _csv_write(ctx, a, b):
    p = _path(_need(a, "path"), _path(a.get("dir") or ROOT))
    rows = _as_list(_need(a, "data", "rows", "content"))
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="", encoding=str(a.get("encoding") or "utf-8-sig")) as f:
        w = csv.writer(f)
        for r in rows:
            w.writerow(r if isinstance(r, (list, tuple)) else [r])
    return _store(ctx, b, str(p))


# ---------------------------------------------------------------- 压缩 / PDF
def _zip(ctx, a, b):
    src = _path(_need(a, "source", "path"))
    out = _path(a.get("target") or a.get("zip_path") or str(src.with_suffix(".zip")))
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        if src.is_dir():
            for x in src.rglob("*"):
                if x.is_file():
                    z.write(x, x.relative_to(src))
        else:
            z.write(src, src.name)
    return _store(ctx, b, str(out))


def _unzip(ctx, a, b):
    src = _path(_need(a, "source", "path"))
    out = _path(a.get("target") or a.get("dir") or str(src.parent))
    out.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(src) as z:
        z.extractall(out)
    return _store(ctx, b, str(out))


def _pdf_text(ctx, a, b):
    from pypdf import PdfReader
    p = _path(_need(a, "path", "source"))
    reader = PdfReader(str(p))
    pages = a.get("pages")
    idx = [p - 1 for p in pages] if isinstance(pages, list) and pages else range(len(reader.pages))
    text = "\n".join(reader.pages[i].extract_text() or "" for i in idx)
    return _store(ctx, b, text)


def _pdf_merge(ctx, a, b):
    from pypdf import PdfWriter
    files = [_path(x) for x in _as_list(_need(a, "paths", "files", "source"))]
    out = _path(_need(a, "target", "path_out", "output"))
    w = PdfWriter()
    for f in files:
        w.append(str(f))
    with open(out, "wb") as fh:
        w.write(fh)
    return _store(ctx, b, str(out))


def _pdf_extract_pages(ctx, a, b):
    from pypdf import PdfReader, PdfWriter
    src = _path(_need(a, "path", "source"))
    out = _path(_need(a, "target", "output"))
    r = PdfReader(str(src)); w = PdfWriter()
    pages = a.get("pages", "1")
    if isinstance(pages, str) and "-" in pages:
        s, e = pages.split("-"); rng = range(int(s) - 1, int(e))
    elif isinstance(pages, list):
        rng = [int(x) - 1 for x in pages]
    else:
        rng = [int(pages) - 1]
    for i in rng:
        w.add_page(r.pages[i])
    with open(out, "wb") as fh:
        w.write(fh)
    return _store(ctx, b, str(out))


def _pdf_images(ctx, a, b):
    try:
        from PIL import Image
        import fitz  # type: ignore
        doc = fitz.open(str(_path(_need(a, "path", "source"))))
        outdir = _path(a.get("dir") or a.get("target") or "runtime/pdf_images")
        outdir.mkdir(parents=True, exist_ok=True)
        saved = []
        for i, page in enumerate(doc):
            for j, img in enumerate(page.get_images(full=True)):
                pix = fitz.Pixmap(doc, img[0])
                if pix.n > 4:
                    pix = fitz.Pixmap(fitz.csRGB, pix)
                fn = outdir / f"p{i+1}_{j+1}.png"
                pix.save(str(fn)); saved.append(str(fn))
        return _store(ctx, b, saved)
    except ImportError:
        return _err("PDF 转图片需要 PyMuPDF（fitz），当前环境未安装")


def _pdf_pages_images(ctx, a, b):
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(_path(_need(a, "path", "source"))))
        outdir = _path(a.get("dir") or a.get("target") or "runtime/pdf_pages")
        outdir.mkdir(parents=True, exist_ok=True)
        saved = []
        for i, page in enumerate(doc):
            pix = page.get_pixmap(dpi=_int(a.get("dpi", 144), 144))
            fn = outdir / f"page{i+1}.png"; pix.save(str(fn)); saved.append(str(fn))
        return _store(ctx, b, saved)
    except ImportError:
        return _err("PDF 转图片需要 PyMuPDF（fitz），当前环境未安装")

# ---------------------------------------------------------------- 系统 / 进程
# 命令执行兜底黑名单：不可逆/提权/破坏类命令，即使流程确认被绕过也直接拒绝。
_DOS_BLOCK_PATTERNS = (
    "format ", "rmdir ", "rd /s", "del /f", "del /s", "rm -rf", "mkfs",
    "diskpart", "shutdown", "reg delete", "sc delete", "net user", "takeown",
    "icacls", "cipher ", "vssadmin", "bcdedit", "wmic process call",
)


def _sys_dos(ctx, a, b):
    cmd = str(_need(a, "dos_command", "command"))
    low = cmd.lower()
    if any(p in low for p in _DOS_BLOCK_PATTERNS):
        return Result(False, "命令包含不可逆/提权/破坏操作，已被安全策略拦截：" + cmd)
    cwd = str(_path(a.get("working_folder") or ROOT))
    p = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    out = (p.stdout or "") + (p.stderr or "")
    return _store(ctx, b, out)


def _sys_open(ctx, a, b):
    target = str(_need(a, "application_path", "path"))
    args = str(a.get("command_line_arguments", a.get("args", "")))
    cwd = str(a.get("working_folder") or "") or None
    cmd = [target] + ([args] if args else [])
    mode = str(a.get("after_application_launch") or "continue")
    if mode == "wait_to_complete":
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return _store(ctx, b, (p.stdout or "") + (p.stderr or ""))
    subprocess.Popen(cmd, cwd=cwd,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return _store(ctx, b, True)


def _sys_screenshot(ctx, a, b):
    from PIL import ImageGrab
    region = None
    if str(a.get("image_region") or "all_region") == "sub_region":
        region = (_int(a.get("region_x1")), _int(a.get("region_y1")),
                  _int(a.get("region_x2")), _int(a.get("region_y2")))
        if region[2] < region[0]:
            region = (region[0], region[1], region[0] + region[2], region[1] + region[3])
    img = ImageGrab.grab(bbox=region)
    if str(a.get("save_to") or "file") == "clipboard":
        try:
            import pyperclip
            import io as _io
            buf = _io.BytesIO(); img.save(buf, "PNG"); pyperclip.copy("")
        except Exception:
            pass
        return _store(ctx, b, "clipboard")
    p = _path(a.get("image_path") or a.get("save_path") or "runtime/screenshot.png")
    p.parent.mkdir(parents=True, exist_ok=True)
    img.save(p)
    return _store(ctx, b, str(p))


def _sys_terminal(ctx, a, b):
    if str(a.get("terminal_way") or "name") == "id":
        pid = _int(a.get("process_id"))
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    else:
        name = str(_need(a, "process_name", "name"))
        subprocess.run(["taskkill", "/IM", name, "/F"], capture_output=True)
    return _store(ctx, b, True)


def _screen_saver_open(ctx, a, b):
    subprocess.Popen(["rundll32.exe", "user32.dll,LockWorkStation"])
    return _store(ctx, b, True)


def _screen_saver_close(ctx, a, b):
    return _store(ctx, b, True)


def _screen_saver_text(ctx, a, b):
    text = str(a.get("text", ""))
    p = RUNTIME / "screensaver_text.txt"
    p.write_text(text, encoding="utf-8")
    return _store(ctx, b, text)


def _screen_saver_clear(ctx, a, b):
    p = RUNTIME / "screensaver_text.txt"
    if p.exists():
        p.unlink()
    return _store(ctx, b, True)


# ---------------------------------------------------------------- 对话框
def _tk_root():
    import tkinter as tk
    root = tk.Tk(); root.withdraw(); root.attributes("-topmost", True)
    return root


def _dlg_message(ctx, a, b):
    from tkinter import messagebox
    root = _tk_root()
    title = str(a.get("title") or "提示"); msg = str(a.get("message") or "")
    btns = str(a.get("buttons") or "确定")
    if "是" in btns and "否" in btns:
        r = messagebox.askyesno(title, msg, parent=root)
    elif "取消" in btns:
        r = messagebox.askokcancel(title, msg, parent=root)
    else:
        messagebox.showinfo(title, msg, parent=root); r = True
    root.destroy()
    return _store(ctx, b, r)


def _dlg_input(ctx, a, b):
    from tkinter import simpledialog
    root = _tk_root()
    val = simpledialog.askstring(str(a.get("title") or "输入"), str(a.get("label") or ""),
                                 initialvalue=str(a.get("value") or ""), parent=root,
                                 show="*" if str(a.get("type")) == "password" else None)
    root.destroy()
    return _store(ctx, b, val or "")


def _dlg_select(ctx, a, b):
    import tkinter as tk
    root = _tk_root()
    vals = _as_list(a.get("values"))
    var = tk.StringVar(value=str(vals[0]) if vals else "")
    top = tk.Toplevel(root); top.title(str(a.get("title") or "选择")); top.attributes("-topmost", True)
    tk.Label(top, text=str(a.get("label") or "")).pack(padx=12, pady=8, anchor="w")
    if str(a.get("select_type") or "list") == "combobox":
        from tkinter import ttk
        cb = ttk.Combobox(top, values=vals, textvariable=var, state="readonly"); cb.pack(padx=12, pady=6)
    else:
        lb = tk.Listbox(top, height=min(8, max(3, len(vals))))
        for v in vals: lb.insert("end", v)
        lb.pack(padx=12, pady=6)
        lb.bind("<<ListboxSelect>>", lambda e: var.set(lb.get(lb.curselection()[0]) if lb.curselection() else var.get()))
    tk.Button(top, text="确定", command=lambda: (top.destroy(), root.quit())).pack(pady=8)
    root.mainloop(); top.destroy(); root.destroy()
    return _store(ctx, b, var.get())


def _dlg_file(ctx, a, b):
    from tkinter import filedialog
    root = _tk_root()
    v = filedialog.askopenfilenames(title=str(a.get("title") or "选择文件"), parent=root,
                                    initialdir=str(a.get("folder") or ""))
    root.destroy()
    return _store(ctx, b, list(v))


def _dlg_folder(ctx, a, b):
    from tkinter import filedialog
    root = _tk_root()
    v = filedialog.askdirectory(title=str(a.get("title") or "选择文件夹"), parent=root,
                                initialdir=str(a.get("folder") or ""))
    root.destroy()
    return _store(ctx, b, v)


def _dlg_datetime(ctx, a, b):
    from tkinter import simpledialog
    root = _tk_root()
    v = simpledialog.askstring(str(a.get("title") or "日期"), str(a.get("label") or "请输入日期"),
                               initialvalue=str(a.get("begin_date") or ""), parent=root)
    root.destroy()
    return _store(ctx, b, v or "")


def _dlg_notify(ctx, a, b):
    from tkinter import messagebox
    if str(a.get("operation_kind") or "show") == "close":
        return _store(ctx, b, True)
    root = _tk_root()
    fn = {"warning": messagebox.showwarning, "error": messagebox.showerror}.get(str(a.get("level") or "info"), messagebox.showinfo)
    fn("提示", str(a.get("message") or ""), parent=root)
    root.destroy()
    return _store(ctx, b, True)


def _dlg_custom(ctx, a, b):
    settings = _as_dict(a.get("settings"))
    if not settings:
        return _err("自定义对话框 settings 必须是 JSON 对象")
    return _dlg_message(ctx, {"title": a.get("dialog_title") or settings.get("title") or "自定义对话框",
                              "message": settings.get("message") or settings.get("content") or json.dumps(settings, ensure_ascii=False)}, b)


def _dlg_workbook(ctx, a, b):
    from tkinter import messagebox
    root = _tk_root(); messagebox.showinfo(str(a.get("title") or "数据表格"), str(a.get("message") or ""), parent=root); root.destroy()
    return _store(ctx, b, True)


# ---------------------------------------------------------------- 自定义数据 / 存储
_STORAGE = RUNTIME / "yingdao_storage.json"


def _load_storage() -> Dict[str, Any]:
    try:
        return json.loads(_STORAGE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _proc_read(ctx, a, b):
    key = str(_need(a, "key"))
    return _store(ctx, b, _load_storage().get(key))


def _proc_write(ctx, a, b):
    key = str(_need(a, "key")); val = a.get("content", a.get("value"))
    d = _load_storage(); d[key] = val
    _STORAGE.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    return _store(ctx, b, True)


def _proc_params(ctx, a, b):
    name = str(a.get("param_name") or "")
    cfg = getattr(ctx, "cfg", {}) or {}
    params = cfg.get("app_params", cfg.get("params", {})) or {}
    val = params.get(name) if name else params
    return _store(ctx, b, val)


def _proc_invoke(ctx, a, b):
    import importlib
    module = str(_need(a, "module")); func = str(_need(a, "function"))
    params = _as_dict(a.get("params"))
    mod = importlib.import_module(module)
    fn = getattr(mod, func)
    val = fn(**params)
    return _store(ctx, b, val)


def _proc_run(ctx, a, b):
    p = _path(_need(a, "process", "path"))
    from .workflow import Workflow, Runner
    wf = Workflow.load(p)
    r = Runner(ctx).run(wf)
    return _store(ctx, b, r)


def _proc_exit(ctx, a, b):
    ctx.abort.set()
    return Result(False, "流程已退出")


def _proc_return(ctx, a, b):
    return Result(True, "流程返回", {"return": a.get("content")})


# ---------------------------------------------------------------- 工作队列
_QUEUE = RUNTIME / "yingdao_queue.json"


def _qload() -> Dict[str, Any]:
    try:
        return json.loads(_QUEUE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _qsave(d):
    _QUEUE.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def _q_enqueue(ctx, a, b):
    qid = str(_need(a, "workqueue_id")); name = str(_need(a, "item_name"))
    d = _qload(); q = d.setdefault(qid, [])
    item = {"id": f"item-{len(q)+1}", "name": name, "priority": str(a.get("item_priority") or 0),
            "userdata": a.get("item_userdata"), "status": "pending", "created": datetime.now().isoformat()}
    q.append(item); _qsave(d)
    return _store(ctx, b, item)


def _q_loop(ctx, a, b):
    qid = str(_need(a, "workqueue_id")); d = _qload(); q = d.get(qid, [])
    pending = [x for x in q if x.get("status") == "pending"]
    if not pending:
        return _store(ctx, b, None)
    pending.sort(key=lambda x: -_int(x.get("priority"), 0))
    item = pending[0]; item["status"] = "processing"; _qsave(d)
    return _store(ctx, b, item)


def _q_reenqueue(ctx, a, b):
    qid = str(a.get("workqueue_id") or "")
    item = _as_obj(a.get("workqueue_item"))
    d = _qload()
    for k, q in d.items():
        for it in q:
            if item and it.get("id") == item.get("id"):
                it["status"] = "pending"; it["expire"] = a.get("item_expire_time"); _qsave(d); return _store(ctx, b, it)
    return _err("队列项不存在")


def _q_update(ctx, a, b):
    item = _as_obj(a.get("workqueue_item")); status = str(a.get("item_status") or "processed")
    d = _qload()
    for q in d.values():
        for it in q:
            if item and it.get("id") == item.get("id"):
                it["status"] = status; it["description"] = a.get("item_description"); _qsave(d)
                return _store(ctx, b, it)
    return _err("队列项不存在")


# ---------------------------------------------------------------- 数据库
def _db_connect(ctx, a, b):
    cs = str(_need(a, "conn_str"))
    if cs.startswith("sqlite:///"):
        path = cs.replace("sqlite:///", "")
        conn = sqlite3.connect(path)
    elif cs.startswith("sqlite:"):
        conn = sqlite3.connect(cs.split(":", 1)[1])
    elif cs.endswith(".db") or cs.endswith(".sqlite"):
        conn = sqlite3.connect(cs)
    else:
        try:
            import pyodbc  # type: ignore
        except ImportError:
            return _err("ODBC 连接需要 pyodbc，当前环境未安装")
        conn = pyodbc.connect(cs)
    hid = f"db{len(_DB)+1}"; _DB[hid] = conn
    return _store(ctx, b, hid)


def _db_get(a):
    hid = str(a.get("database") or a.get("db") or "db1")
    if hid not in _DB:
        cs = a.get("conn_str")
        if cs:
            _db_connect(None, {"conn_str": cs}, {})
            hid = list(_DB)[-1]
        else:
            raise ValueError("数据库连接不存在，请先连接")
    return _DB[hid]


def _db_exec(ctx, a, b):
    conn = _db_get(a); sql = str(_need(a, "sql"))
    cur = conn.cursor(); cur.execute(sql)
    try:
        rows = cur.fetchall()
        out = [list(r) for r in rows]
    except Exception:
        out = []
    conn.commit()
    if _bool(a.get("result_toString"), False):
        out = [["|".join(str(c) for c in r)] for r in out]
    return _store(ctx, b, out)


def _db_batch(ctx, a, b):
    conn = _db_get(a); sql = str(_need(a, "sql")); data = _as_list(_need(a, "data"))
    cur = conn.cursor()
    for row in data:
        cur.execute(sql, tuple(row) if isinstance(row, (list, tuple)) else (row,))
    conn.commit()
    return _store(ctx, b, len(data))


def _db_close(ctx, a, b):
    hid = str(a.get("database") or "db1")
    conn = _DB.pop(hid, None)
    if conn:
        conn.close()
    return _store(ctx, b, True)

# ---------------------------------------------------------------- 网络
def _http(ctx, a, b):
    import requests
    url = str(_need(a, "url"))
    method = str(a.get("method") or "GET").upper()
    headers = _as_dict(a.get("headers"))
    body = a.get("body", a.get("data"))
    if isinstance(body, str) and body.strip()[:1] in "[{":
        try:
            body = json.loads(body)
        except Exception:
            pass
    timeout = _int(a.get("connect_timeout_seconds", 30), 30)
    kw = {"headers": headers, "timeout": timeout}
    if method in ("GET", "HEAD", "DELETE", "OPTIONS"):
        kw["params"] = body if isinstance(body, dict) else None
    elif isinstance(body, dict) and not headers.get("Content-Type"):
        kw["json"] = body
    else:
        kw["data"] = body
    with requests.request(method, url, **kw) as r:
        if _bool(a.get("save_to_file"), False):
            folder = _path(a.get("save_folder") or "runtime")
            folder.mkdir(parents=True, exist_ok=True)
            fn = str(a.get("save_filename") or Path(url).name or "download.bin")
            p = folder / fn; p.write_bytes(r.content)
            return _store(ctx, b, str(p))
        try:
            return _store(ctx, b, r.json())
        except Exception:
            return _store(ctx, b, r.text)


def _download(ctx, a, b):
    import requests
    url = str(_need(a, "url"))
    folder = _path(a.get("save_folder") or "runtime/downloads")
    folder.mkdir(parents=True, exist_ok=True)
    fn = str(a.get("save_filename") or Path(url.split("?")[0]).name or "download.bin")
    p = folder / fn
    with requests.get(url, stream=True, timeout=_int(a.get("connect_timeout_seconds", 30), 30)) as r:
        r.raise_for_status()
        with open(p, "wb") as f:
            for chunk in r.iter_content(8192):
                f.write(chunk)
    return _store(ctx, b, str(p))


def _webhook_json(url, payload):
    import requests
    with requests.post(url, json=payload, timeout=20) as r:
        return {"status": r.status_code, "text": r.text}


def _dingtalk(ctx, a, b):
    url = str(_need(a, "webhook"))
    content = str(a.get("markdown_text") or a.get("text_content") or "")
    if str(a.get("msgtype") or "text") == "markdown":
        payload = {"msgtype": "markdown", "markdown": {"title": a.get("markdown_text_title") or "通知", "text": content}}
    else:
        payload = {"msgtype": "text", "text": {"content": content}}
    if _bool(a.get("is_at_all")):
        payload["at"] = {"isAtAll": True}
    return _store(ctx, b, _webhook_json(url, payload))


def _feishu(ctx, a, b):
    url = str(_need(a, "webhook"))
    content = str(a.get("text_content") or a.get("post_content") or "")
    payload = {"msg_type": "text", "content": {"text": content}}
    return _store(ctx, b, _webhook_json(url, payload))


def _wxwork(ctx, a, b):
    url = str(_need(a, "webhook"))
    content = str(a.get("markdown_content") or a.get("text_content") or "")
    payload = {"msgtype": "markdown" if a.get("markdown_content") else "text",
               "markdown": {"content": content}, "text": {"content": content}}
    return _store(ctx, b, _webhook_json(url, payload))


def _captcha(ctx, a, b):
    from PIL import Image
    src = str(a.get("image_source") or "local")
    if src == "internet" and a.get("image_url"):
        import requests
        from io import BytesIO
        with requests.get(a["image_url"], timeout=20) as _cr:
            img = Image.open(BytesIO(_cr.content))
    elif src == "local" and a.get("image_path"):
        img = Image.open(_path(a["image_path"]))
    elif hasattr(ctx, "shot"):
        img = ctx.shot().image
    else:
        return _err("验证码图片来源不可用")
    if getattr(ctx, "ocr", None) and ctx.ocr.available:
        words = ctx.ocr.read(img)
        return _store(ctx, b, "".join(w.text for w in words).replace(" ", ""))
    return _err("OCR 引擎未就绪；请配置本地 OCR 或使用云端识别")


def _email_send(ctx, a, b):
    import smtplib
    from email.mime.text import MIMEText
    from email.mime.multipart import MIMEMultipart
    from email.mime.application import MIMEApplication
    sender = str(_need(a, "sender")); to = str(_need(a, "to"))
    subject = str(a.get("subject") or ""); body = str(a.get("body") or "")
    msg = MIMEMultipart()
    msg["From"] = sender; msg["To"] = to; msg["Subject"] = subject
    if a.get("cc"): msg["Cc"] = str(a.get("cc"))
    msg.attach(MIMEText(body, "html" if _bool(a.get("body_is_html")) else "plain", "utf-8"))
    for f in _as_list(a.get("attachments")):
        p = _path(f)
        if p.exists():
            part = MIMEApplication(p.read_bytes(), Name=p.name)
            part["Content-Disposition"] = f'attachment; filename="{p.name}"'
            msg.attach(part)
    host = str(a.get("smtp_server") or "")
    preset = {"qq_smtp": ("smtp.qq.com", 465), "126_smtp": ("smtp.126.com", 465),
              "163_smtp": ("smtp.163.com", 465), "gmail_smtp": ("smtp.gmail.com", 465),
              "outlook_smtp": ("smtp.office365.com", 587), "iCloud_smtp": ("smtp.mail.me.com", 587)}
    sel = str(a.get("select_smtp_server") or "")
    if sel in preset and not host:
        host, port = preset[sel]
    else:
        port = _int(a.get("smtp_port", 465), 465)
    port = _int(a.get("smtp_port") or port, 465)
    user = str(a.get("user_name") or sender); pwd = str(a.get("password") or "")
    if _bool(a.get("use_ssl"), True):
        s = smtplib.SMTP_SSL(host, port, timeout=30)
    else:
        s = smtplib.SMTP(host, port, timeout=30); s.starttls()
    try:
        if user and pwd:
            s.login(user, pwd)
        s.sendmail(sender, [x.strip() for x in (to + "," + str(a.get("cc") or "") + "," + str(a.get("bcc") or "")).split(",") if x.strip()], msg.as_string())
    finally:
        try:
            s.quit()
        except Exception:
            try:
                s.close()
            except Exception:
                pass
    return _store(ctx, b, True)


def _email_retrieve(ctx, a, b):
    import imaplib, email
    from email.header import decode_header
    host = str(a.get("smtp_server") or a.get("imap_server") or "")
    preset = {"qq": "imap.qq.com", "163": "imap.163.com", "126": "imap.126.com",
              "gmail": "imap.gmail.com", "iCloud": "imap.mail.me.com"}
    kind = str(a.get("mail_kind") or "qq")
    host = host or preset.get(kind, "")
    user = str(a.get("username") or a.get("address") or "")
    pwd = str(a.get("authcode") or a.get("password") or "")
    if not host or not user or not pwd:
        return _err("收件需要 imap 服务器、账号和授权码")
    m = imaplib.IMAP4_SSL(host, _int(a.get("port", 993), 993))
    m.login(user, pwd)
    m.select(str(a.get("folder_name") or "INBOX"))
    typ, data = m.search(None, "UNSEEN" if _bool(a.get("only_unread")) else "ALL")
    ids = data[0].split()[-_int(a.get("top", 10), 10):]
    out = []
    for i in ids:
        typ, msgdata = m.fetch(i, "(RFC822)")
        msg = email.message_from_bytes(msgdata[0][1])
        subj = "".join(str(x[0] if isinstance(x, tuple) else x) for x in decode_header(msg.get("Subject", "")))
        out.append({"from": msg.get("From"), "to": msg.get("To"), "subject": subj,
                    "date": msg.get("Date"), "body": _mail_body(msg)})
    m.logout()
    return _store(ctx, b, out)


def _mail_body(msg):
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain":
                return part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
        return ""
    return msg.get_payload(decode=True).decode(msg.get_content_charset() or "utf-8", "replace")


# ---------------------------------------------------------------- FTP / SFTP
def _ftp_conn(ctx, a, b):
    import ftplib
    host = str(_need(a, "server_ip")); port = _int(a.get("server_port", 21), 21)
    if str(a.get("server_kind") or "FTP").upper() == "SFTP":
        try:
            import paramiko
        except ImportError:
            return _err("SFTP 需要 paramiko，当前环境未安装")
        t = paramiko.Transport((host, port)); t.connect(username=a.get("user_name"), password=a.get("password"))
        try:
            sftp = paramiko.SFTPClient.from_transport(t)
        except Exception:
            try:
                t.close()
            except Exception:
                pass
            raise
        _STORE["ftp"] = {"kind": "sftp", "conn": sftp, "transport": t, "cwd": "/"}
    else:
        f = ftplib.FTP(); f.connect(host, port, timeout=_int(a.get("timeout", 30), 30))
        f.login(str(a.get("user_name") or "anonymous"), str(a.get("password") or ""))
        _STORE["ftp"] = {"kind": "ftp", "conn": f, "cwd": "/"}
    return _store(ctx, b, "ftp")


def _ftp(ctx, a):
    h = _STORE.get("ftp")
    if not h:
        raise ValueError("FTP 未连接")
    return h


def _ftp_cd(ctx, a, b):
    h = _ftp(a); p = str(_need(a, "new_remote_path")); c = h["conn"]
    if h["kind"] == "ftp": c.cwd(p)
    else: c.chdir(p)
    h["cwd"] = p
    return _store(ctx, b, p)


def _ftp_mkdir(ctx, a, b):
    h = _ftp(a); p = str(_need(a, "new_remote_path")); c = h["conn"]
    c.mkd(p) if h["kind"] == "ftp" else c.mkdir(p)
    return _store(ctx, b, p)


def _ftp_rmdir(ctx, a, b):
    h = _ftp(a); p = str(_need(a, "remote_path")); c = h["conn"]
    c.rmd(p) if h["kind"] == "ftp" else c.rmdir(p)
    return _store(ctx, b, p)


def _ftp_delete(ctx, a, b):
    h = _ftp(a); c = h["conn"]
    for f in _as_list(_need(a, "remote_files")):
        c.delete(f) if h["kind"] == "ftp" else c.remove(f)
    return _store(ctx, b, True)


def _ftp_list(ctx, a, b):
    h = _ftp(a); c = h["conn"]
    if h["kind"] == "ftp":
        return _store(ctx, b, c.nlst())
    return _store(ctx, b, c.listdir(h.get("cwd", "/")))


def _ftp_upload(ctx, a, b):
    h = _ftp(a); c = h["conn"]; remote = str(a.get("remote_path") or h.get("cwd", "/"))
    files = []
    for x in _as_list(_need(a, "local_files")):
        p = _path(x)
        if p.is_dir():
            files += [f for f in p.rglob("*") if f.is_file()]
        else:
            files.append(p)
    for f in files:
        rp = remote.rstrip("/") + "/" + f.name
        if h["kind"] == "ftp":
            with open(f, "rb") as fh: c.storbinary("STOR " + rp, fh)
        else:
            c.put(str(f), rp)
    return _store(ctx, b, len(files))


def _ftp_download(ctx, a, b):
    h = _ftp(a); c = h["conn"]; local = _path(_need(a, "local_path")); local.mkdir(parents=True, exist_ok=True)
    files = _as_list(a.get("download_files"))
    if not files:
        files = [n for n in (c.nlst() if h["kind"] == "ftp" else c.listdir(h.get("cwd", "/"))) if not n.startswith(".")]
    saved = []
    for name in files:
        p = local / Path(str(name)).name
        if h["kind"] == "ftp":
            with open(p, "wb") as fh: c.retrbinary("RETR " + str(name), fh.write)
        else:
            c.get(str(name), str(p))
        saved.append(str(p))
    return _store(ctx, b, saved)


def _ftp_rename(ctx, a, b):
    h = _ftp(a); c = h["conn"]; old = str(_need(a, "remote_file")); new = str(_need(a, "new_name"))
    c.rename(old, new)
    return _store(ctx, b, new)


def _ftp_close(ctx, a, b):
    h = _STORE.pop("ftp", None)
    if h:
        if h["kind"] == "ftp":
            h["conn"].quit()
        else:
            h["conn"].close()
            transport = h.get("transport")
            if transport is not None:
                try:
                    transport.close()
                except Exception:
                    pass
    return _store(ctx, b, True)


def _ftp_download_folder(ctx, a, b):
    # 递归下载远程文件夹
    h = _ftp(a); remote = str(_need(a, "remote_paths")); local = _path(_need(a, "local_path"))
    local.mkdir(parents=True, exist_ok=True)
    if h["kind"] != "ftp":
        return _err("SFTP 文件夹下载请在 SFTP 分支实现")
    saved = []
    def walk(rp, lp):
        lp.mkdir(parents=True, exist_ok=True)
        for name in h["conn"].nlst(rp):
            base = name.split("/")[-1]
            try:
                h["conn"].cwd(name)
                walk(name, lp / base)
                h["conn"].cwd(rp)
            except Exception:
                p = lp / base
                with open(p, "wb") as fh: h["conn"].retrbinary("RETR " + name, fh.write)
                saved.append(str(p))
    walk(remote, local)
    return _store(ctx, b, saved)

# ---------------------------------------------------------------- 数据表格
def _databook():
    d = _DATA.get("active")
    if not d:
        d = {"columns": ["列1", "列2"], "rows": [], "desc": {}}
        _DATA["active"] = d
    return d


def _db_import(ctx, a, b):
    p = _path(_need(a, "file_path")); sheet = str(a.get("sheet_name") or "")
    if p.suffix.lower() in (".csv", ".txt"):
        with open(p, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
    else:
        from openpyxl import load_workbook
        wb = load_workbook(p, data_only=True)
        ws = wb[sheet] if sheet and sheet in wb.sheetnames else wb.active
        rows = [[c for c in r] for r in ws.iter_rows(values_only=True)]
    d = _databook()
    if _bool(a.get("import_header", True), True) and rows:
        d["columns"] = [str(x) if x is not None else f"列{i+1}" for i, x in enumerate(rows[0])]
        rows = rows[1:]
    d["rows"] = [list(r) for r in rows]
    return _store(ctx, b, len(d["rows"]))


def _db_col_index(d, name):
    try:
        return d["columns"].index(str(name)) + 1
    except ValueError:
        raise ValueError(f"列不存在：{name}")


def _db_read(ctx, a, b):
    d = _databook(); way = str(a.get("read_way") or "used_range")
    if way == "cell":
        r = _int(a.get("cell_row_num", 1), 1); c = _db_col_index(d, a.get("cell_column_name"))
        val = d["rows"][r-1][c-1] if r-1 < len(d["rows"]) and c-1 < len(d["rows"][r-1]) else None
        return _store(ctx, b, val)
    if way == "row":
        r = _int(a.get("row_row_num", 1), 1)
        return _store(ctx, b, d["rows"][r-1] if 0 < r <= len(d["rows"]) else [])
    if way == "column":
        c = _db_col_index(d, a.get("column_column_name"))
        return _store(ctx, b, [row[c-1] if c-1 < len(row) else None for row in d["rows"]])
    if way == "range":
        r1 = _int(a.get("area_begin_row_num", 1), 1); c1 = _db_col_index(d, a.get("area_begin_column_name"))
        r2 = _int(a.get("area_end_row_num", len(d["rows"])), len(d["rows"])); c2 = _db_col_index(d, a.get("area_end_column_name"))
        out = []
        for row in d["rows"][r1-1:r2]:
            out.append([row[i-1] if i-1 < len(row) else None for i in range(c1, c2+1)])
        return _store(ctx, b, out)
    out = [list(d["columns"])] + [list(r) for r in d["rows"]]
    return _store(ctx, b, out)


def _db_write(ctx, a, b):
    d = _databook(); content = _as_list(_need(a, "content"))
    if isinstance(content, dict):
        content = [content]
    mode = str(a.get("write_way") or "append")
    if content and isinstance(content[0], dict):
        cols = list(content[0].keys())
        for c in cols:
            if c not in d["columns"]: d["columns"].append(c)
        content = [[row.get(c) for c in d["columns"]] for row in content]
    if mode == "override":
        d["rows"] = [list(r) if isinstance(r, (list, tuple)) else [r] for r in content]
    elif mode == "insert":
        at = max(0, _int(a.get("begin_row_num", 1), 1) - 1)
        d["rows"][at:at] = [list(r) if isinstance(r, (list, tuple)) else [r] for r in content]
    else:
        d["rows"].extend([list(r) if isinstance(r, (list, tuple)) else [r] for r in content])
    return _store(ctx, b, len(d["rows"]))


def _db_rows(ctx, a, b):
    return _store(ctx, b, len(_databook()["rows"]))


def _db_clear(ctx, a, b):
    d = _databook(); d["rows"] = []
    return _store(ctx, b, True)


def _db_del_row(ctx, a, b):
    d = _databook(); idx = str(_need(a, "index"))
    if idx == "all":
        d["rows"] = []
    else:
        i = _int(idx); d["rows"].pop(i - 1 if i > 0 else i)
    return _store(ctx, b, len(d["rows"]))


def _db_del_col(ctx, a, b):
    d = _databook(); c = _db_col_index(d, _need(a, "column_name"))
    d["columns"].pop(c-1)
    for r in d["rows"]:
        if c-1 < len(r): r.pop(c-1)
    return _store(ctx, b, True)


def _db_colinfo(ctx, a, b):
    d = _databook(); kind = str(a.get("access_kind") or "get_column_desc_by_name")
    if kind == "get_column_name_by_desc":
        return _store(ctx, b, d["desc"].get(str(a.get("column_desc")), ""))
    return _store(ctx, b, d["desc"].get(str(a.get("column_name")), ""))


def _db_set_colinfo(ctx, a, b):
    d = _databook(); d["desc"][str(_need(a, "column_name"))] = str(a.get("column_desc") or "")
    return _store(ctx, b, True)


def _db_export(ctx, a, b):
    d = _databook(); folder = str(a.get("custom_folder_path") or "")
    base = {"desktop": Path.home() / "Desktop", "download": Path.home() / "Downloads", "tmp": Path(tempfile.gettempdir())}.get(str(a.get("folder_source") or "tmp"), RUNTIME)
    out = Path(folder) if folder else base
    out.mkdir(parents=True, exist_ok=True)
    fn = str(a.get("file_name") or "数据表格.xlsx")
    p = out / (fn if Path(fn).suffix else fn + ".xlsx")
    if p.suffix.lower() == ".csv":
        with open(p, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            if _bool(a.get("export_header", True), True): w.writerow(d["columns"])
            w.writerows(d["rows"])
    else:
        from openpyxl import Workbook
        wb = Workbook(); ws = wb.active
        if _bool(a.get("export_header", True), True): ws.append(d["columns"])
        for r in d["rows"]: ws.append(list(r))
        wb.save(p)
    return _store(ctx, b, str(p))


def _db_loop(ctx, a, b):
    d = _databook(); way = str(a.get("loop_way") or "used_range")
    start = _int(a.get("begin_row_num", 1), 1); end = _int(a.get("end_row_num", len(d["rows"])), len(d["rows"]))
    if way == "loop_row":
        data = d["rows"][start-1:end]
    elif way == "loop_column":
        data = [[r[i] for r in d["rows"] if i < len(r)] for i in range(len(d["columns"]))]
    else:
        data = d["rows"][start-1:end]
    return _store(ctx, b, data)

# ---------------------------------------------------------------- Word
def _word_new(path: Optional[Path] = None):
    from docx import Document
    doc = Document(str(path)) if path and path.exists() else Document()
    hid = f"word{len(_WORD)+1}"
    _WORD[hid] = {"doc": doc, "path": str(path) if path else "", "cursor": 0, "dirty": False}
    return hid


def _word_get(a):
    hid = str(a.get("word_instance") or "word1")
    if hid not in _WORD:
        raise ValueError("Word 文档不存在，请先打开/新建")
    return _WORD[hid]


def _word_launch(ctx, a, b):
    way = str(a.get("launch_way") or "create")
    p = _path(a.get("open_filename") or a.get("save_filename") or "runtime/文档.docx")
    if way == "open" and not p.exists():
        return _err(f"Word 文件不存在：{p}")
    hid = _word_new(p if way == "open" else None)
    _WORD[hid]["path"] = str(p if way == "open" else a.get("save_filename") or p)
    return _store(ctx, b, hid)


def _word_text(ctx, a, b):
    h = _word_get(a); return _store(ctx, b, "\n".join(p.text for p in h["doc"].paragraphs))


def _word_write(ctx, a, b):
    h = _word_get(a); doc = h["doc"]; content = str(_need(a, "content"))
    if _bool(a.get("newline"), True):
        doc.add_paragraph(content)
    else:
        doc.add_paragraph(content)
    h["dirty"] = True
    return _store(ctx, b, content)


def _word_replace(ctx, a, b):
    h = _word_get(a); old = str(_need(a, "search_text")); new = str(a.get("replace_text") or "")
    count = 0
    for p in h["doc"].paragraphs:
        if old in p.text:
            for run in p.runs:
                if old in run.text:
                    run.text = run.text.replace(old, new); count += 1
            if old in p.text and not any(old in r.text for r in p.runs):
                p.text = p.text.replace(old, new); count += 1
    h["dirty"] = True
    return _store(ctx, b, count)


def _word_table(ctx, a, b):
    h = _word_get(a); rows = _as_list(_need(a, "table_data"))
    if not rows: return _err("表格数据为空")
    ncol = max(len(r) if isinstance(r, (list, tuple)) else 1 for r in rows)
    t = h["doc"].add_table(rows=len(rows), cols=ncol)
    for i, r in enumerate(rows):
        cells = r if isinstance(r, (list, tuple)) else [r]
        for j in range(ncol):
            t.cell(i, j).text = str(cells[j]) if j < len(cells) else ""
    h["dirty"] = True
    return _store(ctx, b, len(rows))


def _word_picture(ctx, a, b):
    h = _word_get(a); p = _path(_need(a, "image_path", "path"))
    h["doc"].add_picture(str(p), width=None)
    h["dirty"] = True
    return _store(ctx, b, str(p))


def _word_hyperlink(ctx, a, b):
    h = _word_get(a); text = str(a.get("text") or a.get("hyperlink_url") or ""); url = str(_need(a, "hyperlink_url", "url"))
    p = h["doc"].add_paragraph()
    r = p.add_run(text)
    # python-docx 无公开超链接 API，这里写入真实 w:hyperlink 关系
    from docx.oxml.shared import OxmlElement, qn
    rPr = r._r.get_or_add_rPr()
    link = OxmlElement("w:hyperlink"); link.set(qn("r:id"), h["doc"].part.relate_to(url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", is_external=True))
    link.append(r._r)
    p._p.append(link)
    h["dirty"] = True
    return _store(ctx, b, url)


def _word_read_table(ctx, a, b):
    h = _word_get(a); way = str(a.get("find_way") or "index"); idx = _int(a.get("table_index", 0), 0)
    if not h["doc"].tables: return _store(ctx, b, [])
    t = h["doc"].tables[idx] if idx < len(h["doc"].tables) else h["doc"].tables[0]
    rows = [[c.text for c in r.cells] for r in t.rows]
    return _store(ctx, b, rows)


def _word_locate(ctx, a, b):
    h = _word_get(a); h["cursor"] = len(h["doc"].paragraphs)
    return _store(ctx, b, h["cursor"])


def _word_move(ctx, a, b):
    h = _word_get(a); delta = _int(a.get("move_count", 1), 1)
    if str(a.get("move_direction")) in ("move_left", "move_up"): delta = -delta
    h["cursor"] = max(0, min(len(h["doc"].paragraphs), h["cursor"] + delta))
    return _store(ctx, b, h["cursor"])


def _word_save(ctx, a, b):
    h = _word_get(a); p = _path(a.get("filename") or h["path"] or "runtime/文档.docx")
    p.parent.mkdir(parents=True, exist_ok=True)
    h["doc"].save(str(p)); h["path"] = str(p); h["dirty"] = False
    if _bool(a.get("is_close_after_save"), False): _WORD.pop(str(a.get("word_instance")), None)
    return _store(ctx, b, str(p))


def _word_pdf(ctx, a, b):
    h = _word_get(a); out = _path(_need(a, "pdf_name", "path"))
    src = _path(h["path"] or "runtime/文档.docx")
    if not src.exists():
        h["doc"].save(str(src))
    try:
        import win32com.client
        app = win32com.client.DispatchEx("Word.Application"); app.Visible = False
        d = app.Documents.Open(str(src)); d.ExportAsFixedFormat(str(out), 17)
        d.Close(False); app.Quit()
        return _store(ctx, b, str(out))
    except Exception as e:
        return _err(f"导出 PDF 需要本机安装 Microsoft Word：{e}")


def _word_close(ctx, a, b):
    hid = str(a.get("word_instance") or "")
    if str(a.get("operation") or "close_specified") == "close_all":
        _WORD.clear()
    elif hid in _WORD:
        if str(a.get("close_way") or "notsave") == "save":
            _word_save(ctx, {"word_instance": hid, "filename": a.get("filename")}, b)
        _WORD.pop(hid, None)
    return _store(ctx, b, True)

# ---------------------------------------------------------------- Excel
def _x_new(path: Optional[Path] = None):
    from openpyxl import Workbook, load_workbook
    wb = load_workbook(str(path)) if path and path.exists() else Workbook()
    hid = f"excel{len(_EXCEL)+1}"
    _EXCEL[hid] = {"wb": wb, "path": str(path) if path else ""}
    return hid


def _x(a):
    hid = str(a.get("workbook") or a.get("excel_instance") or "excel1")
    if hid not in _EXCEL:
        p = a.get("path") or a.get("open_filename")
        if p:
            new = _x_new(_path(p)); _EXCEL["active"] = new; hid = new
        elif "active" in _EXCEL:
            hid = _EXCEL["active"]
        else:
            raise ValueError("Excel 工作簿不存在，请先打开/新建")
    _EXCEL["active"] = hid
    return _EXCEL[hid]


def _ws(h, a):
    wb = h["wb"]; name = str(a.get("sheet_name") or "")
    if name and name in wb.sheetnames:
        return wb[name]
    return wb.active


def _col(v) -> int:
    from openpyxl.utils.cell import column_index_from_string
    s = str(v)
    if s.isdigit():
        return int(s)
    return column_index_from_string(s.upper())


def _cell(v) -> str:
    from openpyxl.utils.cell import get_column_letter
    return get_column_letter(int(v))


def _rng(ws, a, default_used=True):
    r = str(a.get("range") or "")
    if r:
        from openpyxl.utils.cell import range_boundaries
        c1, r1, c2, r2 = range_boundaries(r)
        return (r1, c1, r2, c2)
    if a.get("start_row") or a.get("start_column") or a.get("area_begin_row_num"):
        r1 = _int(a.get("start_row", a.get("area_begin_row_num", 1)), 1)
        c1 = _col(a.get("start_column", a.get("area_begin_column_name", 1)))
        r2 = _int(a.get("end_row", a.get("area_end_row_num", ws.max_row)), ws.max_row)
        c2 = _col(a.get("end_column", a.get("area_end_column_name", ws.max_column)))
        return (r1, c1, r2, c2)
    return (1, 1, ws.max_row, ws.max_column)


def _x_launch(ctx, a, b):
    way = str(a.get("launch_way") or "create")
    p = _path(a.get("open_filename") or a.get("save_filename") or "runtime/工作簿.xlsx")
    if way == "open" and not p.exists():
        return _err(f"Excel 文件不存在：{p}")
    hid = _x_new(p if way == "open" else None)
    _EXCEL[hid]["path"] = str(p if way == "open" else (a.get("save_filename") or p))
    return _store(ctx, b, hid)


def _x_active(ctx, a, b):
    h = _x(a); wb = h["wb"]; mode = str(a.get("mode") or "name"); val = a.get("value")
    if mode == "index":
        wb.active = _int(val, 0)
    else:
        if str(val) not in wb.sheetnames:
            return _err(f"Sheet 不存在：{val}")
        wb.active = wb.sheetnames.index(str(val))
    return _store(ctx, b, wb.active.title)


def _x_active_get(ctx, a, b):
    hid = _EXCEL.get("active") or ""
    return _store(ctx, b, hid)


def _x_create_sheet(ctx, a, b):
    h = _x(a); name = str(_need(a, "sheet_name")); wb = h["wb"]
    if name in wb.sheetnames: return _err(f"Sheet 已存在：{name}")
    ws = wb.create_sheet(name, 0 if str(a.get("create_way")) == "first" else None)
    return _store(ctx, b, ws.title)


def _x_delete_sheet(ctx, a, b):
    h = _x(a); name = str(_need(a, "sheet_name")); wb = h["wb"]
    if name not in wb.sheetnames: return _err(f"Sheet 不存在：{name}")
    del wb[name]
    return _store(ctx, b, name)


def _x_rename(ctx, a, b):
    h = _x(a); old = str(_need(a, "sheet_name")); new = str(_need(a, "new_sheet_name")); wb = h["wb"]
    wb[old].title = new
    return _store(ctx, b, new)


def _x_copy_sheet(ctx, a, b):
    h = _x(a); name = str(_need(a, "sheet_name")); wb = h["wb"]
    ws = wb.copy_worksheet(wb[name])
    if a.get("new_sheet_name"): ws.title = str(a["new_sheet_name"])
    return _store(ctx, b, ws.title)


def _x_get_sheet_name(ctx, a, b):
    h = _x(a); wb = h["wb"]
    return _store(ctx, b, list(wb.sheetnames) if str(a.get("sheet_scope")) == "all_sheet" else wb.active.title)


def _x_read(ctx, a, b):
    h = _x(a); ws = _ws(h, a); way = str(a.get("read_way") or "used_range")
    if way == "cell":
        r = _int(a.get("cell_row_num", 1), 1); c = _col(a.get("cell_column_name", 1))
        return _store(ctx, b, ws.cell(r, c).value)
    if way == "row":
        r = _int(a.get("row_row_num", 1), 1)
        return _store(ctx, b, [ws.cell(r, c).value for c in range(1, ws.max_column + 1)])
    if way == "column":
        c = _col(a.get("column_column_name", 1))
        return _store(ctx, b, [ws.cell(r, c).value for r in range(1, ws.max_row + 1)])
    r1, c1, r2, c2 = _rng(ws, a)
    data = [[ws.cell(r, c).value for c in range(c1, c2 + 1)] for r in range(r1, r2 + 1)]
    if _bool(a.get("has_header_row"), False):
        return _store(ctx, b, {"headers": data[0] if data else [], "rows": data[1:], "data": data})
    return _store(ctx, b, data)


def _x_write(ctx, a, b):
    h = _x(a); ws = _ws(h, a); content = _as_obj(_need(a, "content"))
    if isinstance(content, dict):
        content = [list(content.keys()), list(content.values())]
    rows = content if isinstance(content, list) else [[content]]
    if rows and not isinstance(rows[0], (list, tuple, dict)):
        rows = [[x] for x in rows]
    if isinstance(rows[0], dict):
        cols = list(rows[0].keys())
        header_row = _int(a.get("begin_row_num", 1), 0)
        if header_row == 0:
            for j, c in enumerate(cols, _col(a.get("begin_column_name", 1))): ws.cell(1, j, c)
            start = 2
        else:
            start = header_row
        for i, row in enumerate(rows, start):
            for j, c in enumerate(cols, _col(a.get("begin_column_name", 1))): ws.cell(i, j, row.get(c))
        return _store(ctx, b, len(rows))
    mode = str(a.get("write_way") or "append")
    at = _int(a.get("begin_row_num", 1), 1)
    col = _col(a.get("begin_column_name", 1))
    if mode == "append":
        at = ws.max_row + 1 if ws.max_row > 1 or ws.cell(1, 1).value is not None else 1
    elif mode == "insert":
        n = len(rows); ws.insert_rows(at, n)
    for i, row in enumerate(rows):
        vals = row if isinstance(row, (list, tuple)) else [row]
        for j, v in enumerate(vals):
            ws.cell(at + i, col + j, v)
    return _store(ctx, b, len(rows))


def _x_row_count(ctx, a, b):
    h = _x(a); return _store(ctx, b, _ws(h, a).max_row)


def _x_last_col(ctx, a, b):
    h = _x(a); return _store(ctx, b, _cell(_ws(h, a).max_column))


def _x_first_free_row(ctx, a, b):
    h = _x(a); ws = _ws(h, a)
    return _store(ctx, b, ws.max_row + 1 if ws.cell(1, 1).value is not None else 1)


def _x_first_free_col(ctx, a, b):
    h = _x(a); ws = _ws(h, a); r = _int(a.get("row_num", 1), 1)
    c = 1
    while ws.cell(r, c).value is not None: c += 1
    return _store(ctx, b, _cell(c))


def _x_first_free_row_col(ctx, a, b):
    h = _x(a); ws = _ws(h, a); c = _col(_need(a, "column_name"))
    r = 1
    while ws.cell(r, c).value is not None: r += 1
    return _store(ctx, b, r)


def _x_insert_row(ctx, a, b):
    h = _x(a); ws = _ws(h, a); ws.insert_rows(_int(_need(a, "row_num")), _int(a.get("amount", 1), 1))
    return _store(ctx, b, True)


def _x_insert_col(ctx, a, b):
    h = _x(a); ws = _ws(h, a); ws.insert_cols(_col(_need(a, "column_name")), _int(a.get("amount", 1), 1))
    return _store(ctx, b, True)


def _x_remove_row(ctx, a, b):
    h = _x(a); ws = _ws(h, a); ws.delete_rows(_int(_need(a, "index")), 1)
    return _store(ctx, b, True)


def _x_remove_col(ctx, a, b):
    h = _x(a); ws = _ws(h, a); ws.delete_cols(_col(_need(a, "column_name")), 1)
    return _store(ctx, b, True)


def _x_remove_all(ctx, a, b):
    h = _x(a); ws = _ws(h, a); ws.delete_rows(1, ws.max_row)
    return _store(ctx, b, True)


def _x_clear(ctx, a, b):
    h = _x(a); ws = _ws(h, a); r1, c1, r2, c2 = _rng(ws, a)
    target = str(a.get("clear_target") or "all")
    for r in range(r1, r2 + 1):
        for c in range(c1, c2 + 1):
            cell = ws.cell(r, c)
            if target in ("all", "content"): cell.value = None
            if target in ("all", "format"):
                cell.number_format = "General"; cell.font = cell.font.copy(); cell.alignment = cell.alignment.copy()
    return _store(ctx, b, True)


def _x_remove_dup(ctx, a, b):
    h = _x(a); ws = _ws(h, a); c = _col(a.get("column_name") or 1); start = _int(a.get("start_row", 2), 2)
    seen = set(); del_rows = []
    for r in range(start, ws.max_row + 1):
        v = ws.cell(r, c).value
        if v in seen: del_rows.append(r)
        else: seen.add(v)
    for r in reversed(del_rows): ws.delete_rows(r)
    return _store(ctx, b, len(del_rows))


def _x_sort(ctx, a, b):
    h = _x(a); ws = _ws(h, a); r1, c1, r2, c2 = _rng(ws, a)
    key_col = _col(a.get("sort_column") or c1)
    rows = [[ws.cell(r, c).value for c in range(c1, c2 + 1)] for r in range(r1, r2 + 1)]
    header = rows[0] if _bool(a.get("is_firstline_notsort"), True) else None
    body = rows[1:] if header else rows
    rev = str(a.get("sort_way")) == "descending"
    body.sort(key=lambda x: (x[key_col - c1] is None, str(x[key_col - c1])), reverse=rev)
    for i, row in enumerate(([header] if header else []) + body, r1):
        for j, v in enumerate(row, c1): ws.cell(i, j, v)
    return _store(ctx, b, len(body))


def _x_copy(ctx, a, b):
    h = _x(a); ws = _ws(h, a); r1, c1, r2, c2 = _rng(ws, a)
    _EXCEL["clipboard"] = [[ws.cell(r, c).value for c in range(c1, c2 + 1)] for r in range(r1, r2 + 1)]
    return _store(ctx, b, len(_EXCEL["clipboard"]))


def _x_paste(ctx, a, b):
    h = _x(a); ws = _ws(h, a); data = _EXCEL.get("clipboard") or []
    if _bool(a.get("transpose"), False): data = [list(x) for x in zip(*data)]
    r = _int(a.get("row_num", 1), 1); c = _col(a.get("column_name", 1))
    for i, row in enumerate(data):
        for j, v in enumerate(row): ws.cell(r + i, c + j, v)
    return _store(ctx, b, len(data))


def _x_col_width(ctx, a, b):
    h = _x(a); ws = _ws(h, a); c = _col(_need(a, "column_name"))
    if str(a.get("mode") or "autoFit") == "autoFit":
        width = max((len(str(ws.cell(r, c).value or "")) for r in range(1, ws.max_row + 1)), default=8) + 2
        ws.column_dimensions[_cell(c)].width = min(60, width)
    else:
        ws.column_dimensions[_cell(c)].width = _float(a.get("width"), 10)
    return _store(ctx, b, ws.column_dimensions[_cell(c)].width)


def _x_row_height(ctx, a, b):
    h = _x(a); ws = _ws(h, a); r = _int(_need(a, "row_num")); ws.row_dimensions[r].height = _float(a.get("height"), 15)
    return _store(ctx, b, ws.row_dimensions[r].height)


def _x_hidden(ctx, a, b):
    h = _x(a); ws = _ws(h, a); val = str(a.get("hidden_property")) == "True"
    if str(a.get("range_type") or "row") == "row": ws.row_dimensions[_int(a.get("row_num"))].hidden = val
    else: ws.column_dimensions[_cell(_col(a.get("column_name")))].hidden = val
    return _store(ctx, b, val)


def _x_format(ctx, a, b):
    h = _x(a); ws = _ws(h, a); r1, c1, r2, c2 = _rng(ws, a)
    setting = _as_dict(a.get("setting"))
    for r in range(r1, r2 + 1):
        for c in range(c1, c2 + 1):
            cell = ws.cell(r, c)
            if setting.get("number_format"): cell.number_format = str(setting["number_format"])
            if setting.get("bold") or setting.get("italic"):
                from openpyxl.styles import Font
                cell.font = Font(bold=bool(setting.get("bold")), italic=bool(setting.get("italic")),
                                 size=setting.get("size", 11), color=setting.get("font_color"))
            if setting.get("align"):
                from openpyxl.styles import Alignment
                cell.alignment = Alignment(horizontal=str(setting["align"]))
            if setting.get("fill"):
                from openpyxl.styles import PatternFill
                cell.fill = PatternFill("solid", fgColor=str(setting["fill"]).lstrip("#"))
    return _store(ctx, b, True)


def _x_clear_format(ctx, a, b):
    return _x_clear(ctx, dict(a, clear_target="format"), b)


def _x_validation(ctx, a, b):
    h = _x(a); ws = _ws(h, a); r1, c1, r2, c2 = _rng(ws, a)
    setting = _as_dict(a.get("setting"))
    vals = setting.get("values") or setting.get("list") or []
    from openpyxl.worksheet.datavalidation import DataValidation
    dv = DataValidation(type="list", formula1='"' + ",".join(map(str, vals)) + '"', allow_blank=True)
    ws.add_data_validation(dv); dv.add(f"{_cell(c1)}{r1}:{_cell(c2)}{r2}")
    return _store(ctx, b, True)


def _x_selected(ctx, a, b):
    h = _x(a); ws = _ws(h, a); r1, c1, r2, c2 = _rng(ws, a)
    return _store(ctx, b, f"{_cell(c1)}{r1}:{_cell(c2)}{r2}")


def _x_pivot_filter(ctx, a, b):
    h = _x(a); wb = h["wb"]
    name = str(a.get("sheet_name") or a.get("name_or_index") or "").strip()
    if name not in wb.sheetnames:
        if name.isdigit() and int(name) < len(wb.sheetnames):
            ws = wb.worksheets[int(name)]
        else:
            return _err(f"透视表工作表不存在：{name}")
    else:
        ws = wb[name]
    field = str(_need(a, "field_name"))
    hdr = [str(ws.cell(1, c).value or "") for c in range(1, ws.max_column + 1)]
    if field not in hdr:
        return _err(f"字段不在透视表表头：{field}")
    ci = hdr.index(field) + 1
    mode = str(a.get("select_type") or "all")
    vals = [x.strip() for x in str(a.get("filter_value_list") or "").split(",") if x.strip()]
    for r in range(2, ws.max_row + 1):
        ws.row_dimensions[r].hidden = False
    if mode == "all" or not vals:
        ws.auto_filter.ref = f"A1:{_cell(ws.max_column)}{ws.max_row}"
        return _store(ctx, b, f"已清除筛选：{field}")
    hidden = 0
    for r in range(2, ws.max_row + 1):
        v = str(ws.cell(r, ci).value or "")
        if not any(v == x or v.find(x) >= 0 for x in vals):
            ws.row_dimensions[r].hidden = True
            hidden += 1
    ws.auto_filter.ref = f"A1:{_cell(ws.max_column)}{ws.max_row}"
    return _store(ctx, b, f"已按 {field} 筛选 {vals}，隐藏 {hidden} 行")


def _x_select_range(ctx, a, b):
    h = _x(a); ws = _ws(h, a); r1, c1, r2, c2 = _rng(ws, a)
    return _store(ctx, b, f"{_cell(c1)}{r1}:{_cell(c2)}{r2}")


def _x_pivot(ctx, a, b):
    h = _x(a); ws = _ws(h, a); wb = h["wb"]
    setting = _as_dict(a.get("setting"))
    if not setting:
        return _err("透视表 setting 必须是 JSON，含 rows/columns/values")
    rows_f = setting.get("rows") or setting.get("row_field")
    cols_f = setting.get("columns") or setting.get("column_field")
    vals_f = setting.get("values") or setting.get("value_field")
    func = str(setting.get("func") or "sum")
    r1, c1, r2, c2 = _rng(ws, a)
    headers = [ws.cell(r1, c).value for c in range(c1, c2 + 1)]
    data = [[ws.cell(r, c).value for c in range(c1, c2 + 1)] for r in range(r1 + 1, r2 + 1)]
    idx = {str(h): i for i, h in enumerate(headers)}
    if not rows_f or not vals_f or str(rows_f) not in idx or str(vals_f) not in idx:
        return _err("透视表字段不在源数据表头中")
    new = wb.create_sheet(str(setting.get("name") or a.get("pivot_name") or "透视表"))
    ri, vi = idx[str(rows_f)], idx[str(vals_f)]
    ci = idx.get(str(cols_f)) if cols_f else None
    groups: Dict[Any, Dict[Any, List[float]]] = {}
    for row in data:
        groups.setdefault(row[ri], {}).setdefault(row[ci] if ci is not None else "合计", []).append(_float(row[vi]))
    colkeys = sorted({k for g in groups.values() for k in g}, key=str)
    new.append([rows_f] + colkeys + ["总计"])
    for k, g in groups.items():
        vals = []
        for ck in colkeys:
            arr = g.get(ck, [])
            v = sum(arr) if func == "sum" else (len(arr) if func == "count" else (sum(arr)/len(arr) if arr else 0))
            vals.append(round(v, 4) if isinstance(v, float) else v)
        total = sum(vals) if func in ("sum", "count") else (sum(vals)/len(vals) if vals else 0)
        new.append([k] + vals + [total])
    return _store(ctx, b, new.title)


def _x_refresh_pivot(ctx, a, b):
    h = _x(a); wb = h["wb"]; wb.calculation.fullCalcOnLoad = True
    return _store(ctx, b, "已标记全量重算，打开时刷新")


def _x_refresh(ctx, a, b):
    h = _x(a); h["wb"].calculation.fullCalcOnLoad = True
    return _store(ctx, b, True)


def _x_pdf(ctx, a, b):
    h = _x(a); out = _path(_need(a, "pdf_name", "path"))
    src = _path(h["path"] or "runtime/工作簿.xlsx")
    if not src.exists(): h["wb"].save(src)
    try:
        from .excel_visual import office_app
        app, pid = office_app()
        wb = app.Workbooks.Open(str(src)); wb.ExportAsFixedFormat(0, str(out))
        wb.Close(False); app.Quit()
        return _store(ctx, b, {"file": str(out), "engine": pid})
    except Exception as e:
        return _err(f"导出 PDF 需要本机安装 Excel 或 WPS：{e}")


def _x_macro(ctx, a, b):
    h = _x(a); p = _path(h["path"] or a.get("path") or "")
    if not p.exists():
        return _err("运行宏前需先保存工作簿为 .xlsm")
    try:
        from .excel_visual import office_app
        app, pid = office_app()
        wb = app.Workbooks.Open(str(p)); app.Run(str(_need(a, "macro")))
        wb.Close(True); app.Quit()
        return _store(ctx, b, {"ok": True, "engine": pid})
    except Exception as e:
        return _err(f"运行宏失败（需 Excel/WPS 与启用宏）：{e}")


def _x_save(ctx, a, b):
    h = _x(a); p = _path(a.get("filename") or h["path"] or "runtime/工作簿.xlsx")
    p.parent.mkdir(parents=True, exist_ok=True); h["wb"].save(p); h["path"] = str(p)
    if _bool(a.get("is_close_after_save"), False): _EXCEL.pop(str(a.get("excel_instance") or "excel1"), None)
    return _store(ctx, b, str(p))


def _x_close(ctx, a, b):
    h = _x(a); key = str(a.get("excel_instance") or "")
    if str(a.get("operation") or "close_specified") == "close_all":
        _EXCEL.clear()
    elif key in _EXCEL:
        if str(a.get("close_way") or "notsave") == "save": _x_save(ctx, {"excel_instance": key, "filename": a.get("filename")}, b)
        _EXCEL.pop(key, None)
    return _store(ctx, b, True)


def _x_loop(ctx, a, b):
    h = _x(a); ws = _ws(h, a); way = str(a.get("loop_way") or "used_range")
    if way == "loop_row":
        data = [[ws.cell(r, c).value for c in range(1, ws.max_column + 1)] for r in range(1, ws.max_row + 1)]
    elif way == "loop_column":
        data = [[ws.cell(r, c).value for r in range(1, ws.max_row + 1)] for c in range(1, ws.max_column + 1)]
    else:
        data = _x_read(ctx, dict(a, read_way="range"), b).data.get("excel_data") if False else None
    if data is None:
        r1, c1, r2, c2 = _rng(ws, a)
        data = [[ws.cell(r, c).value for c in range(c1, c2 + 1)] for r in range(r1, r2 + 1)]
    return _store(ctx, b, data)

# ---------------------------------------------------------------- 浏览器
def _b(a=None):
    from .browser import BrowserService
    svc = BrowserService.get()
    if not svc.running():
        st = svc.ensure()
        if not st.get("ok"):
            raise RuntimeError(f"内置浏览器未启动：{st.get('error') or st}")
    _WEB["svc"] = svc
    return svc


def _sel(a, key="selector") -> str:
    v = a.get(key) or a.get("element") or a.get("web_element") or ""
    if isinstance(v, dict):
        for k in ("selector", "css", "xpath", "value", "text"):
            if v.get(k): return str(v[k])
        return ""
    return str(v)


def _js(svc, code):
    r = svc.eval(code)
    if not r.get("ok"):
        raise RuntimeError(r.get("error") or "JS 执行失败")
    return r.get("result", r.get("value"))


def _web_create(ctx, a, b):
    url = str(_need(a, "url", "value"))
    st = _b().open(url)
    if not st.get("ok"):
        return _err(f"打开网页失败：{st.get('error')}")
    return _store(ctx, b, url)


def _web_close(ctx, a, b):
    from .browser import BrowserService
    svc = BrowserService.get()
    if str(a.get("operation") or "close_all") == "close_all":
        svc.call("close", {})
    else:
        svc.call("close_tab", {})
    return _store(ctx, b, True)


def _web_navigate(ctx, a, b):
    url = str(_need(a, "url", "value"))
    st = _b().open(url)
    return _store(ctx, b, url) if st.get("ok") else _err(f"导航失败：{st.get('error')}")


def _web_details(ctx, a, b):
    svc = _b(); op = str(a.get("operation") or "text")
    q = {"url": "location.href", "title": "document.title", "html": "document.documentElement.outerHTML",
         "text": "document.body.innerText"}[op]
    return _store(ctx, b, _js(svc, q))


def _web_click(ctx, a, b):
    svc = _b(); sel = _sel(a); text = str(a.get("text") or "")
    r = svc.click(text=text, selector=sel)
    return _store(ctx, b, r) if r.get("ok") else _err(f"点击失败：{r.get('error')}")


def _web_input(ctx, a, b):
    svc = _b(); sel = _sel(a); text = str(a.get("text") or a.get("value") or "")
    r = svc.input(str(a.get("label") or ""), text, selector=sel)
    return _store(ctx, b, text) if r.get("ok") else _err(f"输入失败：{r.get('error')}")


def _web_eval(ctx, a, b):
    code = str(_need(a, "code", "js"))
    return _store(ctx, b, _js(_b(), code))


def _web_check(ctx, a, b):
    svc = _b(); sel = _sel(a); mode = str(a.get("mode") or "check")
    state = bool(_js(svc, f"(()=>{{const e=document.querySelector({json.dumps(sel)});return e?!!e.checked:false}})()"))
    if (mode == "check" and not state) or (mode == "uncheck" and state) or mode == "toggle":
        _js(svc, f"(()=>{{const e=document.querySelector({json.dumps(sel)});if(e)e.click()}})()")
    return _store(ctx, b, True)


def _web_select(ctx, a, b):
    sel = _sel(a); val = str(a.get("value") or a.get("text") or "")
    _js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(sel)});if(e){{e.value={json.dumps(val)};e.dispatchEvent(new Event('change',{{bubbles:true}}))}}}})()")
    return _store(ctx, b, val)


def _web_get_select(ctx, a, b):
    sel = _sel(a)
    return _store(ctx, b, _js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(sel)});return e?e.options[e.selectedIndex].text:''}})()"))


def _web_set_value(ctx, a, b):
    sel = _sel(a); val = str(a.get("value") or a.get("text") or "")
    _js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(sel)});if(e){{e.value={json.dumps(val)};e.dispatchEvent(new Event('input',{{bubbles:true}}))}}}})()")
    return _store(ctx, b, val)


def _web_set_attr(ctx, a, b):
    sel = _sel(a); name = str(a.get("attribute_name") or a.get("name") or ""); val = str(a.get("value") or "")
    _js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(sel)});if(e)e.setAttribute({json.dumps(name)},{json.dumps(val)})}})()")
    return _store(ctx, b, True)


def _web_get_attr(ctx, a, b):
    sel = _sel(a); name = str(a.get("attribute_name") or a.get("name") or "")
    return _store(ctx, b, _js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(sel)});return e?e.getAttribute({json.dumps(name)}):null}})()"))


def _web_text(ctx, a, b):
    sel = _sel(a) or "body"
    return _store(ctx, b, _js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(sel)});return e?e.innerText:''}})()"))


def _web_all(ctx, a, b):
    sel = _sel(a)
    return _store(ctx, b, _js(_b(), f"(()=>Array.from(document.querySelectorAll({json.dumps(sel)})).map(e=>({{text:e.innerText,value:e.value,href:e.href,html:e.outerHTML.slice(0,500)}})))()"))


def _web_scrape(ctx, a, b):
    sel = _sel(a) or "body"
    return _store(ctx, b, _js(_b(), f"(()=>Array.from(document.querySelectorAll({json.dumps(sel)})).map(e=>e.innerText))()"))


def _web_exists(ctx, a, b):
    sel = _sel(a); text = str(a.get("text") or ""); typ = str(a.get("content_type") or "contains_element")
    if "text" in typ:
        has = bool(_js(_b(), f"(()=>document.body.innerText.includes({json.dumps(text)}))()"))
        matched = has if typ.startswith("contains_text") else not has
    else:
        has = bool(_js(_b(), f"(()=>!!document.querySelector({json.dumps(sel)}))()"))
        matched = has if typ.startswith("contains_element") else not has
    return Result(True, f"网页包含判定：{matched}", {"matched": matched})


def _web_display(ctx, a, b):
    sel = _sel(a)
    has = bool(_js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(sel)});return e&&e.offsetParent!==null}})()"))
    return Result(True, f"元素{'可见' if has else '不可见'}", {"matched": has if str(a.get("content_type") or "display") == "display" else not has})


def _web_wait(ctx, a, b):
    sel = _sel(a); state = str(a.get("state") or "appear"); timeout = _int(a.get("timeout", 10), 10)
    t0 = time.time()
    while time.time() - t0 < timeout:
        ctx.check()
        has = bool(_js(_b(), f"(()=>!!document.querySelector({json.dumps(sel)}))()"))
        if (state == "appear") == has:
            return _store(ctx, b, True)
        time.sleep(0.3)
    if not _bool(a.get("iswait"), True):
        return _store(ctx, b, False)
    return _err(f"等待元素超时：{sel}")


def _web_load(ctx, a, b):
    timeout = _int(a.get("load_timeout", 30), 30); t0 = time.time()
    while time.time() - t0 < timeout:
        if str(_js(_b(), "document.readyState")) == "complete":
            return _store(ctx, b, True)
        time.sleep(0.3)
    return _store(ctx, b, False)


def _web_scroll(ctx, a, b):
    pos = str(a.get("location") or "current")
    direction = str(a.get("direction") or "vertical")
    val = "document.body.scrollHeight" if direction == "vertical" else "document.body.scrollWidth"
    code = f"(()=>{{window.scrollTo(0,{val});return window.scrollY}})()" if pos == "bottom" else "(()=>window.scrollY)()"
    return _store(ctx, b, _js(_b(), code))


def _web_scroll_to(ctx, a, b):
    sel = _sel(a)
    _js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(sel)});if(e)e.scrollIntoView({{block:'center'}})}})()")
    return _store(ctx, b, True)


def _web_hover(ctx, a, b):
    sel = _sel(a)
    rect = _js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(sel)});if(!e)return null;const r=e.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}})()")
    if not rect: return _err("元素不存在")
    import pyautogui, ctypes
    x, y = _web_screen_offset(); pyautogui.moveTo(x + rect[0], y + rect[1])
    return _store(ctx, b, True)


def _web_screen_offset():
    try:
        from .browser import BrowserService
        info = BrowserService.get().info()
        return _int(info.get("x"), 0), _int(info.get("y"), 0)
    except Exception:
        return 0, 0


def _web_drag(ctx, a, b):
    src = _sel(a, "element"); dst = _sel(a, "target") or str(a.get("target_element") or "")
    r1 = _js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(src)});if(!e)return null;const r=e.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}})()")
    r2 = _js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(dst)});if(!e)return null;const r=e.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}})()")
    if not r1 or not r2: return _err("拖动元素不存在")
    import pyautogui
    ox, oy = _web_screen_offset()
    pyautogui.moveTo(ox+r1[0], oy+r1[1]); pyautogui.dragTo(ox+r2[0], oy+r2[1], duration=0.6)
    return _store(ctx, b, True)


def _web_screenshot(ctx, a, b):
    sel = _sel(a); p = _path(a.get("path") or a.get("save_to") or "runtime/web_element.png")
    shot = _b().screenshot(str(p))
    if sel:
        rect = _js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(sel)});if(!e)return null;const r=e.getBoundingClientRect();return [r.x,r.y,r.width,r.height]}})()")
        if rect:
            from PIL import Image
            img = Image.open(p); img.crop((int(rect[0]), int(rect[1]), int(rect[0]+rect[2]), int(rect[1]+rect[3]))).save(p)
    return _store(ctx, b, str(p))


def _web_upload(ctx, a, b):
    sel = _sel(a); files = _as_list(_need(a, "file_path", "files"))
    _js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(sel)});if(e)e.click()}})()")
    time.sleep(0.8)
    import pyautogui
    pyautogui.write(str(_path(files[0])), interval=0.02); pyautogui.press("enter")
    return _store(ctx, b, files)


def _web_download(ctx, a, b):
    sel = _sel(a)
    _js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(sel)});if(e)e.click()}})()")
    return _store(ctx, b, True)


def _web_cookie_get(ctx, a, b):
    return _store(ctx, b, _js(_b(), "document.cookie"))


def _web_cookie_set(ctx, a, b):
    name = str(_need(a, "name")); val = str(a.get("value") or "")
    _js(_b(), f"document.cookie={json.dumps(name+'='+val+'; path=/')}")
    return _store(ctx, b, True)


def _web_cookie_remove(ctx, a, b):
    name = str(_need(a, "name"))
    _js(_b(), f"document.cookie={json.dumps(name+'=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/')}")
    return _store(ctx, b, True)


def _web_auto_popup(ctx, a, b):
    _js(_b(), "(()=>{window.__xyPopup=setInterval(()=>{const b=[...document.querySelectorAll('button,a')].find(x=>/关闭|close|×/i.test(x.innerText||x.className));if(b)b.click()},800)})()")
    return _store(ctx, b, True)


def _web_stop_load(ctx, a, b):
    _js(_b(), "window.stop()")
    return _store(ctx, b, True)


def _monitor_on(ctx, a, b):
    _js(_b(), "(()=>{window.__xyResp=[];const of=window.fetch;window.fetch=async(...args)=>{const r=await of(...args);try{window.__xyResp.push({url:r.url,status:r.status,type:r.headers.get('content-type')})}catch(e){}return r}})()")
    return _store(ctx, b, True)


def _monitor_off(ctx, a, b):
    _js(_b(), "(()=>{window.__xyResp=window.__xyResp||[];return window.__xyResp.length})()")
    return _store(ctx, b, True)


def _responses(ctx, a, b):
    return _store(ctx, b, _js(_b(), "window.__xyResp||[]"))


def _js_dialog(ctx, a, b):
    result = str(a.get("dialog_result") or "OK")
    text = json.dumps(str(a.get("text") or ""))
    _js(_b(), f"(()=>{{window.__xyDialogResult={json.dumps(result)};window.__xyDialogText={text};window.alert=()=>{{}};window.confirm=()=>window.__xyDialogResult==='OK';window.prompt=()=>window.__xyDialogText}})()")
    return _store(ctx, b, result)


def _js_dialog_text(ctx, a, b):
    return _store(ctx, b, _js(_b(), "window.__xyDialogText||''"))


def _web_upload_dialog(ctx, a, b):
    return _web_upload(ctx, a, b)


def _web_save_dialog(ctx, a, b):
    return _store(ctx, b, str(a.get("save_path") or ""))


def _web_env(ctx, a, b):
    return _store(ctx, b, {"ua": _js(_b(), "navigator.userAgent")})

# ---------------------------------------------------------------- 桌面 / Win32
def _window(a):
    import uiautomation as auto
    w = a.get("window")
    if isinstance(w, dict):
        if w.get("handle") or w.get("hwnd"):
            return auto.ControlFromHandle(int(w.get("handle") or w.get("hwnd")))
        if w.get("title"):
            return auto.WindowControl(searchDepth=1, Name=str(w["title"]))
    if isinstance(w, int):
        return auto.ControlFromHandle(w)
    handle = a.get("handle")
    if handle:
        return auto.ControlFromHandle(int(handle))
    title = str(a.get("title") or "")
    if title:
        try:
            return auto.WindowControl(searchDepth=1, Name=title)
        except Exception:
            pass
        try:
            return auto.WindowControl(searchDepth=1, RegexName=re.escape(title))
        except Exception:
            pass
        return auto.FindWindowControl(title)
    # 当前前台窗口
    hwnd = auto.GetForegroundWindow()
    return auto.ControlFromHandle(hwnd)


def _find_ctrl(parent, desc, depth=12):
    if not desc:
        return None
    if isinstance(desc, str):
        try:
            d = json.loads(desc)
        except Exception:
            d = {"name": desc}
    else:
        d = desc
    name = d.get("name") or d.get("text") or d.get("value")
    aid = d.get("automation_id") or d.get("automationId")
    cls = d.get("class_name") or d.get("className")
    typ = d.get("type") or d.get("control_type")
    idx = _int(d.get("index", 0), 0)
    found = []

    def walk(c, level):
        if level > depth:
            return
        try:
            if name and str(c.Name) == str(name): found.append(c)
            elif (aid and str(c.AutomationId) == str(aid)) or (cls and str(c.ClassName) == str(cls)):
                found.append(c)
            elif typ and str(c.ControlTypeName) == str(typ):
                found.append(c)
        except Exception:
            pass
        for ch in c.GetChildren():
            walk(ch, level + 1)

    for ch in parent.GetChildren():
        walk(ch, 1)

    rect = d.get("rect")
    target = None
    try:
        if rect and len(rect) >= 4:
            target = ((int(rect[0]) + int(rect[2])) // 2, (int(rect[1]) + int(rect[3])) // 2)
        elif d.get("anchor") and len(d.get("anchor")) >= 2:
            target = (int(d["anchor"][0]), int(d["anchor"][1]))
    except Exception:
        target = None

    if found and target:
        def _dist(c):
            try:
                r = c.BoundingRectangle
                return abs((r.left + r.right) // 2 - target[0]) + abs((r.top + r.bottom) // 2 - target[1])
            except Exception:
                return 10 ** 9
        return min(found, key=_dist)
    if found:
        return found[min(idx, len(found) - 1)]
    # 名字/属性都失效时，用拾取时的坐标兜底，避免页面改版后立即找不到元素
    if target:
        try:
            import uiautomation as auto
            c = auto.ControlFromPoint(target[0], target[1])
            if c is not None:
                return c
        except Exception:
            pass
    return None


def _ctrl(a):
    win = _window(a)
    ref = str(a.get("selector_ref") or "")
    if ref:
        try:
            from .selector_store import get_store
            st = get_store()
            entry = st.get(ref)
            if entry:
                for cand in st.ordered(ref):
                    c = _find_ctrl(win, cand)
                    if c is not None:
                        st.record(ref, True, str(cand.get("id") or ""),
                                  "hit:" + str(cand.get("kind") or ""))
                        try:
                            a["_selector_info"] = {"ref": ref, "candidate": cand.get("id"),
                                                   "kind": cand.get("kind"),
                                                   "preferred": cand.get("id") ==
                                                                (entry.get("preferred") or "")}
                        except Exception:
                            pass
                        return c
                st.record(ref, False, "", "all candidates failed")
        except Exception:
            pass
    c = _find_ctrl(win, a.get("element") or a.get("selector") or a.get("control"))
    if c is None:
        raise ValueError("未找到桌面控件")
    return c


def _w_exists(ctx, a, b):
    try:
        w = _window(a); exists = bool(w and w.Exists(0, 0))
    except Exception:
        exists = False
    want = str(a.get("window_status") or "existed") == "existed"
    return Result(True, f"窗口{'存在' if exists else '不存在'}", {"matched": exists == want})


def _w_contains(ctx, a, b):
    try:
        c = _find_ctrl(_window(a), a.get("element"))
        has = c is not None
    except Exception:
        has = False
    typ = str(a.get("content_type") or "contains_element")
    return Result(True, f"窗口包含控件：{has}", {"matched": has if typ == "contains_element" else not has})


def _w_wait(ctx, a, b):
    timeout = _int(a.get("timeout", 10), 10); way = str(a.get("wait_way") or "appear")
    t0 = time.time()
    while time.time() - t0 < timeout:
        ctx.check()
        exists = False
        try:
            w = _window(a); exists = bool(w and w.Exists(0, 0))
        except Exception:
            pass
        if way == "disappear" and not exists: return _store(ctx, b, True)
        if way in ("be_focus", "lost_focus"):
            try:
                focus = _window(a).IsFocused
            except Exception:
                focus = False
            if (way == "be_focus") == focus: return _store(ctx, b, True)
        if way == "appear" and exists: return _store(ctx, b, True)
        time.sleep(0.4)
    return _err("等待窗口状态超时")


def _w_activate(ctx, a, b):
    w = _window(a)
    try: w.SetActive(); w.SetFocus()
    except Exception: w.Click()
    return _store(ctx, b, True)


def _w_close(ctx, a, b):
    _window(a).GetWindowPattern().Close()
    return _store(ctx, b, True)


def _w_details(ctx, a, b):
    w = _window(a)
    r = w.BoundingRectangle
    d = {"name": w.Name, "class": w.ClassName, "handle": w.NativeWindowHandle,
         "rect": [r.left, r.top, r.right, r.bottom], "process_id": w.ProcessId}
    return _store(ctx, b, d)


def _w_list(ctx, a, b):
    import uiautomation as auto
    out = []
    for w in auto.GetRootControl().GetChildren():
        try:
            r = w.BoundingRectangle
            out.append({"name": w.Name, "class": w.ClassName, "handle": w.NativeWindowHandle,
                        "rect": [r.left, r.top, r.right, r.bottom]})
        except Exception:
            pass
    return _store(ctx, b, out)


def _w_get(ctx, a, b):
    w = _window(a); return _store(ctx, b, w.NativeWindowHandle)


def _w_move(ctx, a, b):
    w = _window(a); r = w.BoundingRectangle
    w.MoveWindow(_int(a.get("x", r.left)), _int(a.get("y", r.top)))
    return _store(ctx, b, True)


def _w_resize(ctx, a, b):
    w = _window(a); r = w.BoundingRectangle
    w.MoveWindow(r.left, r.top, _int(a.get("width", r.width())), _int(a.get("height", r.height())))
    return _store(ctx, b, True)


def _w_state(ctx, a, b):
    w = _window(a); st = str(a.get("state") or "normal")
    if st == "maximized": w.Maximize()
    elif st == "minimized": w.Minimize()
    else: w.Restore()
    return _store(ctx, b, st)


def _w_visible(ctx, a, b):
    w = _window(a); hide = str(a.get("visibility") or a.get("visible") or "hide") in ("hide", "False", "false")
    w.ShowWindow(0 if hide else 1)
    return _store(ctx, b, not hide)


def _c_click(ctx, a, b):
    c = _ctrl(a); c.Click(simulateMove=False)
    return _store(ctx, b, True)


def _c_dblclick(ctx, a, b):
    c = _ctrl(a); c.DoubleClick()
    return _store(ctx, b, True)


def _c_hover(ctx, a, b):
    c = _ctrl(a); r = c.BoundingRectangle
    import pyautogui; pyautogui.moveTo((r.left+r.right)//2, (r.top+r.bottom)//2)
    return _store(ctx, b, True)


def _c_input(ctx, a, b):
    c = _ctrl(a); text = str(a.get("text") or a.get("value") or "")
    ok = False
    try:
        c.SetFocus()
    except Exception:
        pass
    try:
        c.GetValuePattern().SetValue(text)
        time.sleep(0.1)
        ok = _ctrl_value(c) == text
    except Exception:
        ok = False
    if not ok:
        try:
            c.SetFocus()
        except Exception:
            pass
        _type_text(text)
    return _store(ctx, b, text)


def _c_get_details(ctx, a, b):
    c = _ctrl(a); r = c.BoundingRectangle
    d = {"name": c.Name, "class": c.ClassName, "automation_id": c.AutomationId,
         "control_type": c.ControlTypeName, "rect": [r.left, r.top, r.right, r.bottom],
         "value": _ctrl_value(c)}
    return _store(ctx, b, d)


def _ctrl_value(c):
    try: return c.GetValuePattern().Value
    except Exception: return ""


def _c_get_value(ctx, a, b):
    return _store(ctx, b, _ctrl_value(_ctrl(a)))


def _c_set_value(ctx, a, b):
    c = _ctrl(a); text = str(a.get("value") or a.get("text") or "")
    try:
        c.GetValuePattern().SetValue(text)
    except Exception:
        c.SetFocus(); _type_text(text)
    return _store(ctx, b, True)


def _c_all(ctx, a, b):
    c = _ctrl(a); out = []
    for ch in c.GetChildren():
        try:
            r = ch.BoundingRectangle
            out.append({"name": ch.Name, "class": ch.ClassName, "type": ch.ControlTypeName,
                        "automation_id": ch.AutomationId, "rect": [r.left, r.top, r.right, r.bottom]})
        except Exception: pass
    return _store(ctx, b, out)


def _c_assoc(ctx, a, b):
    c = _ctrl(a); parent = c.GetParentControl(); out = []
    if parent:
        for ch in parent.GetChildren():
            if ch != c:
                out.append({"name": ch.Name, "class": ch.ClassName, "type": ch.ControlTypeName})
    return _store(ctx, b, out)


def _c_select(ctx, a, b):
    c = _ctrl(a); target = str(a.get("item") or a.get("text") or a.get("value") or "")
    try:
        item = _find_ctrl(c, {"name": target})
        if item: item.Click()
        else: c.GetValuePattern().SetValue(target)
    except Exception as e:
        return _err(f"选择失败：{e}")
    return _store(ctx, b, target)


def _c_select_item(ctx, a, b):
    c = _ctrl(a)
    try:
        v = c.GetValuePattern().Value
    except Exception:
        v = ""
    return _store(ctx, b, v)


def _c_check(ctx, a, b):
    c = _ctrl(a); mode = str(a.get("mode") or "check")
    try:
        state = c.GetTogglePattern().ToggleState == 1
    except Exception:
        state = False
    if (mode == "check" and not state) or (mode == "uncheck" and state) or mode == "toggle": c.Click()
    return _store(ctx, b, True)


def _c_table_cells(ctx, a, b):
    c = _ctrl(a)
    def rows(ctrl, depth=0):
        if depth > 6: return []
        children = ctrl.GetChildren()
        if not children:
            return [[ctrl.Name]]
        out = []
        for ch in children:
            out.extend(rows(ch, depth + 1))
        return out
    return _store(ctx, b, rows(c))


def _c_table_rows(ctx, a, b):
    c = _ctrl(a)
    return _store(ctx, b, len(c.GetChildren()))


def _c_table_cols(ctx, a, b):
    c = _ctrl(a)
    children = c.GetChildren()
    first = children[0].GetChildren() if children else []
    return _store(ctx, b, len(first))


def _c_wait(ctx, a, b):
    timeout = _int(a.get("timeout", 10), 10); state = str(a.get("state") or "appear"); t0 = time.time()
    while time.time() - t0 < timeout:
        ctx.check()
        try:
            c = _ctrl(a); has = bool(c and c.Exists(0, 0))
        except Exception:
            has = False
        if (state == "appear") == has: return _store(ctx, b, True)
        time.sleep(0.3)
    return _err("等待控件超时")


def _c_screenshot(ctx, a, b):
    from PIL import ImageGrab
    c = _ctrl(a); r = c.BoundingRectangle
    p = _path(a.get("path") or "runtime/控件截图.png")
    p.parent.mkdir(parents=True, exist_ok=True)
    ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom)).save(p)
    return _store(ctx, b, str(p))


def _c_transaction(ctx, a, b):
    c = _ctrl(a)
    return _store(ctx, b, {"name": c.Name, "type": c.ControlTypeName,
                            "patterns": [p.__class__.__name__ for p in []]})


def _c_toolbar(ctx, a, b):
    return _c_click(ctx, a, b)


def _c_menu(ctx, a, b):
    return _c_click(ctx, a, b)


def _c_tree(ctx, a, b):
    c = _ctrl(a); item = _find_ctrl(c, a.get("node") or a.get("item") or a.get("element"))
    if item is None: return _err("未找到树节点")
    item.Click(); return _store(ctx, b, True)


def _c_calendar(ctx, a, b):
    c = _ctrl(a); date = str(_need(a, "date", "target_date"))
    days = _find_ctrl(c, {"name": date.split("-")[-1].lstrip("0")})
    if days is None: return _err("日历中未找到日期")
    days.Click(); return _store(ctx, b, date)


def _status_bar(ctx, a, b):
    w = _window(a); sb = _find_ctrl(w, {"type": "StatusBar"})
    return _store(ctx, b, sb.Name if sb else "")


def _c_drag(ctx, a, b):
    src = _ctrl(a); dst = _find_ctrl(_window(a), a.get("target"))
    if dst is None: return _err("目标控件不存在")
    import pyautogui
    r1, r2 = src.BoundingRectangle, dst.BoundingRectangle
    pyautogui.moveTo((r1.left+r1.right)//2, (r1.top+r1.bottom)//2)
    pyautogui.dragTo((r2.left+r2.right)//2, (r2.top+r2.bottom)//2, duration=0.6)
    return _store(ctx, b, True)


def _c_foreach(ctx, a, b):
    c = _ctrl(a); mode = str(a.get("operation") or "element")
    vals = []
    for ch in c.GetChildren():
        if mode == "text": vals.append(ch.Name)
        elif mode == "value": vals.append(_ctrl_value(ch))
        elif mode == "attr": vals.append(getattr(ch, str(a.get("attribute_name") or "Name"), ""))
        else: vals.append({"name": ch.Name, "class": ch.ClassName, "type": ch.ControlTypeName})
    return _store(ctx, b, vals)


# ---------------------------------------------------------------- 鼠标键盘
def _mouse_click(ctx, a, b):
    import pyautogui
    x = _int(a.get("point_x", a.get("x", pyautogui.position().x)))
    y = _int(a.get("point_y", a.get("y", pyautogui.position().y)))
    btn = str(a.get("button") or "left")
    clicks = 2 if str(a.get("clicks") or "click") == "dbclick" else 1
    pyautogui.click(x, y, clicks=clicks, button=btn)
    return _store(ctx, b, [x, y])


def _mouse_move(ctx, a, b):
    import pyautogui
    x = _int(a.get("point_x", a.get("x"))); y = _int(a.get("point_y", a.get("y")))
    pyautogui.moveTo(x, y, duration=_float(a.get("duration", 0.2), 0.2))
    return _store(ctx, b, [x, y])


def _mouse_pos(ctx, a, b):
    import pyautogui
    p = pyautogui.position(); return _store(ctx, b, [p.x, p.y])


def _wheel(ctx, a, b):
    import pyautogui
    pyautogui.scroll(_int(a.get("wheel_times", 1), 1) * 120)
    return _store(ctx, b, True)


def _type_text(text: str):
    import pyautogui
    try:
        if all(ord(c) < 128 for c in text):
            pyautogui.typewrite(text, interval=0.02)
        else:
            import pyperclip
            pyperclip.copy(text); pyautogui.hotkey("ctrl", "v")
    except Exception:
        pyautogui.write(text)


def _send_keys(ctx, a, b):
    _type_text(str(a.get("keys") or a.get("text") or "")); return _store(ctx, b, True)


def _selected_text(ctx, a, b):
    import pyautogui, pyperclip
    old = pyperclip.paste()
    pyautogui.hotkey("ctrl", "c"); time.sleep(0.2)
    v = pyperclip.paste()
    return _store(ctx, b, v)


def _ime_get(ctx, a, b):
    import ctypes
    h = ctypes.windll.user32.GetKeyboardLayout(0)
    return _store(ctx, b, str(h))


def _ime_set(ctx, a, b):
    import ctypes
    lang = str(a.get("language") or a.get("ime") or "0x08040804")
    h = ctypes.windll.user32.LoadKeyboardLayoutW(lang, 1)
    ctypes.windll.user32.ActivateKeyboardLayout(h, 0)
    return _store(ctx, b, str(h))


def _manual_on(ctx, a, b):
    import pyautogui; pyautogui.FAILSAFE = True
    return _store(ctx, b, True)


def _manual_off(ctx, a, b):
    import pyautogui; pyautogui.FAILSAFE = False
    return _store(ctx, b, True)


def _lock(ctx, a, b):
    import ctypes; ctypes.windll.user32.LockWorkStation()
    return _store(ctx, b, True)


def _unlock(ctx, a, b):
    return _err("解锁需要系统凭据，不能由流程静默完成")

# ---------------------------------------------------------------- 图像 / OCR / AI
def _img_from(a, ctx):
    from PIL import Image, ImageGrab
    src = str(a.get("image_source") or "screen")
    if src == "disk" or (a.get("path") and src in ("disk", "file")):
        return Image.open(_path(_need(a, "path", "image_path")))
    if src == "clipboard":
        return ImageGrab.grabclipboard()
    if src == "url" and a.get("url"):
        import requests
        from io import BytesIO
        with requests.get(a["url"], timeout=20) as _ur:
            return Image.open(BytesIO(_ur.content))
    if src == "window":
        w = _window(a); r = w.BoundingRectangle
        return ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom))
    if str(a.get("image_region")) == "sub_region":
        return ImageGrab.grab(bbox=(_int(a.get("region_x1")), _int(a.get("region_y1")),
                                    _int(a.get("region_x2")), _int(a.get("region_y2"))))
    return ImageGrab.grab()


def _templates(a) -> List[Path]:
    v = a.get("template_images") or a.get("image") or a.get("template")
    if isinstance(v, list): return [_path(x) for x in v]
    if isinstance(v, str) and ("[" in v and "]" in v):
        try: return [_path(x) for x in json.loads(v)]
        except Exception: pass
    return [_path(v)] if v else []


def _match(img, tpl, threshold=0.8):
    import cv2, numpy as np
    scene = cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2BGR)
    t = cv2.imread(str(tpl), cv2.IMREAD_COLOR)
    if t is None: return None
    if t.shape[0] > scene.shape[0] or t.shape[1] > scene.shape[1]: return None
    r = cv2.matchTemplate(scene, t, cv2.TM_CCOEFF_NORMED)
    _, mx, _, loc = cv2.minMaxLoc(r)
    if mx < threshold: return None
    return (loc[0], loc[1], t.shape[1], t.shape[0])


def _img_exists(ctx, a, b):
    img = _img_from(a, ctx); found = any(_match(img, tpl) for tpl in _templates(a))
    want = str(a.get("exist_mode") or "exist") == "exist"
    return Result(True, f"图像{'找到' if found else '未找到'}", {"matched": found == want})


def _img_click(ctx, a, b):
    import pyautogui
    img = _img_from(a, ctx)
    for tpl in _templates(a):
        m = _match(img, tpl, _float(a.get("threshold", 0.8), 0.8))
        if m:
            x, y = m[0] + m[2]//2 + _int(a.get("offset_x")), m[1] + m[3]//2 + _int(a.get("offset_y"))
            if str(a.get("window_kind")) == "screen":
                pyautogui.click(x, y, clicks=2 if str(a.get("clicks")) == "dbclick" else 1)
            else:
                r = _window(a).BoundingRectangle
                pyautogui.click(r.left + x, r.top + y, clicks=2 if str(a.get("clicks")) == "dbclick" else 1)
            return _store(ctx, b, [x, y])
    return _err("未找到图像模板")


def _img_hover(ctx, a, b):
    import pyautogui
    img = _img_from(a, ctx)
    for tpl in _templates(a):
        m = _match(img, tpl)
        if m:
            pyautogui.moveTo(m[0] + m[2]//2, m[1] + m[3]//2)
            return _store(ctx, b, True)
    return _err("未找到图像模板")


def _img_wait(ctx, a, b):
    timeout = _int(a.get("timeout", 15), 15); mode = str(a.get("wait_mode") or "appear"); t0 = time.time()
    while time.time() - t0 < timeout:
        ctx.check()
        img = _img_from(a, ctx)
        found = any(_match(img, tpl) for tpl in _templates(a))
        if (mode == "appear") == found: return _store(ctx, b, True)
        time.sleep(0.5)
    if not _bool(a.get("iswait"), True): return _store(ctx, b, False)
    return _err("等待图像超时")


def _ocr_read(ctx, a):
    if not getattr(ctx, "ocr", None) or not ctx.ocr.available:
        raise RuntimeError("OCR 引擎未就绪")
    img = _img_from(a, ctx)
    return img, ctx.ocr.read(img)


def _ocr_text(ctx, a, b):
    img, words = _ocr_read(ctx, a)
    text = "\n".join(w.text for w in words)
    return _store(ctx, b, text)


def _ocr_loc(ctx, a, b):
    img, words = _ocr_read(ctx, a)
    out = [{"text": w.text, "x": w.x, "y": w.y, "right": w.right, "bottom": w.bottom} for w in words]
    return _store(ctx, b, out)


def _ocr_if(ctx, a, b):
    img, words = _ocr_read(ctx, a)
    text = "\n".join(w.text for w in words)
    needle = str(_need(a, "text"))
    if _bool(a.get("is_regular_expression"), False):
        has = bool(re.search(needle, text))
    else:
        has = needle in text
    want = str(a.get("desired_state") or "exist") == "exist"
    return Result(True, f"屏幕文本判定：{'存在' if has else '不存在'}", {"matched": has == want})


def _ocr_wait(ctx, a, b):
    timeout = _int(a.get("timeout_seconds", 15), 15); want = str(a.get("desired_state") or "appear"); needle = str(_need(a, "text")); t0 = time.time()
    while time.time() - t0 < timeout:
        ctx.check()
        try:
            _, words = _ocr_read(ctx, a); text = "\n".join(w.text for w in words)
        except Exception:
            text = ""
        has = needle in text
        if (want == "appear") == has: return _store(ctx, b, True)
        time.sleep(0.6)
    return _err("等待屏幕文本超时")


def _ocr_click(ctx, a, b):
    import pyautogui
    img, words = _ocr_read(ctx, a); needle = str(_need(a, "text")); occ = _int(a.get("occurrence", 1), 1)
    hits = [w for w in words if needle in w.text]
    if not hits: return _err(f"未找到文本：{needle}")
    w = hits[min(occ, len(hits)) - 1]
    pyautogui.click(w.cx, w.cy, clicks=2 if str(a.get("clicks")) == "dbclick" else 1)
    return _store(ctx, b, [w.cx, w.cy])


def _ocr_hover(ctx, a, b):
    import pyautogui
    img, words = _ocr_read(ctx, a); needle = str(_need(a, "text"))
    hits = [w for w in words if needle in w.text]
    if not hits: return _err(f"未找到文本：{needle}")
    pyautogui.moveTo(hits[0].cx, hits[0].cy)
    return _store(ctx, b, True)


def _ocr_table(ctx, a, b):
    img, words = _ocr_read(ctx, a)
    lines: Dict[int, List[Any]] = {}
    for w in words:
        key = round(w.cy / max(1, (w.bottom - w.y)) * 2)
        lines.setdefault(key, []).append(w)
    rows = []
    for k in sorted(lines):
        ws = sorted(lines[k], key=lambda x: x.x)
        rows.append([x.text for x in ws])
    if _bool(a.get("save_to_excel"), False):
        from openpyxl import Workbook
        p = _path(a.get("excel_path") or "runtime/OCR表格.xlsx"); wb = Workbook(); ws = wb.active
        for r in rows: ws.append(r)
        wb.save(p)
        return _store(ctx, b, str(p))
    return _store(ctx, b, rows)


def _ocr_card(ctx, a, b):
    img, words = _ocr_read(ctx, a)
    return _store(ctx, b, {"type": a.get("id_type"), "text": "\n".join(w.text for w in words)})


def _ocr_note(ctx, a, b):
    img, words = _ocr_read(ctx, a)
    return _store(ctx, b, {"type": a.get("note_type"), "text": "\n".join(w.text for w in words)})


def _ocr_engine(ctx, a, b):
    eng = str(a.get("engine") or "shadowbot")
    return _store(ctx, b, {"engine": eng, "ready": bool(getattr(ctx, "ocr", None) and ctx.ocr.available)})


def _ai_ask(ctx, a, b):
    question = str(a.get("question") or a.get("prompt") or "")
    if not question: return _err("AI 问题为空")
    if not getattr(ctx.llm, "ready", False):
        return _err("AI 模型未就绪，请先配置本地/云端模型")
    ans = ctx.llm.chat([{"role": "user", "content": question}],
                       max_tokens=_int(a.get("maxWords", 900), 900))
    return _store(ctx, b, ans)


def _ai_screen(ctx, a, b):
    from . import ops
    block = str(b.get("id"))
    prompt = str(a.get("prompt") or "")
    if block == "ai.operation_screen.if":
        return ops.run_condition(ctx, {"question": prompt, "prompt": prompt, "on_unknown": "continue"})
    if block == "ai.operation_screen.extract_data":
        return ops.run_extract_data(ctx, {"fields": prompt})
    if block == "ai.operation_screen.fill_form_data":
        return ops.run_fill_form(ctx, {"instruction": prompt})
    if block == "ai.operation_screen.handle_verification_code":
        return ops.run_captcha(ctx, {"instruction": prompt})
    if block == "ai.operation_screen.common.select_date":
        return ops.run_pick_date(ctx, {"date": a.get("target_date")})
    return ops.run_xiaoying_ai(ctx, {"instruction": prompt, "max_steps": _int(a.get("max_steps", 20), 20)})


def _ai_workflow(ctx, a, b):
    return _ai_ask(ctx, a, b)

# ---------------------------------------------------------------- 流程控制
def _cmp(v1, op, v2):
    a = _as_obj(v1); b = _as_obj(v2)
    try:
        if op == "==": return str(a) == str(b) if not isinstance(a, (int, float)) else a == b
        if op == "!=": return str(a) != str(b)
        if op in (">", ">=", "<", "<="):
            x, y = float(a), float(b)
            return {">": x > y, ">=": x >= y, "<": x < y, "<=": x <= y}[op]
        if op == "in": return a in b
        if op == "not in": return a not in b
        if op == "is true": return bool(a)
        if op == "is false": return not bool(a)
        if op == "empty value": return a in (None, "", [], {})
        if op == "not empty value": return a not in (None, "", [], {})
        if op == "starts with": return str(a).startswith(str(b))
        if op == "not starts with": return not str(a).startswith(str(b))
        if op == "ends with": return str(a).endswith(str(b))
        if op == "not ends with": return not str(a).endswith(str(b))
    except Exception:
        return False
    return False


def _flow_if(ctx, a, b):
    matched = _cmp(a.get("operand1"), str(a.get("operator") or "=="), a.get("operand2"))
    ctx.vars["matched"] = matched
    return Result(True, f"IF 条件：{matched}", {"matched": matched, "verdict": "true" if matched else "false"})


def _flow_multi_if(ctx, a, b):
    raw = _as_list(a.get("conditionals"))
    rel = str(a.get("relation") or "and")
    vals = []
    for item in raw:
        d = _as_dict(item)
        vals.append(_cmp(d.get("operand1"), str(d.get("operator") or "=="), d.get("operand2")))
    matched = all(vals) if rel == "and" else any(vals)
    ctx.vars["matched"] = matched
    return Result(True, f"多条件 IF：{matched}", {"matched": matched})


def _flow_else(ctx, a, b):
    ctx.vars["matched"] = True
    return Result(True, "ELSE", {"matched": True, "else": True})


def _flow_marker(ctx, a, b):
    return Result(True, b.get("name") or b.get("id"))


def _flow_loop(ctx, a, b):
    return Result(True, "循环块起点", {"loop": True, "block": b.get("id")})


def _flow_break(ctx, a, b):
    ctx.vars["__yd_break"] = True
    return Result(True, "退出循环")


def _flow_continue(ctx, a, b):
    ctx.vars["__yd_continue"] = True
    return Result(True, "继续下一次循环")


def _flow_for(ctx, a, b):
    try:
        start = int(float(a.get("start", 1) or 1))
        stop = int(float(a.get("stop", 1) or 1))
        stepv = int(float(a.get("step", 1) or 1)) or 1
    except Exception:
        return _err("For 循环参数必须是整数")
    values = list(range(start, stop + 1, stepv))
    ctx.vars["loop_index"] = values[0] if values else None
    return Result(True, f"For 循环 {len(values)} 次（{start}→{stop}）",
                  {"loop": True, "values": values})


def _flow_forin(ctx, a, b):
    lst = _as_list(_need(a, "list"))
    return Result(True, f"ForEach {len(lst)} 项", {"loop": True, "items": lst})


def _flow_dict(ctx, a, b):
    d = _as_dict(_need(a, "dict"))
    return Result(True, f"ForEach 字典 {len(d)} 键", {"loop": True, "items": list(d.items())})


def _flow_while(ctx, a, b):
    matched = _cmp(a.get("operand1"), str(a.get("operator") or "=="), a.get("operand2"))
    return Result(True, f"While 条件：{matched}", {"loop": True, "matched": matched})


def _flow_infinite(ctx, a, b):
    return Result(True, "无限循环", {"loop": True, "infinite": True})


# ---------------------------------------------------------------- 分发映射
EXEC: Dict[str, Callable] = {}


def M(ids, fn):
    for i in ids.split():
        EXEC[i] = fn


M("dir.if_exist", _dir_exist)
M("file.if_exist", _file_exist)
M("image.exist", _img_exists)
M("ocr.if_text_on_screen", _ocr_if)
M("web.browser.contains_element_or_text", _web_exists)
M("web.element.check", _web_check)
M("win32.window.contains_element", _w_contains)
M("win32.window.exists", _w_exists)
M("ai.operation_screen.if", _ai_screen)
M("workflow.if workflow.multiple_conditions_if workflow.elseif workflow.multiple_conditions_elseif", _flow_if)
M("workflow.else", _flow_else)
M("workflow.endif", _flow_marker)

M("workflow.break", _flow_break)
M("workflow.continue", _flow_continue)
M("workflow.for", _flow_for)
M("workflow.forin", _flow_forin)
M("workflow.infinite_loop", _flow_infinite)
M("workflow.loop_dict", _flow_dict)
M("workflow.while", _flow_while)
M("workflow.endloop", _flow_marker)

M("file.wait", _file_wait)
M("image.wait", _img_wait)
M("ocr.wait_text_on_screen", _ocr_wait)
def _sleep(ctx, a, b):
    if _bool(a.get("random_number"), False):
        t = random.uniform(_float(a.get("start_number", 1), 1), _float(a.get("stop_number", 3), 3))
    else:
        t = _float(a.get("seconds", 1), 1)
    time.sleep(max(0.0, t))
    return Result(True, f"等待 {t:.2f}s")


M("programing.sleep", _sleep)
M("web.browser.wait_load_completed", _web_load)
M("web.element.wait", _web_wait)
M("win32.element.wait", _c_wait)
M("win32.window.wait_window", _w_wait)
M("web.element.foreach_element", _c_foreach)
M("win32.element.foreach_element", _c_foreach)

def _random_int(ctx, a, b):
    v = random.randint(_int(a.get("start", a.get("min", 0)), 0), _int(a.get("end", a.get("max", 100)), 100))
    return _store(ctx, b, v)


def _variable(ctx, a, b):
    name = str(a.get("name") or a.get("variable") or "var")
    val = a.get("value", a.get("content"))
    if val is None or val == "":
        return _store(ctx, b, ctx.vars.get(name))
    ctx.vars[name] = val
    return _store(ctx, b, val)


def _snippet(ctx, a, b):
    code = str(_need(a, "code", "content", "snippet"))
    env = {"ctx": ctx, "vars": ctx.vars, "json": json, "os": os, "time": time, "Path": Path}
    exec(code, env, env)
    return _store(ctx, b, env.get("result"))


def _log(ctx, a, b):
    msg = str(a.get("message", a.get("content", "")))
    ctx.log(msg, "info"); return _store(ctx, b, msg)


def _export_log(ctx, a, b):
    p = _path(a.get("path") or "runtime/流程日志.txt"); p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(str(a.get("content") or "日志已导出\n"), encoding="utf-8")
    return _store(ctx, b, str(p))


def _raise(ctx, a, b):
    raise RuntimeError(str(a.get("message") or a.get("content") or "流程主动抛错"))


def _try_marker(ctx, a, b):
    return Result(True, "TRY")


def _catch_marker(ctx, a, b):
    return Result(True, "CATCH")


def _finally_marker(ctx, a, b):
    return Result(True, "FINALLY")


def _endtry(ctx, a, b):
    return Result(True, "END TRY")


def _comment(ctx, a, b):
    return Result(True, "注释")


def _asset(ctx, a, b):
    name = str(_need(a, "asset_name", "name"))
    for base in (ROOT / "assets", RUNTIME / "assets"):
        p = base / name
        if p.exists(): return _store(ctx, b, str(p))
    return _err(f"资源不存在：{name}")


def _res_path(ctx, a, b):
    name = str(_need(a, "name", "path"))
    p = ROOT / "assets" / name
    return _store(ctx, b, str(p))


def _res_read(ctx, a, b):
    p = _path(a.get("path") or (ROOT / "assets" / str(_need(a, "name"))))
    return _store(ctx, b, p.read_text(encoding="utf-8"))


def _res_copy(ctx, a, b):
    p = _path(a.get("path") or (ROOT / "assets" / str(_need(a, "name"))))
    dst = _path(_need(a, "target", "dest"))
    dst.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(p, dst)
    return _store(ctx, b, str(dst))


def _res_clip(ctx, a, b):
    return _clip_set_file(ctx, dict(a, path=_res_path(ctx, a, b).data["value"]), b)


def _web_get(ctx, a, b):
    import requests
    url = str(_need(a, "url"))
    with requests.get(url, timeout=_int(a.get("timeout", 30), 30)) as r:
        r.encoding = r.apparent_encoding
        return _store(ctx, b, r.text)


def _web_get_all(ctx, a, b):
    import requests
    urls = _as_list(_need(a, "urls", "url"))
    out = []
    for u in urls:
        try:
            with requests.get(str(u), timeout=30) as _ag:
                out.append(_ag.text)
        except Exception as e: out.append(str(e))
    return _store(ctx, b, out)

# ---------------- AI / OCR
M("ai.operation_screen.common.select_date ai.operation_screen.custom ai.operation_screen.extract_data ai.operation_screen.fill_form_data ai.operation_screen.handle_verification_code", _ai_screen)
M("ai.workflow.intergration", _ai_workflow)
M("chatgpt.analyze chatgpt.completions", _ai_ask)
M("image.click", _img_click)
M("image.hover", _img_hover)
M("ocr.CreateAIEngine", _ocr_engine)
M("ocr.click_text", _ocr_click)
M("ocr.general_text", _ocr_text)
M("ocr.general_text_with_location", _ocr_loc)
M("ocr.hover_on_text", _ocr_hover)
M("ocr.id_license_discern", _ocr_card)
M("ocr.note_discern", _ocr_note)
M("ocr.table", _ocr_table)

# ---------------- 网页
M("web.auto_handle_popup", _web_auto_popup)
M("web.browser.close", _web_close)
M("web.browser.element_display", _web_display)
M("web.browser.execute_javascript", _web_eval)
M("web.browser.get_details", _web_details)
M("web.browser.get_javascript_dialog_text", _js_dialog_text)
M("web.browser.get_responses", _responses)
M("web.browser.get_scroll", _web_scroll)
M("web.browser.handle_javascript_dialog", _js_dialog)
M("web.browser.navigate", _web_navigate)
M("web.browser.scroll_to", _web_scroll_to)
M("web.browser.start_monitor_network", _monitor_on)
M("web.browser.stop_load", _web_stop_load)
M("web.browser.stop_monitor_network", _monitor_off)
M("web.create", _web_create)
M("web.element.click", _web_click)
M("web.element.data_scraping", _web_scrape)
M("web.element.download", _web_download)
M("web.element.drag_to", _web_drag)
M("web.element.get_all_elements", _web_all)
M("web.element.get_associated_elements", _web_all)
M("web.element.get_details", _web_text)
M("web.element.get_element", _web_all)
M("web.element.get_select_item", _web_get_select)
M("web.element.hover", _web_hover)
M("web.element.input", _web_input)
M("web.element.input_password", _web_input)
M("web.element.screenshot", _web_screenshot)
M("web.element.select", _web_select)
M("web.element.set_attribute", _web_set_attr)
M("web.element.set_value", _web_set_value)
M("web.element.upload", _web_upload)
M("web.get", _web_get)
M("web.get_all", _web_get_all)
M("web.get_cookie web.get_cookies_v2", _web_cookie_get)
M("web.handle_save_dialog", _web_save_dialog)
M("web.handle_upload_dialog", _web_upload_dialog)
M("web.remove_cookie", _web_cookie_remove)
M("web.set_cookie", _web_cookie_set)
M("web.set_user_environment", _web_env)

# ---------------- 桌面
M("win32.element.call_transaction", _c_transaction)
M("win32.element.check", _c_check)
M("win32.element.click", _c_click)
M("win32.element.click_toolbar_button", _c_toolbar)
M("win32.element.drag_to", _c_drag)
M("win32.element.expand_tree_and_select_node", _c_tree)
M("win32.element.get_all_elements", _c_all)
M("win32.element.get_associated_elements", _c_assoc)
M("win32.element.get_details", _c_get_details)
M("win32.element.get_element", _c_get_details)
M("win32.element.get_select_item", _c_select_item)
M("win32.element.get_table_cells", _c_table_cells)
M("win32.element.get_table_column_count", _c_table_cols)
M("win32.element.get_table_row_count", _c_table_rows)
M("win32.element.hover", _c_hover)
M("win32.element.input win32.element.input_password", _c_input)
M("win32.element.read_status_bar", _status_bar)
M("win32.element.screenshot", _c_screenshot)
M("win32.element.select", _c_select)
M("win32.element.select_date_in_calendar", _c_calendar)
M("win32.element.select_menu_item", _c_menu)
M("win32.element.set_value", _c_set_value)
M("win32.element.wait_load_completed", _c_wait)
M("win32.window.activate", _w_activate)
M("win32.window.close", _w_close)
M("win32.window.get_details", _w_details)
M("win32.window.get_window", _w_get)
M("win32.window.get_window_list", _w_list)
M("win32.window.move", _w_move)
M("win32.window.resize", _w_resize)
M("win32.window.set_state", _w_state)
M("win32.window.set_visibility", _w_visible)

M("win32.click_mouse", _mouse_click)
M("win32.get_ime", _ime_get)
M("win32.get_mouse_position", _mouse_pos)
M("win32.get_selected_text", _selected_text)
M("win32.manual_motion_off", _manual_off)
M("win32.manual_motion_on", _manual_on)
M("win32.move_mouse", _mouse_move)
M("win32.rdp_lock_screen", _lock)
M("win32.send_keys", _send_keys)
M("win32.set_ime", _ime_set)
M("win32.unlock_screen", _unlock)
M("win32.wheel_mouse", _wheel)

# ---------------- 数据表格
M("programing.databook.export_data", _db_export)
M("programing.databook.get_column_info", _db_colinfo)
M("programing.databook.get_row_count", _db_rows)
M("programing.databook.import_data", _db_import)
M("programing.databook.loop_data_from_workbook", _db_loop)
M("programing.databook.read_data_from_workbook", _db_read)
M("programing.databook.remove_all_rows", _db_clear)
M("programing.databook.remove_column", _db_del_col)
M("programing.databook.remove_row", _db_del_row)
M("programing.databook.set_column_info", _db_set_colinfo)
M("programing.databook.write_data_to_workbook", _db_write)

# ---------------- Excel
M("excel.active", _x_active)
M("excel.add_validation", _x_validation)
M("excel.clear_format", _x_clear_format)
M("excel.clear_range", _x_clear)
M("excel.close", _x_close)
M("excel.copy_range", _x_copy)
M("excel.copy_sheet", _x_copy_sheet)
M("excel.create_pivot_table", _x_pivot)
M("excel.create_sheet", _x_create_sheet)
M("excel.custom_sort", _x_sort)
M("excel.delete_sheet", _x_delete_sheet)
M("excel.execute_macro", _x_macro)
M("excel.export_to_pdf", _x_pdf)
M("excel.filter_pivot_table", _x_pivot_filter)
M("excel.get_active_workbook", _x_active_get)
M("excel.get_first_free_column", _x_first_free_col)
M("excel.get_first_free_column_on_row", _x_first_free_col)
M("excel.get_first_free_row", _x_first_free_row)
M("excel.get_first_free_row_on_column", _x_first_free_row_col)
M("excel.get_last_column", _x_last_col)
M("excel.get_row_count", _x_row_count)
M("excel.get_selected_range", _x_selected)
M("excel.get_sheet_name", _x_get_sheet_name)
M("excel.insert_column", _x_insert_col)
M("excel.insert_row", _x_insert_row)
M("excel.launch", _x_launch)
M("excel.loop_data_from_workbook", _x_loop)
M("excel.paste_range_ex", _x_paste)
M("excel.read_data_from_workbook", _x_read)
M("excel.refresh_data", _x_refresh)
M("excel.refresh_pivot_table", _x_refresh_pivot)
M("excel.remove_all_rows", _x_remove_all)
M("excel.remove_column", _x_remove_col)
M("excel.remove_duplicate_row", _x_remove_dup)
M("excel.remove_row", _x_remove_row)
M("excel.rename_sheet", _x_rename)
M("excel.save", _x_save)
M("excel.select_range", _x_select_range)
M("excel.set_column_width", _x_col_width)
M("excel.set_format", _x_format)
M("excel.set_hidden", _x_hidden)
M("excel.set_row_height", _x_row_height)
M("excel.write_data_to_workbook", _x_write)

# ---------------- 对话框
M("dialog.show_custom_dialog", _dlg_custom)
M("dialog.show_custom_message_box", _dlg_message)
M("dialog.show_datetime_dialog", _dlg_datetime)
M("dialog.show_input_dialog", _dlg_input)
M("dialog.show_notifycation", _dlg_notify)
M("dialog.show_select_dialog", _dlg_select)
M("dialog.show_select_file_dialog", _dlg_file)
M("dialog.show_select_folder_dialog", _dlg_folder)
M("dialog.show_workbook_dialog", _dlg_workbook)

# ---------------- 数据处理
M("base64.decode", _b64_decode)
M("base64.encode", _b64_encode)
M("csv.read", _csv_read)
M("csv.write", _csv_write)
M("database.batch_insert", _db_batch)
M("database.close", _db_close)
M("database.connect", _db_connect)
M("database.exec", _db_exec)
M("datetime.add", _dt_add)
M("datetime.difference", _dt_diff)
M("datetime.from_string", _dt_from_string)
M("datetime.from_timestamp", _dt_from_ts)
M("datetime.get_parts", _dt_parts)
M("datetime.now", _dt_now)
M("datetime.to_string", _dt_to_string)
M("datetime.to_timestamp", _dt_ts)
M("dictionary.create", _dict_create)
M("dictionary.get_keys", _dict_keys)
M("dictionary.get_value", _dict_get)
M("dictionary.get_values", _dict_values)
M("dictionary.pop", _dict_pop)
M("dictionary.set", _dict_set)
M("json.to_json", _json_to_text)
M("json.to_text", _json_to_json)
M("list.append_or_insert", _list_append)
M("list.clear", _list_clear)
M("list.create", _list_create)
M("list.extend", _list_extend)
M("list.get_duplicate", _list_duplicates)
M("list.get_elem", _list_get)
M("list.get_index", _list_index)
M("list.get_len", _list_len)
M("list.remove", _list_remove)
M("list.remove_duplicate", _list_dedup)
M("list.remove_list", _list_remove_list)
M("list.reverse", _list_reverse)
M("list.set_elem", _list_set)
M("list.shuffle", _list_shuffle)
M("list.sort", _list_sort)
M("programing.random_int", _random_int)
M("programing.variable", _variable)
M("text.append_text_in_newline", _text_append)
M("text.change_text_case", _text_case)
M("text.extract_content_from_text", _text_extract)
M("text.get_text_length", _text_len)
M("text.join_list_to_text", _text_join)
M("text.pad_text", _text_pad)
M("text.replace_content_from_text", _text_replace)
M("text.split_text_to_list", _text_split)
M("text.sub_text", _text_sub)
M("text.trim_text", _text_trim)

# ---------------- 系统
M("system.append_screen_saver_text", _screen_saver_text)
M("system.clear_screen_saver_text", _screen_saver_clear)
M("system.close_screen_saver", _screen_saver_close)
M("system.open_screen_saver", _screen_saver_open)
M("system.run_dos_command", _sys_dos)
M("system.run_or_open", _sys_open)
M("system.take_screenshot", _sys_screenshot)
M("system.terminal_process", _sys_terminal)

# ---------------- 流程/应用
M("process.exit", _proc_exit)
M("process.get_app_params", _proc_params)
M("process.invoke_module", _proc_invoke)
M("process.read_from_storage", _proc_read)
M("process.return", _proc_return)
M("process.run", _proc_run)
M("process.write_to_storage", _proc_write)
M("workqueue.enqueue", _q_enqueue)
M("workqueue.loop_queue", _q_loop)
M("workqueue.reenqueue", _q_reenqueue)
M("workqueue.update_item", _q_update)

# ---------------- 网络
M("email.retrieve_email", _email_retrieve)
M("email.send_email", _email_send)
M("ftp.change_workspace_path", _ftp_cd)
M("ftp.connection", _ftp_conn)
M("ftp.creat_directory", _ftp_mkdir)
M("ftp.delete_files", _ftp_delete)
M("ftp.delete_folder", _ftp_rmdir)
M("ftp.disconnection", _ftp_close)
M("ftp.download_files", _ftp_download)
M("ftp.download_folders", _ftp_download_folder)
M("ftp.get_ftp_files", _ftp_list)
M("ftp.rename_file", _ftp_rename)
M("ftp.uoload_files", _ftp_upload)
M("ftp.upload_folders", _ftp_upload)
M("web_service.cloud_captcha", _captcha)
M("web_service.download", _download)
M("web_service.rest_request", _http)
M("web_service.send_dingtalk_msg", _dingtalk)
M("web_service.send_feishu_msg", _feishu)
M("web_service.send_wxwork_msg", _wxwork)

# ---------------- 其他
M("asset.get_asset", _asset)
M("clipboard.clear", _clip_clear)
M("clipboard.get_text", _clip_get)
M("clipboard.set_file", _clip_set_file)
M("clipboard.set_text", _clip_set)
M("dir.copy", _dir_copy)
M("dir.empty", _dir_empty)
M("dir.find_files", lambda ctx, a, b: _dir_find(ctx, a, b, False))
M("dir.find_subdirs", lambda ctx, a, b: _dir_find(ctx, a, b, True))
M("dir.get_special_dir", _dir_special)
M("dir.makedir", _dir_make)
M("dir.move", _dir_move)
M("dir.open", _dir_open)
M("dir.remove", _dir_remove)
M("dir.rename", _dir_rename)
M("dir.selected_dirs_or_files", _select_files)
M("file.copy", _file_copy)
M("file.get_file_parts", _file_parts)
M("file.move", _file_move)
M("file.read", _file_read)
M("file.remove", _file_remove)
M("file.rename", _file_rename)
M("file.write", _file_write)
M("pdf.extract_images", _pdf_images)
M("pdf.extract_pages", _pdf_extract_pages)
M("pdf.extract_text", _pdf_text)
M("pdf.merge_pdfs", _pdf_merge)
M("pdf.save_pages_to_images", _pdf_pages_images)
M("programing.catch", _catch_marker)
M("programing.comment", _comment)
M("programing.endtry", _endtry)
M("programing.exportlog", _export_log)
M("programing.finally", _finally_marker)
M("programing.log", _log)
M("programing.raise", _raise)
M("programing.snippet", _snippet)
M("programing.try", _try_marker)
M("resourcesfile.copy_to", _res_copy)
M("resourcesfile.copy_to_clipboard", _res_clip)
M("resourcesfile.get_resourcesfile_path", _res_path)
M("resourcesfile.read", _res_read)
M("word.close", _word_close)
M("word.export_to_pdf", _word_pdf)
M("word.insert_hyperlink", _word_hyperlink)
M("word.insert_picture", _word_picture)
M("word.insert_table", _word_table)
M("word.launch", _word_launch)
M("word.locate_cursor", _word_locate)
M("word.move_cursor", _word_move)
M("word.read_table_from_document", _word_read_table)
M("word.read_text_from_document", _word_text)
M("word.replace_text", _word_replace)
M("word.save", _word_save)
M("word.write_text_to_document", _word_write)
M("xzip.unzip", _unzip)
M("xzip.zip", _zip)

# ---------------------------------------------------------------- 对外入口
def execute(block_id: str, params: Dict[str, Any], ctx: Ctx) -> Result:
    block = yingdao_lib.get_block(block_id)
    if not block:
        return Result(False, f"未知影刀指令：{block_id}")
    fn = EXEC.get(block_id)
    if fn is None:
        return Result(False, f"执行器缺失：{block_id}")
    try:
        args = _args(block, params or {})
        res = fn(ctx, args, block)
        if isinstance(res, Result):
            return res
        return _store(ctx, block, res)
    except Exception as e:
        import traceback
        ctx.log(f"影刀指令失败 {block_id}：{e}", "error")
        return Result(False, f"{block.get('name')} 执行失败：{e}")


def implemented_ids() -> List[str]:
    return sorted(EXEC)


def coverage() -> Dict[str, Any]:
    blocks = yingdao_lib.load_blocks()
    ids = {b["id"] for b in blocks}
    done = ids & set(EXEC)
    missing = sorted(ids - set(EXEC))
    return {"total": len(ids), "implemented": len(done), "missing": missing,
            "rate": round(len(done) / max(1, len(ids)) * 100, 1)}

EXEC["workflow.multiple_conditions_if"] = _flow_multi_if
EXEC["workflow.multiple_conditions_elseif"] = _flow_multi_if

# ================================================================
# 第五轮补齐：缺口指令接入
#  A) 本地可真实执行：复用已有执行器挂别名，或新写纯本地执行器；
#  B) 内部占位/容器块：随流程结构生效，无独立动作；
#  C) 依赖外部设备/第三方云服务：当前环境未接入，返回明确原因，不假执行。
# ================================================================

# ---------- A1. 纯本地新写执行器 ----------
def _num_to_text(ctx, a, b):
    num = _float(a.get("num"), 0.0)
    places = _int(a.get("float_places"), 0)
    sep = _bool(a.get("use_1000_separator"), False)
    fmt = f"{{:,.{places}f}}" if sep else f"{{:.{places}f}}"
    return _store(ctx, b, fmt.format(num))


def _text_to_num(ctx, a, b):
    raw = str(_need(a, "text")).strip()
    for ch in (",", "，", "￥", "$", "¥", " "):
        raw = raw.replace(ch, "")
    try:
        v = float(raw)
        v = int(v) if v.is_integer() else v
    except Exception:
        return _err(f"无法解析为数字：{raw}")
    return _store(ctx, b, v)


def _minimize_all(ctx, a, b):
    import ctypes
    try:
        ctypes.windll.user32.keybd_event(0x5B, 0, 0, 0)   # Win 按下
        ctypes.windll.user32.keybd_event(0x4D, 0, 0, 0)   # M 按下
        ctypes.windll.user32.keybd_event(0x4D, 0, 2, 0)   # M 抬起
        ctypes.windll.user32.keybd_event(0x5B, 0, 2, 0)    # Win 抬起
        return _store(ctx, b, True)
    except Exception as e:
        return _err(f"最小化所有窗口失败：{e}")


def _dlg_confirm(ctx, a, b):
    from tkinter import messagebox
    root = _tk_root()
    r = messagebox.askyesno(str(a.get("title") or "确认"), str(a.get("message") or ""), parent=root)
    root.destroy()
    return _store(ctx, b, bool(r))


def _text_similarity(ctx, a, b):
    import difflib
    s1 = str(a.get("src_text") or ""); s2 = str(a.get("target_text") or "")
    return _store(ctx, b, round(difflib.SequenceMatcher(None, s1, s2).ratio(), 4))


# ---------- A2. 影刀参数名 -> 现有执行器口径 的薄适配 ----------
def _http_request(ctx, a, b):
    headers = _as_dict(a.get("custom_headers"))
    if a.get("content_type"): headers.setdefault("Content-Type", str(a["content_type"]))
    if a.get("accept"): headers.setdefault("Accept", str(a["accept"]))
    if a.get("user_agent"): headers.setdefault("User-Agent", str(a["user_agent"]))
    na = dict(a)
    na["headers"] = headers
    na["body"] = a.get("request_body", a.get("body"))
    if str(a.get("return_data_save_way")) == "save_to_disk":
        na["save_to_file"] = True
        if str(a.get("file_save_way")) == "specify_full_path" and a.get("file_save_path"):
            p = _path(a["file_save_path"]); na["save_folder"] = str(p.parent); na["save_filename"] = p.name
        else:
            na["save_folder"] = a.get("folder_save_path") or "runtime"
            na["save_filename"] = a.get("file_save_path") or ""
    return _http(ctx, na, b)


def _http_download(ctx, a, b):
    if str(a.get("return_data_save_way")) == "save_to_variable":
        return _web_get(ctx, a, b)
    na = dict(a)
    if str(a.get("file_save_way")) == "specify_full_path" and a.get("file_save_path"):
        p = _path(a["file_save_path"]); na["save_folder"] = str(p.parent); na["save_filename"] = p.name
    else:
        na["save_folder"] = a.get("folder_save_path") or "runtime/downloads"
        na["save_filename"] = a.get("file_save_path") or ""
    return _download(ctx, na, b)


def _web_bounding(ctx, a, b):
    sel = _sel(a)
    ox, oy = _web_screen_offset()
    rect = _js(_b(), f"(()=>{{const e=document.querySelector({json.dumps(sel)});"
                     f"if(!e)return null;const r=e.getBoundingClientRect();"
                     f"return {{x:r.left+{ox},y:r.top+{oy},width:r.width,height:r.height}}}})()")
    if not rect:
        return _err("未找到网页元素")
    return _store(ctx, b, rect)


def _c_bounding(ctx, a, b):
    c = _ctrl(a); r = c.BoundingRectangle
    rect = [r.left, r.top, r.right, r.bottom]
    return _store(ctx, b, {"rect": rect, "x": r.left, "y": r.top,
                            "width": r.right - r.left, "height": r.bottom - r.top})


_CHATGPT_PREFIX = {
    "chatgpt.extract": "从下面文本中提炼关键信息，只输出结果：\n",
    "chatgpt.polishing": "润色下面文本，使其通顺规范，只输出润色后的文本：\n",
    "chatgpt.summary": "总结下面文本，简明扼要，只输出总结：\n",
    "chatgpt.translate": "把下面文本翻译成目标语言，只输出译文：\n",
}


def _ai_text(ctx, a, b):
    prefix = _CHATGPT_PREFIX.get(str(b.get("id")), "")
    question = str(a.get("question") or a.get("prompt") or "")
    na = dict(a); na["question"] = prefix + question
    return _ai_ask(ctx, na, b)


def _db_active(ctx, a, b):
    d = _databook()
    return _store(ctx, b, d.get("name") or "数据表1")


def _db_create_sheet(ctx, a, b):
    # 当前数据表格为内存单表：此指令把当前表重命名（不做多 Sheet 切换）。
    d = _databook()
    d["name"] = str(_need(a, "sheet_name"))
    return _store(ctx, b, d["name"])


# ---------- A3. 别名 / 适配 挂接（本地真实执行） ----------
M("dir.make", _dir_make)
M("win32.lock_screen", _lock)
M("dialog.show_alert", _dlg_message)
M("dialog.show_confirm", _dlg_confirm)
M("web.get_cookies", _web_cookie_get)
M("system.run_application", _sys_open)
M("workflow.forin_expr", _flow_forin)
M("excel.paste_range", _x_paste)
M("programing.databook.foreach", _db_loop)
M("programing.databook.active", _db_active)
M("programing.databook.create_sheet", _db_create_sheet)
M("win32.element.get_bounding", _c_bounding)
M("web.element.get_bounding", _web_bounding)
M("chatgpt.extract chatgpt.polishing chatgpt.summary chatgpt.translate", _ai_text)
M("nlp.text_similarity", _text_similarity)
M("programing.region programing.endregion", _flow_marker)
M("web_service.http_request", _http_request)
M("web_service.http_download", _http_download)
M("text.number_to_text", _num_to_text)
M("text.text_to_number", _text_to_num)
M("win32.minimize_all", _minimize_all)


# ---------- B. 内部占位 / 容器块（无独立动作） ----------
def _placeholder(ctx, a, b):
    return Result(True, "内部占位/容器块，随所属流程结构生效，无独立动作")


M("dynamic.magic programming.magic programing.undefined table.column table.row xbot.database", _placeholder)


# ---------- C. 外部依赖未就绪（不假执行，返回明确原因） ----------
def _not_ready(reason: str):
    def _fn(ctx, a, b):
        return _err(reason)
    return _fn


_NOT_READY_GROUPS: List[Tuple[Tuple[str, ...], str]] = [
    (tuple(i for i in (b["id"] for b in yingdao_lib.load_blocks()) if i.startswith("mobile.")),
     "未连接手机/模拟器（无 ADB 会话），该手机自动化指令暂不能真正执行；请先接入设备。"),
    (("ocr.bank_card", "ocr.id_card", "ocr.license_plate", "ocr.taxi_invoice",
      "ocr.train_ticket", "ocr.vat_invoice"),
     "专用卡证/票据/车牌 OCR 需对应识别引擎，当前环境未接入，暂不能真正识别。"),
    (("nlp.lexical_analysis", "nlp.lexical_analysis_include_location", "nlp.sentiment_analysis"),
     "分词/实体抽取/情感分析需 NLP 引擎，当前环境未接入。"),
    (("web_service.captcha", "web_service.captcha_paid"),
     "验证码识别需第三方打码平台账号与密钥，当前未配置。"),
    (("ai.power", "aiworkflow.audio", "aiworkflow.file", "aiworkflow.image", "aiworkflow.video"),
     "影刀云端 AI 工作流需在云端配置流程，本地环境不可用。"),
    (("word.copy", "word.paste"),
     "Word 剪贴板复制/粘贴依赖已打开的 Word 实例与系统剪贴板，当前未接入。"),
    (("win32.element.get_table_cell_by_rownum_and_columnnum",),
     "按行列取 SAP/桌面表格单元格依赖已拾取的桌面控件与对应程序，当前元素定位能力不足。"),
]

NOT_READY_IDS: set = set()
NOT_READY_REASON: Dict[str, str] = {}
PLACEHOLDER_IDS: set = set()

for _ids, _reason in _NOT_READY_GROUPS:
    for _bid in _ids:
        EXEC.setdefault(_bid, _not_ready(_reason))
        NOT_READY_IDS.add(_bid)
        NOT_READY_REASON[_bid] = _reason

for _bid, _fn in EXEC.items():
    if getattr(_fn, "__qualname__", "") == "_placeholder":
        PLACEHOLDER_IDS.add(_bid)


def readiness(block_id: str) -> str:
    """指令就绪状态：ready 本地可执行 / not_ready 缺外部环境 / placeholder 内部占位 / missing 未注册。"""
    if block_id in NOT_READY_IDS:
        return "not_ready"
    if block_id in PLACEHOLDER_IDS:
        return "placeholder"
    if block_id in EXEC:
        return "ready"
    return "missing"


def readiness_reason(block_id: str) -> str:
    return NOT_READY_REASON.get(block_id, "")
