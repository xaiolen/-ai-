# -*- coding: utf-8 -*-
"""配置加载：config.json（与程序同目录），缺失字段用默认值补齐。

v2.0 新增：
- active_profile + model_profiles：A/B/cloud 三套端点，运行时可切换；
- endpoints：ground / vision / chat 可以指向不同模型服务；
- gateway：本地 JSON 网关，给 SDK / 外部 RPA 调用。
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Dict, List

from . import endpoints

ROOT = Path(__file__).resolve().parent.parent


RUNTIME_DIR = ROOT / "runtime"
TMP_DIR = RUNTIME_DIR / "tmp"


def pin_temp_dir(target: Any = None) -> Path:
    """把临时目录钉在软件所在盘，避免运行垃圾写进系统盘（C:\\Users\\...\\Temp）。

    优先级：显式入参 > 环境变量 XIAOYING_TMP > <安装目录>\\runtime\\tmp。
    建不出来或不可写就保持系统默认——绝不因为路径问题把启动拖崩。
    成功后同步 os.environ 的 TEMP/TMP/TMPDIR，内置浏览器 host、自检医生等
    子进程直接继承，不需要各自再设一遍。
    """
    base = Path(str(target or os.environ.get("XIAOYING_TMP") or "").strip() or TMP_DIR)
    try:
        base.mkdir(parents=True, exist_ok=True)
        probe = base / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except Exception:
        return base
    text = str(base)
    for key in ("TEMP", "TMP", "TMPDIR"):
        os.environ[key] = text
    try:
        import tempfile
        tempfile.tempdir = text
    except Exception:
        pass
    return base


try:  # 导入即生效：config 几乎被所有模块最先 import
    TMP_DIR = pin_temp_dir()
except Exception:
    pass


def _ep(base_url: str, model: str, api_key: str = "local", timeout: int = 180) -> Dict[str, Any]:
    return {
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "timeout": timeout,
    }


DEFAULT_PROFILES: Dict[str, Any] = {
    "A": {
        "label": "A · CPU 低配档",
        "description": "UI-TARS-2B GGUF 负责定位，Qwen2.5-VL-3B GGUF 负责读屏/判断，RapidOCR 兜底；不需要 NVIDIA。",
        "base_url": endpoints.a_model_v1(),
        "api_key": "local",
        "model": "qwen2.5-vl-3b",
        "timeout": 180,
        "require_api_key": False,
        "max_image_width": 1280,
        "models": {"ground": "ui-tars-2b", "vision": "qwen2.5-vl-3b", "chat": "qwen2.5-vl-3b"},
        "endpoints": {
            "ground": _ep("http://127.0.0.1:8080/v1", "ui-tars-2b"),
            "vision": _ep(endpoints.a_model_v1(), "qwen2.5-vl-3b"),
            "chat": _ep(endpoints.a_model_v1(), "qwen2.5-vl-3b"),
        },
        "note": "首次使用前把两个 GGUF 放到 models/，运行 scripts/start_model_a.ps1；没有模型时可用 mock 端点跑通链路。",
    },
    "B": {
        "label": "B · NVIDIA 12GB 单 7B",
        "description": "Ollama 单 7B 负责定位/读屏/判断；适合 3060 12G / 4070 / 5060 12G。",
        "base_url": endpoints.ollama_v1(),
        "api_key": "local",
        "model": "qwen2.5vl:7b",
        "timeout": 300,
        "require_api_key": False,
        "max_image_width": 1600,
        "models": {"ground": "qwen2.5vl:7b", "vision": "qwen2.5vl:7b", "chat": "qwen2.5vl:7b"},
        "endpoints": {
            "ground": _ep(endpoints.ollama_v1(), "qwen2.5vl:7b", timeout=300),
            "vision": _ep(endpoints.ollama_v1(), "qwen2.5vl:7b", timeout=300),
            "chat": _ep(endpoints.ollama_v1(), "qwen2.5vl:7b", timeout=300),
        },
        "note": "首次选这个档位会自动下载 qwen2.5vl:7b（约4.7GB）；N 卡走 CUDA。",
    },
    "B8": {
        "label": "B8 · 入门 8GB 单 3B",
        "description": "Qwen2.5-VL-3B（Ollama）单模型，同时负责定位/读屏/判断；8GB 显存够用。",
        "base_url": endpoints.ollama_v1(),
        "api_key": "local",
        "model": "qwen2.5vl:3b",
        "timeout": 300,
        "require_api_key": False,
        "max_image_width": 1280,
        "models": {"ground": "qwen2.5vl:3b", "vision": "qwen2.5vl:3b", "chat": "qwen2.5vl:3b"},
        "endpoints": {
            "ground": _ep(endpoints.ollama_v1(), "qwen2.5vl:3b", timeout=300),
            "vision": _ep(endpoints.ollama_v1(), "qwen2.5vl:3b", timeout=300),
            "chat": _ep(endpoints.ollama_v1(), "qwen2.5vl:3b", timeout=300),
        },
        "note": "包内已带 3B；N 卡 8GB 走 CUDA，无 N 卡走 CPU / Vulkan。",
    },
    "B16": {
        "label": "B16 · 16GB 双模型",
        "description": "Ollama 7B 读屏/判断 + 3B 定位；适合 5060 Ti 16GB / 4070 Ti Super。",
        "base_url": endpoints.ollama_v1(),
        "api_key": "local",
        "model": "qwen2.5vl:7b",
        "timeout": 300,
        "require_api_key": False,
        "max_image_width": 1600,
        "models": {"ground": "qwen2.5vl:3b", "vision": "qwen2.5vl:7b", "chat": "qwen2.5vl:7b"},
        "endpoints": {
            "ground": _ep(endpoints.ollama_v1(), "qwen2.5vl:3b", timeout=300),
            "vision": _ep(endpoints.ollama_v1(), "qwen2.5vl:7b", timeout=300),
            "chat": _ep(endpoints.ollama_v1(), "qwen2.5vl:7b", timeout=300),
        },
        "note": "3B 随包已带，首次选这个档位会补下 7B（约4.7GB）。",
    },
    "B24": {
        "label": "B24 · 24GB+ 单 7B 高分辨率",
        "description": "Ollama 7B 常驻，高分辨率读屏；适合 3090 / 4090 / 5090。",
        "base_url": endpoints.ollama_v1(),
        "api_key": "local",
        "model": "qwen2.5vl:7b",
        "timeout": 300,
        "require_api_key": False,
        "max_image_width": 1800,
        "models": {"ground": "qwen2.5vl:7b", "vision": "qwen2.5vl:7b", "chat": "qwen2.5vl:7b"},
        "endpoints": {
            "ground": _ep(endpoints.ollama_v1(), "qwen2.5vl:7b", timeout=300),
            "vision": _ep(endpoints.ollama_v1(), "qwen2.5vl:7b", timeout=300),
            "chat": _ep(endpoints.ollama_v1(), "qwen2.5vl:7b", timeout=300),
        },
        "note": "首次选这个档位会自动下载 qwen2.5vl:7b（约4.7GB）；24GB 显存更宽裕。",
    },
    "cloud": {
        "label": "cloud · 云端 OpenAI 兼容",
        "description": "火山方舟 / 豆包视觉或任意 OpenAI 兼容多模态接口。",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "api_key": "",
        "model": "doubao-seed-1-6-vision-250815",
        "timeout": 90,
        "require_api_key": True,
        "max_image_width": 1280,
        "models": {"ground": "doubao-seed-1-6-vision-250815", "vision": "doubao-seed-1-6-vision-250815", "chat": "doubao-seed-1-6-vision-250815"},
        "endpoints": {
            "ground": _ep("https://ark.cn-beijing.volces.com/api/v3", "doubao-seed-1-6-vision-250815", "", 90),
            "vision": _ep("https://ark.cn-beijing.volces.com/api/v3", "doubao-seed-1-6-vision-250815", "", 90),
            "chat": _ep("https://ark.cn-beijing.volces.com/api/v3", "doubao-seed-1-6-vision-250815", "", 90),
            "complex": _ep("https://ark.cn-beijing.volces.com/api/v3", "doubao-seed-1-6-vision-250815", "", 90),
        },
        "note": "需要 API Key；复杂任务（提取/汇总/重规划兜底）走 complex 云端端点，未填 Key 时自动回落本地。",
    },
}

DEFAULTS: Dict[str, Any] = {
    "active_profile": "A",
    "model_profiles": DEFAULT_PROFILES,
    "llm": {
        "provider": "local",
        "base_url": endpoints.a_model_v1(),
        "api_key": "local",
        "model": "qwen2.5-vl-3b",
        "temperature": 0.2,
        "max_tokens": 1200,
        "confidence_threshold": 0.55,
        "timeout": 180,
        "require_api_key": False,
        # 复杂/云端兜底端点：提取、汇总、长文本、重规划兜底走这里；留空则回落默认端点。
        "complex": {"base_url": "", "api_key": "", "model": "", "timeout": 90},
        # 便携密钥模式：True 时敏感 Key 明文落盘，config.json 拷到其它电脑可直接连接；
        # False（默认）用 Windows DPAPI 加密，绑定本机当前用户。
        "secret_portable": False,
    },
    # 选品大脑：规则快路径之后，本地模型按语义补缺字段 / 诊断改版页面。
    # enabled=False 关闭大脑，纯规则解析；max_rows 限制单轮送大脑的条数，避免大批量烧模型。
    "selection_brain": {
        "enabled": True,
        "missing_only": True,
        "max_rows": 20,
        "min_missing": 2,
    },
    "ocr": {
        "enabled": True,
        "engine": "auto",
        "lang": "chi_sim+eng",
        "psm": 11,
        "tesseract_cmd": "",
        "rapidocr": {"enabled": True, "max_side": 1600},
    },
    "runtime": {
        "action_delay": 0.35,
        "max_agent_steps": 12,
        "dry_run": False,
        "screenshot_max_width": 1280,
        "verify_after_action": True,
        "preflight_health": True,
        "low_spec": "auto",
        "ui_poll_ms": 120,
        "ocr_max_side": 1280,
        "type_interval": 0.02,
        "step_retries": 1,
        "retry_delay": 1.0,
        "retry_backoff": 2.0,
        "retry_max_delay": 30.0,
        "retry_jitter": 0.25,
        "cooldown_enabled": True,
        "cooldown_strikes": 3,
        "cooldown_base": 10.0,
        "cooldown_factor": 2.0,
        "cooldown_max": 120.0,
    },
    "autopilot": {
        "enabled": False,
        "target": "host",
        "window_title": "",
        "max_steps": 20,
        "max_seconds": 600,
        "allow_sensitive": False,
        "stop_hotkey": "esc_or_ctrl_alt_q",
        "confirm_each_task": True,
        "sandbox": {
            "enabled": False,
            "shared_folder": "runtime/shared",
            "memory_mb": 4096,
            "networking": False,
            "wait_title": "Windows Sandbox",
        },
        "hyperv": {"vm_name": "", "wait_title": ""},
    },
    "minimind": {
        "enabled": False,
        "prefer": False,
        "endpoint": endpoints.ollama_v1(),
        "model": "minimind-cua",
        "timeout": 30,
        "note": "64M MiniMind 动作小脑；明确意图由确定性规则先判定，模糊动作才交给小脑；enabled=true 时作为视觉模型失败后的兜底。",
    },
    "gateway": {
        "_note": "allow_desktop_actions 打开后，任何持有 token 的本机程序都能让电脑点鼠标；allow_browser_eval 打开后可在本机浏览器执行任意脚本。两个默认都关，用完记得改回。",
        "enabled": True,
        "host": "127.0.0.1",
        "port": 8766,
        "auto_start": True,
        "allow_desktop_actions": False,
        "allow_browser_eval": False,
        "token_file": "runtime/gateway_token.txt",
        "max_body_mb": 12,
    },
    "opencore": {"host": "127.0.0.1", "port": 8765, "auto_worker": False},
    # 本机端点集中配置：换端口只改这里，其余模块一律问 xiaoying.endpoints 要。
    # 老配置里指向 11434/8081 的地址会自动跟着改写到这里的端口。
    "endpoints": {
        "ollama_host": "127.0.0.1",
        "ollama_port": 11434,
        "a_model_port": 8081,
    },
    # 内置浏览器（WebView2）：代理 / 账号隔离 / 自定义 UA。
    # 本批先落配置位与参数派生；宿主命令行接通、上传/下载事件挂接在下一批实机验证。
    "browser": {
        "proxy": "",        # 代理服务器 host:port，空=直连；例 127.0.0.1:7890
        "profile": "",      # 账号/profile 名，映射独立 storage 子目录；空=默认 browser_data
        "user_agent": "",   # 自定义 UA，空=WebView2 默认
        "call_timeout": 20, # IPC 指令默认超时(秒)，区间 5..120；各操作显式超时不受此限
    },
    "ui": {
        # 隐藏系统真实指针（只在小莹窗口内生效）；False=保留真鼠标，叠加箭头照常显示
        "hide_system_cursor": False,
        # 叠加多光标数量（4..12）
        "cursor_agents": 8,
    },
    # 批量选品利润口径：榜单拿不到 1688 真实采购价，这里是“成本率假设”估算口径，
    # 不是真实净利率；缺售价/成本参数时回落佣金代理口径，不冒充真实利润。
    # enabled=false（默认）时不按估算净利率过滤，行为与旧版一致。
    "profit": {
        "enabled": False,          # 是否在批量选品启用估算净利率过滤
        "min_margin": 0.18,        # 估算净利率下限（小数，0.18=18%）；低于则跳过
        # —— 成本假设（占售价比例或固定 MYR/单，均可按实际品类改）——
        "goods_cost_ratio": 0.30,  # 采购+包装+头程+认证 折 MYR 后占售价比
        "duty_rate": 0.0,          # 关税/进口税率（按商品+头程）
        "platform_rate": 0.06,     # 平台佣金率（商品未返回佣金时的兜底）
        "payment_rate": 0.02,      # 支付手续费率
        "withdraw_rate": 0.01,     # 提现/结算费率
        "creator_rate": 0.10,      # 达人佣金率（商品自带佣金优先，缺省用此值）
        "tax_rate": 0.0,           # 销售税率
        "last_cost_myr": 6.5,      # 正向尾程配送 MYR/单
        "wh_cost_myr": 1.5,        # 仓储/操作 MYR/单
        "other_cost_myr": 0.5,     # 其他变动成本 MYR/单
        "ad_cost_myr": 8.0,        # 广告费/单 MYR
        "return_rate": 0.08,       # 退货率
        "cod_rate": 0.05,          # COD 拒收率
        "resale_ratio": 0.50,      # 退货可二次销售比例
        "cod_resale_ratio": 0.80,  # 拒收退回可二次销售比例
        "retfee_myr": 3.0,         # 退货处理费 MYR/次
        "codfee_myr": 6.5,         # COD 拒收处理费 MYR/次
        "fx_cny_per_local": 0.0,   # 汇率覆盖（1 本币 = ? CNY）；0 回落按国家名匹配离线表
    },
    # 选品采集口径：默认「全部保留」——采到的每一条都入库，佣金/净利率/店铺价格带
    # 只写标注（行内「人工复核」+ 决策留痕），不再整条丢弃，留给人去审。
    "selection": {
        "collect_all": True,
        "shop_strict": False,
    },
    # 在线仓库知识库：知识文档放 GitHub/Gitee 静态仓库，运行时抓 raw 文本按关键词召回。
    # enabled=false 或 owner/repo/files 为空时不联网，静默回落本地记忆。
    "knowledge": {
        "enabled": False,
        "platform": "gitee",  # gitee | github
        "owner": "",
        "repo": "",
        "branch": "main",
        "files": [],
        "token": "",
        "top_k": 3,
        "timeout": 12,
        "max_chars": 4000,
    },
    "execution": {
        "mode": "local",
        "fallback_local": True,
        "confirm_high_risk": True,
        "idempotency": True,
        "windows": {"enabled": False, "url": "", "token": "", "timeout": 1800,
                    "poll_interval": 1.0, "require_signature": True,
                    "tls_verify": True, "tls_ca": ""},
        "github": {"enabled": False, "repo": "", "workflow": "xiaoying-task.yml",
                   "ref": "main", "token": "", "timeout": 1800, "artifact": "xiaoying-result"},
        "concurrency": {"single_windows_task": True,
                        "lock_dir": "runtime/execution_locks", "stale_seconds": 7200},
    },
    "model_selection": {
        "auto": True,
        "locked": False,
        "last_profile": "",
        "last_reason": "",
        "hardware": {},
    },
    # 爬虫产物（截图/商品图、文字日志、采集快照与历史记录）按保留天数自动清理；
    # 商品库、跟品清单、回填结果、模型、配置一律不碰。keep_days 取值 7 / 15 / 30。
    "cache": {
        "keep_days": 15,
    },
    # 全局快捷键：动作 id → 键位字符串（"Ctrl+Alt+D"）；写成 "" = 不绑这个动作。
    # 留空 {} 就全用 xiaoying.hotkeys 里的默认键；用户在设置里改完写这里。
    "hotkeys": {},
    # 报告口径：体检看近几天日志、周报统计近几天。
    "reports": {
        "days": 7,
    },
    # 数据出处闸门：strict_gate=true 时，既没商品ID又没标题的行直接不写入；
    # 默认只标注不拦（缺出处的行仍保留，只记一句「数据校验=出处缺:…」）。
    "data_source": {
        "strict_gate": False,
    },
    # 安装包瘦身后的大件运行资源（Ollama 本体与模型、WebView2、Playwright、便携 Python、
    # MiniMind 权重）不再随包，由客户端按清单从公开仓库按需下载；仓库地址可替换，
    # token 留空即以公开方式访问，换电脑无需再配置。
    "remote_assets": {
        "enabled": True,
        "repo": "xaiolen/xiaoying-assets",
        "branch": "main",
        "token": "",
        "timeout": 20,
        "manifest_ttl_hours": 12,
        "auto_fetch": True,
        "proxy": "",
    },
}


def _merge(base: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _coerce_against_defaults(default: Any, raw: Any, path: str,
                             notes: List[str]) -> Any:
    """按默认值类型守卫用户配置：类型不符就回落默认，并记一条人话说明。

    - dict 递归合并；list 原样保留（列表元素不在此强校）；
    - bool 先于 int 判断（bool 是 int 子类）；
    - 数值段允许 int/float；字符串段允许 str；类型错不沿用脏值。
    """
    if isinstance(default, dict):
        if raw is None:
            return copy.deepcopy(default)
        if not isinstance(raw, dict):
            notes.append(f"{path or '配置'} 应为分组对象，已回落默认")
            return copy.deepcopy(default)
        out: Dict[str, Any] = {}
        for k, dv in default.items():
            child = raw.get(k)
            if child is None and k not in raw:
                out[k] = copy.deepcopy(dv)  # 键缺失：补默认，不算类型错误
            else:
                out[k] = _coerce_against_defaults(dv, child, f"{path}.{k}" if path else k, notes)
        # 用户配置里多出的、默认表没有的键原样保留（向前兼容新增项）
        for k, v in raw.items():
            if k not in out:
                out[k] = v
        return out
    if raw is None:
        return default
    if isinstance(default, bool):
        if not isinstance(raw, bool):
            notes.append(f"{path} 应为开关(是/否)，已回落默认")
            return default
        return raw
    if isinstance(default, (int, float)):
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            notes.append(f"{path} 应为数字，已回落默认")
            return default
        return raw
    if isinstance(default, str):
        if not isinstance(raw, str):
            notes.append(f"{path} 应为文本，已回落默认")
            return default
    return raw


def _rewrite_endpoints(node: Any) -> Any:
    """把配置里指向本机默认端口的地址改写到 endpoints 段当前配的端口。

    只改 127.0.0.1/localhost 且端口是出厂默认（11434/8081）的 URL，
    用户手填的 8000、7860 之类原样保留。这样换端口只改一处，旧配置自动跟着走。
    """
    from . import endpoints
    if isinstance(node, str):
        return endpoints.rewrite_local_url(node)
    if isinstance(node, dict):
        return {k: _rewrite_endpoints(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_rewrite_endpoints(v) for v in node]
    return node


def _pick_profile(cfg: Dict[str, Any], name: str | None = None) -> tuple[str, Dict[str, Any]]:
    profiles = cfg.get("model_profiles") or {}
    name = str(name or cfg.get("active_profile") or "A")
    if name not in profiles:
        name = "A" if "A" in profiles else next(iter(profiles))
    return name, copy.deepcopy(profiles[name])


def apply_active_profile(cfg: Dict[str, Any], name: str | None = None) -> Dict[str, Any]:
    """把选中档位 materialize 到 cfg['llm']，并保留温度/重试等运行参数。"""
    name, prof = _pick_profile(cfg, name)
    old = copy.deepcopy(cfg.get("llm") or {})
    keep = {k: old[k] for k in ("temperature", "max_tokens", "confidence_threshold",
                                "secret_portable") if k in old}
    cx_prof = prof.get("complex") or {}
    endpoint_defaults = {
        "ground": _ep(prof.get("base_url", ""), prof.get("models", {}).get("ground", prof.get("model", "")),
                      prof.get("api_key", ""), int(prof.get("timeout", 180))),
        "vision": _ep(prof.get("base_url", ""), prof.get("models", {}).get("vision", prof.get("model", "")),
                      prof.get("api_key", ""), int(prof.get("timeout", 180))),
        "chat": _ep(prof.get("base_url", ""), prof.get("models", {}).get("chat", prof.get("model", "")),
                    prof.get("api_key", ""), int(prof.get("timeout", 180))),
        "complex": _ep(cx_prof.get("base_url", ""), cx_prof.get("model", ""),
                       cx_prof.get("api_key", prof.get("api_key", "")),
                       int(cx_prof.get("timeout", prof.get("timeout", 180)))),
    }
    endpoints = _merge(endpoint_defaults, prof.get("endpoints") or {})
    llm = {
        "provider": "local" if name in ("A", "B", "B8", "B16", "B24") else "cloud",
        "base_url": prof.get("base_url", ""),
        "api_key": prof.get("api_key", ""),
        "model": prof.get("model", ""),
        "timeout": int(prof.get("timeout", 180)),
        "require_api_key": bool(prof.get("require_api_key", False)),
        "max_image_width": int(prof.get("max_image_width", 1280)),
        "models": copy.deepcopy(prof.get("models") or {}),
        "endpoints": endpoints,
        "complex": endpoints.get("complex", {}),
        "_profile": name,
        "_profile_label": prof.get("label", name),
    }
    llm.update(keep)
    cfg["llm"] = llm
    cfg["active_profile"] = name
    return cfg


# 读取缓存：(路径, mtime_ns, size) -> 已经解封完的配置字典。
# 以前每次 load_config 都要读盘 + 逐项 DPAPI 解密，界面里几处热路径反复调用会掉帧。
_CFG_CACHE: Dict[str, Any] = {"key": None, "data": None}


def _cfg_cache_key(p: Path) -> tuple:
    try:
        st = p.stat()
        return (str(p), st.st_mtime_ns, st.st_size)
    except Exception:
        return (str(p), 0, 0)


def load_config(path: str | os.PathLike | None = None) -> Dict[str, Any]:
    p = Path(path) if path else ROOT / "config.json"
    key = _cfg_cache_key(p)
    if _CFG_CACHE["key"] == key and _CFG_CACHE["data"] is not None:
        return copy.deepcopy(_CFG_CACHE["data"])
    cfg = copy.deepcopy(DEFAULTS)
    if p.exists():
        try:
            from . import secret_vault
            n, state = secret_vault.migrate_file(p)
            if n:
                try:
                    from . import app_log
                    app_log.record("info", "config", None,
                                   f"已将 {n} 个明文密钥加密写入 {p.name}（DPAPI）")
                except Exception:
                    pass
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
            cfg = _merge(cfg, raw)
            # 类型守卫：model_profiles 是用户可自定义结构的档位表，跳过强校；
            # 其余段按默认值类型收敛，类型不符回落默认并记说明。
            saved_profiles = cfg.get("model_profiles")
            coerce_notes: List[str] = []
            cfg = _coerce_against_defaults(DEFAULTS, cfg, "", coerce_notes)
            if saved_profiles is not None:
                cfg["model_profiles"] = saved_profiles
            cfg = secret_vault.unseal_config(cfg)
            cfg["_secrets"] = {"migrated": n, "state": state}
            if coerce_notes:
                cfg["_config_notes"] = coerce_notes
        except Exception as e:  # 配置损坏时不影响启动
            try:
                from . import app_log
                app_log.record("error", "config.load", e, f"配置读取失败 {p}")
            except Exception:
                pass
            # 坏配置先归档到 runtime，避免覆盖好配置；需要时可从备份回滚。
            try:
                bak_dir = RUNTIME_DIR / "config-backup"
                bak_dir.mkdir(parents=True, exist_ok=True)
                import shutil, time as _t
                shutil.copy2(p, bak_dir / f"config.bad-{int(_t.time())}.json")
            except Exception:
                pass
            cfg["_secrets"] = {"migrated": 0, "state": "error", "error": str(e)}
    cfg["_path"] = str(p)
    # v3.10.3：旧配置里的 D 盘共享目录迁移到安装目录，换电脑不再依赖 D 盘。
    try:
        sand = (cfg.get("autopilot") or {}).get("sandbox") or {}
        shared = str(sand.get("shared_folder") or "").lower()
        # 老版本可能写成 D:\XiaoyingAI，也可能写成中文目录名，两种都迁到安装目录
        if shared.startswith("d:\\xiaoyingai") or shared.startswith("d:\\小莹ai"):
            sand["shared_folder"] = "runtime/shared"
    except Exception:
        pass
    try:
        from . import endpoints
        endpoints.apply(cfg)
        if endpoints.ollama_port() != endpoints.DEFAULT_OLLAMA_PORT or \
                endpoints.a_model_port() != endpoints.DEFAULT_A_MODEL_PORT:
            cfg = _rewrite_endpoints(cfg)
    except Exception:  # 端点迁移失败不能拦启动，回落字面量
        pass
    apply_active_profile(cfg)
    try:
        from . import perf
        cfg["_perf"] = perf.apply(cfg)
    except Exception as e:
        cfg["_perf"] = {"error": str(e)}
    # 存一份解封后的结果，下次同文件同 mtime 直接深拷贝返回（省掉逐项 DPAPI 解密）
    try:
        _CFG_CACHE["key"] = _cfg_cache_key(p)
        _CFG_CACHE["data"] = copy.deepcopy(cfg)
    except Exception:
        pass
    return cfg


def save_config(cfg: Dict[str, Any]) -> None:
    p = Path(cfg.get("_path") or ROOT / "config.json")
    clean = {k: v for k, v in cfg.items() if not k.startswith("_")}
    from . import secret_vault
    portable = bool(((clean.get("llm") or {}).get("secret_portable")))
    sealed = secret_vault.seal_config(clean, portable=portable)
    tmp = p.with_suffix(p.suffix + ".tmp")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(sealed, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
    except Exception as e:
        # 写盘失败（磁盘满/目录不可写/编码）不向上抛：清掉残留 tmp 并记日志，
        # 避免配置保存回调整条崩掉；内存中的 cfg 仍保留，下次可再存。
        try:
            tmp.unlink()
        except Exception:
            pass
        try:
            from . import app_log
            app_log.record("error", "config.save", e, f"配置保存失败 {p.name}")
        except Exception:
            pass
    try:
        _CFG_CACHE["key"] = None
        _CFG_CACHE["data"] = None
    except Exception:
        pass
