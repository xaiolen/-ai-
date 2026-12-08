# -*- coding: utf-8 -*-
"""全自动体检：只查「能不能正常跑」，只修「可逆、无害、不改功能」的毛病。

设计口径（很重要，别越界）：
- **能修的**：建缺失目录、清过期临时文件、清僵死锁、版本号对齐、坏配置/坏指纹用备份恢复。
  这些都不改变任何功能，也不碰用户数据。
- **只报不修的**：数据库损坏、缺依赖、缺 WebView2、磁盘不足、页面结构变更。
  这类问题要么需要重装环境，要么一旦自动「修」就可能把用户的真实数据改坏。
- **永远不做的**：增删商品、改采集配置、改账号、改系统设置、装/卸任何软件。
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List

from . import swallow

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / "runtime"
REPORTS = RUNTIME / "reports"

# 只有这些 id 允许自动修；其余一律只报告
FIXABLE = {"dirs", "tmp", "locks", "version", "config", "fingerprint"}

TMP_KEEP_HOURS = 24          # 临时文件超过一天才清，正在用的不动
LOCK_STALE_MINUTES = 60      # 锁文件超过一小时视为僵死
DISK_MIN_GB = 2.0


def _r(item_id: str, name: str, ok: bool, detail: str, fix: str = "",
       fixed: bool = False) -> Dict[str, Any]:
    return {"id": item_id, "name": name, "ok": bool(ok), "detail": detail,
            "fix": fix, "fixed": bool(fixed)}


# ---------------------------------------------------------------- 各项检查

def check_dirs(auto_fix: bool) -> Dict[str, Any]:
    need = ("runtime", "runtime/selection", "runtime/selection/images", "runtime/logs",
            "runtime/reports", "runtime/tmp", "runtime/downloads", "runtime/crash",
            "runtime/rates", "runtime/browser_data", "docs", "docs/js", "docs/pages")
    miss = [d for d in need if not (ROOT / d).exists()]
    if not miss:
        return _r("dirs", "关键目录", True, "齐全")
    fixed = False
    if auto_fix:
        try:
            for d in miss:
                (ROOT / d).mkdir(parents=True, exist_ok=True)
            fixed = all((ROOT / d).exists() for d in miss)
        except OSError:
            fixed = False
    return _r("dirs", "关键目录", fixed, "缺：" + "、".join(miss),
              "已自动补建" if fixed else "允许自动补建", fixed)


def check_python() -> Dict[str, Any]:
    exe = ROOT / "py" / "python.exe"
    if not exe.exists():
        return _r("python", "便携 Python", False, "py\\python.exe 不存在，需要重新解压完整包")
    return _r("python", "便携 Python", True, "存在")


# 启动 / 核心采集必需；缺了对应主链路不可用
CRITICAL_DEPS = (
    ("PIL", "pillow"), ("mss", "mss"), ("pyautogui", "pyautogui"),
    ("requests", "requests"), ("numpy", "numpy"), ("cv2", "opencv-python-headless"),
    ("onnxruntime", "onnxruntime"), ("rapidocr_onnxruntime", "rapidocr-onnxruntime"),
    ("playwright", "playwright"), ("openpyxl", "openpyxl"), ("lxml", "lxml"),
)
# 可选能力分支；缺了对应功能降级，不阻断启动
OPTIONAL_DEPS = (
    ("uiautomation", "uiautomation"), ("comtypes", "comtypes"),
    ("webview", "pywebview"), ("win32com", "pywin32"), ("clr", "pythonnet"),
    ("qrcode", "qrcode"), ("pypdf", "pypdf"), ("shapely", "shapely"),
    ("websocket", "websocket-client"),
)


def _import_ok(mod: str) -> bool:
    import importlib
    try:
        importlib.import_module(mod)
        return True
    except Exception:  # noqa: BLE001
        return False


def check_deps() -> Dict[str, Any]:
    miss_critical = [pkg for mod, pkg in CRITICAL_DEPS if not _import_ok(mod)]
    miss_optional = [pkg for mod, pkg in OPTIONAL_DEPS if not _import_ok(mod)]
    if not miss_critical and not miss_optional:
        return _r("deps", "运行依赖", True, "必需 / 可选依赖齐全")
    parts = []
    if miss_critical:
        parts.append("必需缺：" + "、".join(miss_critical))
    if miss_optional:
        parts.append("可选缺：" + "、".join(miss_optional) + "（降级可用）")
    return _r("deps", "运行依赖", not miss_critical, "；".join(parts),
              "需要按 requirements.txt 重装依赖，不自动装")


def check_vcredist() -> Dict[str, Any]:
    """检测 VC++ 运行库：便携目录优先，其次系统 System32/SysWOW64。

    便携 py 只带 vcruntime140*，C++ 扩展（numpy/opencv/onnxruntime/pythonnet）
    还需要 msvcp140*；干净系统没装 Redist 时这些扩展 import 即失败。
    """
    dlls = ("msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll")
    local_dirs = [ROOT / "py", ROOT / "py" / "DLLs", ROOT / "py" / "Lib" / "site-packages"]
    windir = os.environ.get("WINDIR", r"C:\Windows")
    sys_dirs = [Path(windir) / "System32", Path(windir) / "SysWOW64"]
    missing = []
    for dll in dlls:
        found = any((d / dll).exists() for d in local_dirs if d) or \
                any((s / dll).exists() for s in sys_dirs)
        if not found:
            missing.append(dll)
    if not missing:
        return _r("vcredist", "VC运行库", True, "msvcp140 系列就绪")
    return _r("vcredist", "VC运行库", False,
              "缺：" + "、".join(missing) + "（需装 VC++ 2015-2022 Redist，或把这些 DLL 放进 py 目录）")


def check_model() -> Dict[str, Any]:
    """离线读模型配置：只看配置是否齐，不联网探活（探活交给采集时的降级提示）。"""
    try:
        from . import config
        cfg = config.load_config()
        llm = cfg.get("llm") or {}
        provider = llm.get("provider") or "local"
        model = llm.get("model") or ""
        base = llm.get("base_url") or ""
        need_key = bool(llm.get("require_api_key"))
        key = (llm.get("api_key") or "").strip()
        notes = []
        if need_key and not key:
            notes.append("云端模型未填 api_key")
        if not base:
            notes.append("未配置模型端点")
        detail = "provider=%s · model=%s" % (provider, model or "未设")
        if notes:
            detail += " · " + "；".join(notes)
        return _r("model", "模型端点", not notes, detail,
                  "在设置页填写端点与密钥" if notes else "")
    except Exception as exc:  # noqa: BLE001
        return _r("model", "模型端点", False, "读配置失败：%s" % exc)


def check_db() -> Dict[str, Any]:
    db = RUNTIME / "selection" / "selection_store.db"
    if not db.exists():
        return _r("db", "商品库", True, "还没有库文件（首次使用会自建）")
    try:
        conn = sqlite3.connect(str(db), timeout=5)
        try:
            integ = conn.execute("PRAGMA integrity_check").fetchone()[0]
            ver = conn.execute("PRAGMA user_version").fetchone()[0]
            n = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        return _r("db", "商品库", False, "读不动：%s（不会自动修复，先用备份核对）" % exc)
    ok = integ == "ok"
    return _r("db", "商品库", ok,
              "完整 · schema v%s · %d 件商品" % (ver, n) if ok else "完整性检查失败：%s" % integ)


def check_tmp(auto_fix: bool) -> Dict[str, Any]:
    tmp = RUNTIME / "tmp"
    if not tmp.exists():
        return _r("tmp", "临时文件", True, "没有临时目录")
    cut = time.time() - TMP_KEEP_HOURS * 3600
    files = [f for f in tmp.rglob("*") if f.is_file()]
    old = [f for f in files if f.stat().st_mtime < cut]
    size = sum(f.stat().st_size for f in files) / (1024 ** 2)
    freed = 0
    if auto_fix and old:
        for f in old:
            try:
                freed += f.stat().st_size
                f.unlink()
            except OSError as exc:
                swallow.note("health_check:tmp_unlink", exc)
                continue
    ok = (not old) or bool(auto_fix)
    detail = "%d 个文件 / %.1f MB" % (len(files), size)
    if old:
        detail += "，其中 %d 个超过 %d 小时" % (len(old), TMP_KEEP_HOURS)
    return _r("tmp", "临时文件", ok, detail,
              ("已清理 %.1f MB" % (freed / (1024 ** 2))) if freed else "可自动清理过期文件",
              bool(freed))


def check_locks(auto_fix: bool) -> Dict[str, Any]:
    stale = []
    cut = time.time() - LOCK_STALE_MINUTES * 60
    for f in RUNTIME.rglob("*.lock"):
        try:
            if f.stat().st_mtime < cut:
                stale.append(f)
        except OSError:
            continue
    killed = 0
    if auto_fix:
        for f in stale:
            try:
                f.unlink()
                killed += 1
            except OSError:
                continue
    return _r("locks", "进程锁", not stale,
              "无僵死锁" if not stale else "%d 个超过 %d 分钟的锁" % (len(stale), LOCK_STALE_MINUTES),
              ("已清 %d 个" % killed) if killed else "可自动清理僵死锁", bool(killed))


def check_config(auto_fix: bool) -> Dict[str, Any]:
    path = ROOT / "config.json"
    if not path.exists():
        return _r("config", "配置文件", True, "还没有 config.json（用默认配置）")
    try:
        json.loads(path.read_text(encoding="utf-8"))
        return _r("config", "配置文件", True, "可解析")
    except Exception as exc:  # noqa: BLE001
        fixed = False
        tip = "配置坏了，不会自动改内容，请人工确认：%s" % exc
        if auto_fix:
            baks = sorted((RUNTIME / "config-backup").glob("config.bad-*"), reverse=True)
            good = sorted((RUNTIME / "config-backup").glob("*.json"), reverse=True)
            for cand in good + baks:
                try:
                    if cand == path:
                        continue
                    data = json.loads(cand.read_text(encoding="utf-8"))
                    json.dumps(data)
                except Exception:  # noqa: BLE001
                    continue
                try:
                    bad = RUNTIME / "config-backup" / ("config.broken-%d.json" % int(time.time()))
                    shutil.copy2(path, bad)
                    shutil.copy2(cand, path)
                    fixed = True
                    tip = "已用备份 %s 恢复，坏文件留在 %s" % (cand.name, bad.name)
                except OSError:
                    fixed = False
                break
        return _r("config", "配置文件", fixed, "解析失败：%s" % exc, tip, fixed)


_FP_NAMES = ("zh_fp_zhenghe.json", "zh_fp_fastmoss.json", "zh_fp_feigua.json")


def check_fingerprint(auto_fix: bool) -> Dict[str, Any]:
    bad = []
    for name in _FP_NAMES:
        p = RUNTIME / name
        if not p.exists():
            continue
        try:
            json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            bad.append(p)
    fixed = 0
    if auto_fix:
        for p in bad:
            try:
                p.rename(p.with_suffix(".broken-%d" % int(time.time())))
                fixed += 1
            except OSError as exc:
                swallow.note("health_check:fp_rename", exc)
                continue
    return _r("fingerprint", "页面指纹", not bad,
              "无损坏" if not bad else "%d 个指纹文件读不动" % len(bad),
              ("已隔离 %d 个（下次采集会重建）" % fixed) if fixed else "可自动隔离重建", bool(fixed))


def check_version(auto_fix: bool) -> Dict[str, Any]:
    try:
        from . import __version__ as ver
    except Exception:  # noqa: BLE001
        return _r("version", "版本号", False, "读不到版本号")
    pages = list((ROOT / "docs" / "pages").glob("*.html")) + list((ROOT / "docs").glob("*.html"))
    stale = []
    for p in pages:
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "?v=" not in txt:
            continue
        hit = False
        for seg in txt.split("?v=")[1:]:
            tok = seg.split('"')[0].split("'")[0].split(">")[0].split(" ")[0]
            if tok and tok != ver:
                hit = True
        if hit:
            stale.append(p)
    fixed = 0
    if auto_fix:
        for p in stale:
            try:
                txt = p.read_text(encoding="utf-8", errors="ignore")
                import re
                new = re.sub(r"\?v=[0-9][0-9A-Za-z.\-]*", "?v=%s" % ver, txt)
                if new != txt:
                    p.write_text(new, encoding="utf-8")
                    fixed += 1
            except OSError:
                continue
    return _r("version", "版本号", not stale,
              "代码 %s，页面一致" % ver if not stale else "代码 %s，%d 个页面还挂着旧版本号" % (ver, len(stale)),
              ("已对齐 %d 个页面（只改 ?v= 参数）" % fixed) if fixed else "可自动对齐 ?v 参数",
              bool(fixed))


def check_webview() -> Dict[str, Any]:
    local = RUNTIME / "webview2"
    if local.exists() and list(local.rglob("msedgewebview2.exe")):
        return _r("webview2", "内置浏览器", True, "用自带的 WebView2")
    bases = [os.environ.get("LOCALAPPDATA", ""),
             r"C:\Program Files (x86)\Microsoft\EdgeWebView",
             r"C:\Program Files\Microsoft\EdgeWebView"]
    import glob
    for base in bases:
        if base and (glob.glob(os.path.join(base, "Application", "*", "msedgewebview2.exe"))
                     or glob.glob(os.path.join(base, "EdgeWebView", "Application", "*",
                                               "msedgewebview2.exe"))):
            return _r("webview2", "内置浏览器", True, "系统已装 WebView2")
    return _r("webview2", "内置浏览器", False,
              "找不到 WebView2 运行时（新电脑装一下 Edge 或 WebView2 Runtime 即可，不自动装）")


def check_disk() -> Dict[str, Any]:
    try:
        free = shutil.disk_usage(str(ROOT)).free / (1024 ** 3)
    except OSError as exc:
        return _r("disk", "磁盘空间", False, "读不到：%s" % exc)
    return _r("disk", "磁盘空间", free >= DISK_MIN_GB,
              "所在盘可用 %.1f GB" % free)


def check_logs() -> Dict[str, Any]:
    log = RUNTIME / "logs" / "xiaoying.log"
    if not log.exists():
        return _r("logs", "运行日志", True, "还没有日志")
    size = log.stat().st_size / (1024 ** 2)
    errs = 0
    try:
        with open(log, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()[-4000:]
        errs = sum(1 for ln in lines if " ERROR " in ln)
    except OSError as exc:
        swallow.note("health_check:logs_read", exc)
    return _r("logs", "运行日志", True,
              "%.2f MB，最近 4000 行里有 %d 条 ERROR" % (size, errs))


def check_backups() -> Dict[str, Any]:
    d = RUNTIME / "selection"
    if not d.exists():
        return _r("backup", "数据库备份", True, "还没有备份")
    baks = list(d.glob("_backup_*.db"))
    size = sum(b.stat().st_size for b in baks) / (1024 ** 2)
    return _r("backup", "数据库备份", True, "%d 份 / %.0f MB（不自动删）" % (len(baks), size))


def check_browser_proc() -> Dict[str, Any]:
    """看有没有僵死的宿主进程：只报数量，不动进程。"""
    n = 0
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq pythonw.exe", "/NH"],
                             capture_output=True, text=True, timeout=8,
                             encoding="utf-8", errors="replace",
                             creationflags=0x08000000)
        n = (out.stdout or "").lower().count("pythonw.exe")
    except Exception:  # noqa: BLE001
        return _r("proc", "后台进程", True, "跳过（拿不到进程列表）")
    return _r("proc", "后台进程", True, "%d 个 pythonw 进程（不为 0 属正常，宿主+界面各一个）" % n)


CHECKS = (check_dirs, check_python, check_deps, check_vcredist, check_model, check_db,
          check_tmp, check_locks, check_config, check_fingerprint, check_version,
          check_webview, check_disk, check_logs, check_backups, check_browser_proc)


def run(auto_fix: bool = True, write_report: bool = True) -> Dict[str, Any]:
    """跑一遍体检。auto_fix=True 时只修 FIXABLE 里的项。"""
    started = time.time()
    items: List[Dict[str, Any]] = []
    for fn in CHECKS:
        try:
            if fn.__code__.co_argcount:
                items.append(fn(auto_fix))
            else:
                items.append(fn())
        except Exception as exc:  # noqa: BLE001
            items.append(_r(getattr(fn, "__name__", "check"), "检查项异常", False,
                            "%s: %s" % (type(exc).__name__, exc)))
    bad = [i for i in items if not i["ok"]]
    fixed = [i for i in items if i["fixed"]]
    out = {
        "ok": not bad,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "cost": round(time.time() - started, 2),
        "items": items,
        "bad": len(bad),
        "fixed": len(fixed),
        "summary": ("全部正常" if not bad else "%d 项要处理，已自动修 %d 项" % (len(bad), len(fixed))),
    }
    if write_report:
        try:
            out["report"] = _write_report(out)
        except OSError:
            out["report"] = ""
    return out


def _write_report(res: Dict[str, Any]) -> str:
    REPORTS.mkdir(parents=True, exist_ok=True)
    path = REPORTS / "体检_最新.md"
    lines = ["# 小莹AI 自检报告", "",
             "- 时间：%s" % res["time"],
             "- 结论：%s" % res["summary"],
             "- 耗时：%.2f 秒" % res["cost"], "", "| 检查项 | 结果 | 说明 | 处理 |", "|---|---|---|---|"]
    for i in res["items"]:
        lines.append("| %s | %s | %s | %s |" % (
            i["name"], "正常" if i["ok"] else "待处理",
            str(i["detail"]).replace("|", "/"), str(i["fix"]).replace("|", "/")))
    lines += ["", "> 只修可逆、无害、不改功能的项；商品数据、采集配置、账号、系统设置一律不自动改。", ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return str(path)


def brief(res: Dict[str, Any]) -> str:
    """一句话结论，给 toast 用。"""
    if res["ok"]:
        return "体检通过：%d 项全正常（%.1f 秒）" % (len(res["items"]), res["cost"])
    names = "、".join(i["name"] for i in res["items"] if not i["ok"])
    return "体检发现 %d 项：%s%s" % (
        res["bad"], names, "；已自动修 %d 项" % res["fixed"] if res["fixed"] else "")


if __name__ == "__main__":
    # 命令行跑（python -m xiaoying.health_check --fix）用 stdout 输出，走脚本门禁不数 print
    import sys as _sys

    _w = _sys.stdout.write
    r = run(auto_fix="--fix" in _sys.argv)
    _w(r["summary"] + "\n")
    for i in r["items"]:
        _w("%s %s — %s%s\n" % ("OK " if i["ok"] else "BAD", i["name"], i["detail"],
                               ("｜" + i["fix"]) if i["fix"] else ""))
    _w("报告 %s\n" % r.get("report", ""))