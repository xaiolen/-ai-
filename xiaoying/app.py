# -*- coding: utf-8 -*-
"""小莹 CUA 工作室 · 桌面主界面（RPA Studio 形态）。

布局：
  左  指令库（搜索 + 分类折叠，34 条指令）
  中  流程画布（编号步骤卡 + 描述 + 添加指令）
  右  AI 流程助手（对话 / 一句话生成流程 / 操作屏幕）
  下  运行日志 · 数据表格 · 错误列表 · 流程参数 · 元素库 · OpenCore 调度
"""
from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import sys
import threading
import time
import traceback
from tkinter import filedialog, messagebox, ttk
import tkinter as tk
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import swallow

# 聊天意图判定高频正则预编译：每条用户消息都要走一遍，避免重复 re.compile。
_RE_GREETING = re.compile(r"(你好|您好|谢谢|谢谢你|你是谁|你叫什么|早上好|晚上好)")
_RE_DATE_Q = re.compile(
    r"(现在|今天|明天|昨天|后天)?(是)?(几月几号|几号|星期几|周几|礼拜几|"
    r"什么日期|日期|时间|几点|现在几点|多少号)")
_RE_QUESTION = re.compile(r"^(怎么|为什么|什么是|是什么|谁是|介绍|解释|说说)")
_RE_ACTION_HINT = re.compile(
    r"(打开|关闭|点击|双击|右键|输入|发送|发给|搜索|搜一下|帮我查|查一下|查查|查|"
    r"热榜|榜单|排行|热搜|抖音|下载|安装|卸载|截图|操作|运行程序|运行软件|运行脚本|运行命令|运行一下|抓取|导出|保存到|新建|删掉|删除|复制|粘贴|"
    r"滚动|登录|进入|去查|找一下|给我找|帮我下|帮我打开|帮我点|去打开|"
    r"帮我把|帮我在|替我|操控|操作我的电脑|操作电脑|桌面|鼠标|键盘|屏幕上|"
    r"整理|重命名|移动文件|打开文件|关闭窗口|切换窗口|网页|资料|最新|新闻|"
    r"搜一搜|搜搜|查询|查下|下载文件)")
_RE_QUESTION_ACTION = re.compile(
    r"(打开|关闭|点击|输入|发送|搜索|搜一下|查一下|查查|下载|安装|截图|操作|运行|抓取|导出)")
_RE_CORRECT = re.compile(r"^(?:纠正|模型纠正|答错了)\s*[：:]\s*(.+)$", re.S)
_RE_FORGET = re.compile(r"^(?:删除偏好|忘记偏好|忘掉偏好|忘记|删除记忆)\s*[：:]?\s*(.+)$", re.S)
_RE_REMEMBER = re.compile(r"^(?:记住|偏好|以后都|别忘了)\s*[：:]?\s*(.+)$", re.S)
_RE_KV = re.compile(r"^(.+?)\s*[：=]\s*(.+)$", re.S)
_RE_CANVAS = re.compile(r"^(把|将|在最后|在开头|删掉|删除|改成|换成|加一步|调整|改一下)")

from PIL import Image, ImageTk

from . import theme, glass, activity, __version__
from .cosmic_ui import AuroraStrip, CosmicFlow
from . import model_eval
from .agent import Xiaoying
from .ai_canvas import CanvasEditor
from .ai_planner import Planner
from .ai_sidebar import Sidebar, action_to_step, is_risky_action
from .assistant import get_assistant
from .config import ROOT, load_config
from . import execution_nodes as enodes
from . import element_picker as ep
from . import scheduler_ui
from . import debug_ui
from . import selector_ui
from .debugger import DebugController
from .instance_lock import InstanceLock
from .opencore import OpenCore
from .ops import CATEGORIES, OP_MAP, OPS, Aborted, Ctx
from .pet import PetCanvas
from .run_state import RunStore
from .smooth_scroll import SmoothScroller
from . import smooth_scroll

try:
    import doctor as _doctor  # 独立体检/崩溃兜底；只依赖标准库
except Exception:
    _doctor = None


def _write_crash(where: str, text: str) -> str:
    """未捕获异常落盘，用户不用看到一闪而过的控制台黑框。"""
    try:
        import datetime
        logdir = ROOT / "runtime" / "logs"
        logdir.mkdir(parents=True, exist_ok=True)
        path = logdir / "crash.log"
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"\n[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {where}\n{text}\n")
        try:
            if _doctor is not None:
                _doctor.report_crash(where, text)
        except Exception:
            pass
        return str(path)
    except Exception:
        return ""
from .screen import capture, downscale
from .selector_store import get_store as get_selector_store
from .vision import OCR, LLM
from .workflow import Runner, Step, Workflow

APP_TITLE = f"小莹 · 智能工作台 v{__version__}"
MODEL_FALLBACK = "未配置模型"

# 档位的“人话”名称与适用硬件：下拉框只显示这些，不再暴露 A/B/B8 代号
PROFILE_TITLES = {
    "A": "轻量模式 · 无独显也能跑",
    "B": "标准独显 · 12GB 显存",
    "B8": "入门独显 · 8GB 显存 · 无独显兜底",
    "B16": "中高端双模型 · 16GB 显存",
    "B24": "旗舰双模型 · 24GB 显存以上",
    "cloud": "云端 API · 不占本机显存",
}
PROFILE_HARDWARE = {
    "A": "适合没有 NVIDIA 独显的电脑；靠 CPU 跑两个 GGUF 小模型，速度较慢但稳定。",
    "B": "适合 11GB 以上显存的 NVIDIA 显卡（3060 12G / 4070 / 5060 12G）；单 7B 常驻。",
    "B8": "适合 8GB 显存的入门独显（RTX 5060 8G / 4060），也作为无独显电脑的 CPU 兜底档。",
    "B16": "适合 15GB 以上显存显卡（RTX 5060 Ti 16G / 4070 Ti Super）；3B 定位 + 7B 读屏。",
    "B24": "适合 22GB 及以上显存显卡（4090 / 3090 / 5090）；7B 单模型高分辨率读屏。",
    "cloud": "任何电脑都能用，但需要联网并填写云端 API Key；不消耗本机显存。",
}


# 图标兜底：部分 emoji 在 Tk 默认字体下会变成方块，换成通用符号
ICON_SAFE = {
    "📅": "▦",
    "⚿": "◫",
    "🪟": "▢",
    "🖱": "◉",
    "⌘": "⇧",
    "🗎": "▣",
    "ᴬ": "A",
    "🌐": "◍",
}


def icon_of(op) -> str:
    icon = op.get("icon", "✦")
    return ICON_SAFE.get(icon, icon)


class HoverTip:
    """轻量悬浮说明：鼠标停留 0.4 秒后出现，移开即消失。"""

    def __init__(self, widget, text, delay: int = 420):
        self.widget = widget
        self.text = text
        self.delay = delay
        self._after = None
        self._win = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _e=None):
        self._cancel()
        self._after = self.widget.after(self.delay, self._show)

    def _cancel(self):
        if self._after:
            try:
                self.widget.after_cancel(self._after)
            except Exception:
                pass
            self._after = None

    def _show(self):
        self._after = None
        if self._win or not self.widget.winfo_exists():
            return
        text = self.text() if callable(self.text) else self.text
        if not text:
            return
        win = tk.Toplevel(self.widget)
        win.overrideredirect(True)
        try:
            win.attributes("-topmost", True)
        except Exception:
            pass
        frame = tk.Frame(win, bg=theme.C["border"], padx=1, pady=1)
        frame.pack()
        tk.Label(frame, text=text, bg=theme.C["panel"], fg=theme.C["text"], justify="left",
                 anchor="w", wraplength=320, font=("Microsoft YaHei UI", 9),
                 padx=12, pady=9).pack()
        win.update_idletasks()
        x = self.widget.winfo_rootx() + 6
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        w = win.winfo_reqwidth()
        h = win.winfo_reqheight()
        if x + w > sw - 12:
            x = max(12, sw - w - 12)
        if y + h > sh - 12:
            y = max(12, self.widget.winfo_rooty() - h - 6)
        win.geometry(f"+{x}+{y}")
        self._win = win

    def _hide(self, _e=None):
        self._cancel()
        if self._win:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None


class App(tk.Tk):
    # ------------------------------------------------------------ 初始化
    def __init__(self):
        super().__init__()
        # 第一件事：把 Windows 定时器精度提到 1ms。默认定时器精度 15.6ms，
        # 会让所有 after(11) 的动画被量化到 64 帧（实测平均间隔 15.59ms），
        # 90 帧策略根本落不了地。必须在任何动画起跑之前调用。
        try:
            from . import pace
            pace.ensure_timer_resolution()
        except Exception:
            pass
        # 先隐藏主窗口，等 RPA 界面与工作台都准备好再显示，避免启动时白屏
        self.withdraw()
        self.update_idletasks()
        self._show_splash()
        # 启动前清理上一轮崩溃残留的小莹 python 进程，避免孤儿进程占锁、占库文件
        try:
            from .proc_util import cleanup_stale_self
            cleanup_stale_self(str(ROOT), self_pid=os.getpid())
        except Exception:
            pass
        self._instance_lock = InstanceLock()
        if not self._instance_lock.acquire() and os.environ.get("XIAOYING_ALLOW_MULTI") != "1":
            messagebox.showwarning("小莹已在运行", "检测到已经打开一个小莹实例。\n\n"
                                  "为避免两个窗口同时操作键鼠/重复执行流程，本窗口将退出。")
            self._hide_splash(force=True)
            self.destroy()
            raise SystemExit(0)
        self.cfg = load_config()
        # 硬件选档要跑 nvidia-smi + 读 CPU/内存（实测 ≈190ms），以前卡在建界面前面，
        # 现在先留空，等主窗首帧画完再在后台算（见 _defer_autoselect）。
        self._auto_sel = None
        self._pull_thread = None
        self._pull_model_name = ""
        self._pull_queue: List[str] = []
        self._pull_seen: set[str] = set()
        self._model_heal_lock = threading.Lock()
        self._last_model_heal = 0.0
        self._last_crash_notice = 0.0
        self.th = theme.apply(self)
        self.title(APP_TITLE)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(1460, max(1100, sw - 30)), min(920, max(660, sh - 80))
        self.geometry(f"{w}x{h}")
        self.minsize(min(1180, w), min(700, h))
        icon = ROOT / "assets" / "icon.png"
        if icon.exists():
            try:
                self._icon = ImageTk.PhotoImage(Image.open(icon).resize((64, 64)))
                self.iconphoto(True, self._icon)
            except Exception:
                pass
        self._style_ttk()
        self._install_pace()

        self.wf = Workflow("主流程.flow")
        self.sel_id = None
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.abort = threading.Event()
        self.running = False
        self.history = RunStore()
        self.selector_store = get_selector_store()
        self.debug = DebugController(on_state=lambda s: self.q.put(("debug_state", s)))
        self._debug_win = None
        self.collapsed = {c: True for c in CATEGORIES}
        self.pinned_cat: Optional[str] = None
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._schedule_render_cmds())
        self.data_rows = []
        self._cmd_hits: List[Dict[str, Any]] = []
        self._cmd_sel = -1

        self.llm = LLM(self.cfg)
        self.ocr = OCR(self.cfg)
        self._ocr_ready: Optional[bool] = None
        self._ocr_engine = ""
        self._ocr_probe_started = False
        self._startup_checks_started = False
        self._log_see_job = None
        self._log_buf: list = []
        self._log_flush_job = None
        self._cmd_search_job = None
        self.oc = OpenCore(self.cfg, self._make_ctx)
        self.oc.log = lambda m, l="info": self.log(m, l)
        self.oc.register_robot("小莹-01")
        # 平台新政策日报：每日 08:00 定时抓取（已存在则不重复建）
        try:
            self.oc.ensure_policy_schedule("08:00")
        except Exception as e:  # noqa: BLE001
            self.log(f"政策日报计划注册失败：{e}", "warn")
        self.gateway = None
        self.gateway_url = ""

        # ---- 六集成点：统一网关 + 各处服务 ----
        self.assistant = get_assistant(self.cfg)
        self.planner = Planner(self.assistant)
        self.canvas_ai = CanvasEditor(self.assistant)
        self.sidebar = Sidebar(self.assistant)
        self.draft_mode = False
        self.draft_steps: List[Step] = []
        self._pending_plan: Optional[dict] = None
        self._pending_patch: Optional[dict] = None
        self._chat_history: List[dict] = []
        self.recovery_step_id: Optional[str] = None
        self._chat_widgets: List[tk.Widget] = []

        self._build()

        # ---- 本地 JSON 网关（SDK / 外部 RPA / Robot Framework） ----
        # 起 HTTP 服务（bind + 线程启动）挪到首帧之后：外部 SDK 调用不受影响，
        # 但用户点开图标那一下能少等一截。
        self.gateway = None
        self.gateway_url = ""
        self.after(240, self._start_gateway)

        from .ollama_manager import OllamaManager
        self.ollama = OllamaManager(self.cfg, self.log)
        threading.Thread(target=self._ensure_ollama, name="ollama-ensure", daemon=True).start()
        # 后台偷偷干活开关：no_idle_work=True 时，启动不自动清缓存、不自动自检修复
        if not self._idle_work_off():
            threading.Thread(target=self._auto_clean_cache, name="cache-auto-clean", daemon=True).start()

        self._refresh_status()
        self._banner()
        self._start_startup_checks()
        # 体检是纯只读的（实测 0.4 秒），不该被「禁后台偷跑」连坐关掉——
        # 否则首次运行永远不知道自己缺什么。要禁的是自动修/自动下载，
        # 那部分由 _startup_selfcheck 里的 auto_fix 开关管。
        threading.Thread(target=self._startup_selfcheck,
                         name="selfcheck-boot", daemon=True).start()
        threading.Thread(target=self._refresh_model_catalog,
                         name="model-catalog", daemon=True).start()
        # 日志修剪：纯文件操作，放后台跑，不占启动时间
        threading.Thread(target=self._trim_logs_boot, name="log-trim",
                         daemon=True).start()
        # 选品库过期观测清理：观测/运行历史按保留期自动裁剪，商品库与跟品/回填不动
        threading.Thread(target=self._prune_store_boot, name="store-prune",
                         daemon=True).start()
        # 店铺数据桥：给浏览器扩展用的本机接收端（127.0.0.1:8787），只收真实回传
        threading.Thread(target=self._start_shop_ingest, name="shop-ingest",
                         daemon=True).start()

        # OCR 模型加载约 1.5 秒，等主窗口先显示并在后台加载，避免启动顿一下
        self.after(3500, self._start_ocr_probe)
        if self.cfg.get("opencore", {}).get("auto_worker", True):
            self.oc.start_worker()
        try:
            from . import hang_watchdog
            hang_watchdog.start()
        except Exception:
            pass
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        # 全场统一的"用户在场"时钟：有输入就打时间戳，动画按它决定快跑还是慢跑
        try:
            activity.watch(self)
        except Exception:
            pass
        self.after(120, self._poll)
        # 桌面常驻悬浮小球：首帧之后才挂，不抢启动那一帧
        self._float_ball = None
        self.after(800, self._ensure_float_ball)
        # 首帧之后再干这三件慢事：硬件选档、网页层模块预热、外部资源探测。
        # 以前都挤在 __init__ 里，点开图标到看见界面要多等 0.6 秒以上。
        self.after(900, self._defer_autoselect)
        # 3.2 秒而不是 1.6 秒：机器忙的时候首屏排版本身就要 1.5 秒以上，
        # 1.6 秒正好撞在排版中间抢 GIL，反而把首屏拖慢（实测差 0.5 秒）。
        self.after(3200, self._prewarm_heavy)

    def _defer_autoselect(self) -> None:
        """首帧之后再做硬件选档（nvidia-smi ≈190ms，不该挡在建界面之前）。"""
        def work():
            try:
                res = self._auto_select_profile()
                self._auto_sel = res
                if res and res.get("error"):
                    self.log("自动选档失败，沿用当前档位：" + str(res["error"]), "warn")
                elif res:
                    ass = res.get("assess") or {}
                    if res.get("changed"):
                        self.log(f"已按本机硬件自动切换到「{PROFILE_TITLES.get(res['profile'], res['profile'])}」"
                                 f"（{ass.get('mode', '')}）", "ok")
                    else:
                        self.log(f"当前档位「{PROFILE_TITLES.get(res['profile'], res['profile'])}」"
                                 f"已适配本机硬件（{ass.get('mode', '')}）", "info")
            except Exception as e:
                self.log(f"自动选档异常（不影响使用）：{e}", "warn")

        threading.Thread(target=work, name="autoselect", daemon=True).start()

    def _prewarm_heavy(self) -> None:
        """空闲时先把网页层用到的大模块预热掉（实测依赖链 ≈400ms）。

        只导不碰 Tk 的模块：selection_ui 在 import 期间会调 tkfont.families()，
        在子线程里碰 Tk 不稳定，所以界面模块仍留给主线程按需加载。

        线程优先级压到 BELOW_NORMAL：预热是"趁有空顺手做"，绝不能在首屏还在
        排版时抢主线程的 GIL 和磁盘。慢一点无所谓，用户看不见。
        """
        def work():
            try:
                import ctypes
                ctypes.windll.kernel32.SetThreadPriority(
                    ctypes.windll.kernel32.GetCurrentThread(), -1)   # THREAD_PRIORITY_BELOW_NORMAL
            except Exception:
                pass
            import importlib
            for name in ("xiaoying.glass", "xiaoying.cosmic_ui",
                         "xiaoying.selection_data", "xiaoying.selection_store",
                         "xiaoying.selection_pipeline", "xiaoying.yingdao_exec", "xiaoying.ops_std"):
                try:
                    importlib.import_module(name)
                except Exception:
                    pass
        threading.Thread(target=work, name="prewarm-ui", daemon=True).start()

    def _start_gateway(self) -> None:
        """本地 JSON 网关延后启动：给首帧让路，失败也只记一条日志。"""
        gw_cfg = self.cfg.get("gateway") or {}
        if not (gw_cfg.get("enabled", True) and gw_cfg.get("auto_start", True)):
            return
        try:
            from .gateway import GatewayServer
            self.gateway = GatewayServer(self.cfg)
            self.gateway_url = self.gateway.start()
            self.log(f"本地网关已启动：{self.gateway_url}", "ok")
        except Exception as e:
            self.gateway = None
            self.log(f"本地网关启动失败（不影响本机 UI）：{e}", "warn")

    def _show_splash(self):
        """开屏动画已移除：启动不再播放引导动画，主窗直接进入工作台。"""
        self._splash = None
        self._tk_splash = None

    def _hide_splash(self, force: bool = False):
        """退出程序时用 force 立即收尾；正常就绪后直接显示工作台。"""
        self._splash = None
        self._tk_splash = None
        if force:
            return
        self._reveal_workbench()

    def _reveal_workbench(self, force_show: bool = False):
        wb = getattr(self, "_workbench", None)
        def _dbg(msg):
            try:
                from pathlib import Path
                p = Path(ROOT) / "runtime" / "logs" / "reveal.log"
                p.parent.mkdir(parents=True, exist_ok=True)
                with open(p, "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
            except Exception:
                pass
        _dbg(f"enter wb={wb!r}")
        if wb is None:
            return
        try:
            _dbg(f"exists={wb.winfo_exists()} state={wb.wm_state()}")
            if not wb.winfo_exists():
                return
            # 悬浮白球 / 置顶对话窗已下线：启动直接进入工作台，不再常驻球。
            # 让窗口完成首帧绘制后再显示，避免“动画结束先闪一块空白”
            # 透明上屏：窗口映射瞬间 Windows 会先用类背景（白）刷一遍客户区，
            # 直接 deiconify 就是"闪白一下"。这里先全透明、等首帧画完再淡进来。
            try:
                wb.attributes("-alpha", 0.0)
            except Exception:
                pass
            wb.deiconify()
            _dbg(f"deiconify state={wb.wm_state()}")
            # 只跑 idle 任务（排版+首帧），不要 update()：update() 会把所有待处理
            # 事件（含联网回调、动画、日志泵）一起跑完，实测这一步卡 0~2 秒。
            wb.update_idletasks()
            _dbg("idletasks ok")
            def _fade_in():
                if getattr(wb, "_reveal_done", False):
                    return
                wb._reveal_done = True
                # WebView2 合成面首次可见时会先出 1~2 帧白底（Chromium 侧行为），
                # 抢在 boot:painted 同一帧里上屏就会"闪白一下"。这里再等 140ms，
                # 让合成面把首帧真正提交完，再一次性露出来。
                def _apply():
                    try:
                        if wb.winfo_exists():
                            wb.attributes("-alpha", 1.0)
                    except Exception:
                        pass
                try:
                    wb.after(140, _apply)
                except Exception:
                    _apply()
            # 上屏时机：窗口映射那一刻，客户区还是 Windows 的类背景（白），
            # 直接露出来就是"闪白一下"；而网页层要等 Chromium 交第一帧才有内容，
            # 中间那段空壳看着又像"卡一下"。这里全程 alpha 0，等首页真正画出东西
            # 再一次性露出来：有网页网页层就等它的首帧信号（cockpit 报
            # boot:painted 时会调 _reveal_apply），没有就按短的兜底时间显示。
            wb._reveal_done = False
            wb._reveal_apply = _fade_in
            t_reveal = time.time()

            def _wait_paint():
                if getattr(wb, "_reveal_done", False):
                    return
                try:
                    if not wb.winfo_exists():
                        return
                except Exception:
                    return
                waited = time.time() - t_reveal
                has_web = getattr(wb, "_web_shell_state", None) is not None
                if waited >= 3.6:            # 网页层最迟 3.6 秒，超时也要露
                    _fade_in()
                    return
                if not has_web and waited >= 1.2:   # 没有网页层（原生首页）就快点露
                    _fade_in()
                    return
                try:
                    wb.after(60, _wait_paint)
                except Exception:
                    _fade_in()
            try:
                wb.after(60, _wait_paint)
            except Exception:
                _fade_in()
            wb.lift()
            _dbg(f"lifted state={wb.wm_state()}")
            # 有些桌面工具（如 v2rayN）带 topmost，短时间置顶一次再把权限还回去
            try:
                wb.attributes("-topmost", True)
                wb.after(1200, lambda: wb.attributes("-topmost", False))
            except Exception:
                pass
            wb.focus_force()
            _dbg("focus ok")
            self._apply_cursor_policy()
        except Exception as exc:
            _dbg(f"ERROR {exc!r}")
            pass

    def _on_close(self):
        # 点叉即退：主线程第一步先 withdraw 把窗口从屏幕隐藏（毫秒级），随后只做
        # 不阻塞的标志置位；所有会阻塞的服务停止 / 线程 join / WebView2 宿主释放 /
        # 子进程清理全部丢到后台 daemon 线程，主线程不等待，立即 destroy 退出 mainloop。
        try:
            self.withdraw()
        except Exception:
            pass
        try:
            fb = getattr(self, "_float_ball", None)
            if fb is not None:
                fb.hide()
        except Exception as exc:
            from . import swallow
            swallow.note("app.float_ball_close", exc)
        try:
            self._hide_splash(force=True)
        except Exception:
            pass
        try:
            self.abort.set()
            self.debug.stop()
        except Exception:
            pass
        try:
            for _jattr in ("_log_flush_job", "_log_see_job"):
                _job = getattr(self, _jattr, None)
                if _job:
                    self.after_cancel(_job)
                    setattr(self, _jattr, None)
        except Exception:
            pass
        try:
            self._instance_lock.release()
        except Exception:
            pass

        def _close_bg():
            try:
                wb = getattr(self, "_workbench", None)
                if wb is not None:
                    try:
                        wb.stop_event.set()
                        if getattr(wb, "worker", None) and wb.worker.is_alive():
                            wb.worker.join(timeout=3)
                    except Exception:
                        pass
                # 先兜底清理残留子进程（浏览器 host、选品/网关线程派生进程、模型子进程等），
                # 排除当前主进程自身；再做各服务的优雅释放。
                try:
                    from . import proc_util
                    proc_util.kill_root_tree(str(ROOT), None, self_pid=os.getpid())
                except Exception:
                    pass
                try:
                    if getattr(self, "gateway", None):
                        self.gateway.stop()
                except Exception:
                    pass
                # 停掉编排调度器 / 作业线程与内置 HTTP，避免退出后定时器与端口残留
                try:
                    if getattr(self, "oc", None):
                        self.oc.close()
                except Exception as e:
                    swallow.note("app.close_orchestrator", e)
                try:
                    from .browser import browser
                    browser().close()
                except Exception:
                    pass
                try:
                    if getattr(self, "ollama", None):
                        self.ollama.stop()
                except Exception:
                    pass
                # 优雅释放 WebView2 宿主与帧钟。
                try:
                    if wb is not None:
                        from . import web_shell
                        web_shell.shutdown(wb)
                except Exception:
                    pass
                try:
                    from .frame_clock import shutdown_all
                    shutdown_all()
                except Exception:
                    pass
            except Exception:
                pass

        try:
            _t = threading.Thread(target=_close_bg, name="close-bg", daemon=True)
            _t.start()
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass

    def _idle_work_off(self) -> bool:
        """「不点开始就不干活」：设置里 no_idle_work 默认开。
        关掉后台自检修复、缓存清理、模型自动下载这类用户没让做的事。"""
        try:
            return bool((self.cfg.get("ui") or {}).get("no_idle_work", True))
        except Exception:
            return True

    def _auto_clean_cache(self):
        try:
            from . import cache_cleaner
            out = cache_cleaner.auto_clean(self.cfg)
            db_rows = 0
            db_out = out.get("db") or {}
            for part in (db_out.get("selection") or {}, db_out.get("runs") or {}):
                if isinstance(part, dict):
                    db_rows += sum(int(v) for v in part.values() if isinstance(v, (int, float)))
            if out.get("deleted") or db_rows:
                self.log(f"自动清理：{out.get('deleted')} 个文件 / {out.get('mb')} MB"
                         + (f"，历史记录 {db_rows} 条" if db_rows else ""), "ok")
        except Exception as e:
            self.log(f"自动清理缓存失败：{e}", "warn")

    def _profile_model_tags(self) -> List[str]:
        """当前档位在本地 Ollama 上需要的全部模型（定位/读屏/对话）。"""
        try:
            from . import model_profiles
            prof = model_profiles.get(self.cfg)
        except Exception:
            return []
        base = str((prof.get("endpoints") or {}).get("chat", {}).get("base_url")
                   or prof.get("base_url") or "")
        if "127.0.0.1" not in base and "localhost" not in base:
            return []
        tags: List[str] = []
        for task in ("ground", "vision", "chat"):
            ep = (prof.get("endpoints") or {}).get(task) or {}
            tag = str(ep.get("model") or "").strip()
            if tag and ":" in tag and tag not in tags:
                tags.append(tag)
        return tags

    def _missing_profile_models(self, available: List[str]) -> List[str]:
        have = {str(x).strip() for x in (available or []) if x}
        return [m for m in self._profile_model_tags() if m not in have]

    def _apply_profile_runtime(self, name: str):
        """自检切档后，不重启也让对话立即走新端点。"""
        try:
            from . import model_profiles
            model_profiles.activate(self.cfg, name, persist=True)
            self.llm = LLM(self.cfg)
            try:
                self.assistant.refresh_llm(self.cfg)
            except Exception:
                pass
            self._refresh_status()
            self.log(f"自检已切档：{name} · {(self.cfg.get('llm') or {}).get('base_url')}", "ok")
        except Exception as e:
            self.log(f"自检切档后刷新失败：{e}", "warn")

    def _start_shop_ingest(self):
        """起店铺数据桥接收端；端口被占或失败都不该影响软件启动。"""
        try:
            from . import shop_ingest
            ok = shop_ingest.start()
            tk = shop_ingest.ensure_token()
            if ok:
                self.log("店铺数据桥已就绪 · 127.0.0.1:8787 · 扩展令牌 %s…" % tk[:6], "ok")
            else:
                self.log("店铺数据桥没起来（端口占用？），扩展回传会失败", "warn")
        except Exception as e:
            self.log("店铺数据桥启动失败：%s" % e, "warn")

    def _prune_store_boot(self):
        """按保留期清理选品库过程数据（观测/运行历史），只做一次，失败不影响启动。"""
        try:
            from . import selection_store as st
            keep = int((self.cfg.get("storage") or {}).get("keep_days", 180) or 180)
            out = st.auto_prune(keep_days=keep)
            if out.get("observations") or out.get("runs"):
                self.log("选品库清理：观测 %s 行 / 运行历史 %s 行（保留 %s 天）"
                         % (out.get("observations", 0), out.get("runs", 0), keep), "ok")
        except Exception as e:
            self.log("选品库清理跳过：%s" % e, "warn")

    def _startup_selfcheck(self):
        """启动 3 秒后跑一遍：只做能即时修的项，不在启动时抢着下载大模型。"""
        try:
            time.sleep(3.0)
            from .selfcheck import run_selfcheck
            rep = run_selfcheck(auto_fix=not self._idle_work_off(),
                                log=self.log,
                                on_profile_change=self._apply_profile_runtime,
                                pull_model=False)
            if rep.get("errors"):
                self.log(f"启动自检发现 {rep['errors']} 项待修：详见 runtime/selfcheck/latest.txt", "warn")
                for it in rep.get("items") or []:
                    if it.get("ok") is False and it.get("fix"):
                        self.log(f"  · {it.get('title')}：{it.get('detail')} → {it['fix']}", "warn")
            self._startup_health()
        except Exception as e:
            self.log(f"启动自检失败（不影响使用）：{e}", "warn")

    def _startup_health(self) -> None:
        """运维体检（目录/依赖/数据库/临时文件/锁/指纹/磁盘/备份/残留进程）。

        和上面的自检分工：自检管“该装的东西装没装”，体检管“跑起来会不会越跑越脏”。
        只对可逆、无副作用的项动手；商品数据/采集配置/账号/系统设置只报告不改。
        修了什么写一行日志，没修就完全不吭声，不打扰。
        """
        try:
            from . import health_check
            res = health_check.run(auto_fix=not self._idle_work_off())
        except Exception as e:  # noqa: BLE001
            self.log(f"体检跳过（不影响使用）：{e}", "warn")
            return
        if res.get("fixed"):
            self.log("体检自动修复 %d 项：%s" % (res["fixed"], res.get("summary", "")), "ok")
        if not res.get("ok"):
            names = "、".join(i["name"] for i in res["items"] if not i["ok"])
            self.log(f"体检有 {res['bad']} 项要人工看一眼：{names}（详见 runtime/reports/体检_最新.md）", "warn")

    def _trim_logs_boot(self) -> None:
        """启动后清一次超限的追加型日志，别让 stack_hang.log 这类无限长大。"""
        try:
            from . import app_log
            app_log.trim_runtime_logs()
        except Exception as exc:
            try:
                self.log("日志修剪失败：%s" % str(exc)[:120], "warn")
            except Exception:
                pass

    def act_diag_pack(self) -> None:
        """一键导出诊断包：版本/环境/显卡/体检/日志尾部汇总成一个 txt，
        凭据类字段一律打码，可以直接转发给维护人。后台生成，完成后自动打开。"""
        def work():
            try:
                from . import diag_pack
                out = diag_pack.build(open_after=True)
                msg = ("诊断包已生成：" + str(out)) if out else "诊断包生成失败，请看日志"
                lv = "ok" if out else "warn"
            except Exception as exc:
                msg = "诊断包生成失败：%s" % str(exc)[:160]
                lv = "warn"
            try:
                self.log(msg, lv)
            except Exception:
                pass
        threading.Thread(target=work, name="diag-pack", daemon=True).start()

    def act_selfcheck(self):
        from .selfcheck import open_selfcheck_window
        open_selfcheck_window(self)

    def act_doctor(self):
        """独立进程打开体检医生：即使当前界面卡住，也能检查并修。"""
        import subprocess
        py = ROOT / "py" / "pythonw.exe"
        if not py.exists():
            py = ROOT / "py" / "python.exe"
        try:
            subprocess.Popen([str(py), str(ROOT / "doctor.py")], cwd=str(ROOT),
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            messagebox.showerror("体检医生", _doctor.friendly_error(e) if _doctor else f"打开失败：{e}")

    def _ensure_ollama(self):
        """后台启动内置 Ollama，不阻塞工作台；没有运行时就明确提示。"""
        try:
            out = self.ollama.ensure()
            if out.get("ok"):
                models = out.get("models") or []
                self.log("Ollama 已就绪：" + ("、".join(models) if models else "暂无模型"), "ok")
                missing = self._missing_profile_models(models)
                if missing:
                    self._pull_model_async(missing)
                mm = out.get("minimind") or {}
                if mm.get("ok"):
                    self.log("MiniMind 已注册为 minimind-cua", "ok")
                elif mm.get("error"):
                    self.log("MiniMind 注册失败：" + str(mm.get("error")), "warn")
            else:
                self.log("Ollama 未就绪：" + str(out.get("error") or "未知原因"), "warn")
        except Exception as e:
            self.log(f"Ollama 启动检查失败：{e}", "warn")

    def _pull_model_async(self, model):
        """本地缺模型时后台按档位顺序下载；可传单个模型或模型列表。"""
        models = [model] if isinstance(model, str) else list(model or [])
        models = [str(m).strip() for m in models if str(m).strip()]
        new: List[str] = []
        for m in models:
            if m not in self._pull_seen:
                self._pull_seen.add(m)
                new.append(m)
        if not new:
            return
        self._pull_queue.extend(new)
        if self._pull_thread and self._pull_thread.is_alive():
            self.log("还有模型在下载，已把缺少的模型加入下载队列：" + "、".join(new), "info")
            return
        self.log("本地缺少模型：" + "、".join(new)
                 + "；已开始后台下载（首次需要一些时间，可继续用其他功能）", "warn")

        def worker():
            while self._pull_queue:
                m = self._pull_queue.pop(0)
                self._pull_model_name = m
                try:
                    out = self.ollama.optional_pull(m)
                    if out.get("ok"):
                        self.log(f"模型「{m}」下载完成，AI 助手现在可用", "ok")
                    else:
                        self.log(f"模型「{m}」下载失败：" + str(out.get("error") or out.get("stderr") or ""), "err")
                except Exception as exc:
                    self.log(f"模型「{m}」下载异常：{exc}", "err")
            self._pull_model_name = ""

        self._pull_thread = threading.Thread(target=worker, daemon=True)
        self._pull_thread.start()

    def _auto_select_profile(self):
        """启动时按硬件自动选档；用户手动锁定后不再自动覆盖。"""
        sel = self.cfg.setdefault("model_selection", {"auto": True, "locked": False})
        if not sel.get("auto", True) or sel.get("locked", False):
            return None
        try:
            from . import autoselect
            return autoselect.select(self.cfg, persist=True)
        except Exception as e:
            return {"error": str(e)}

    def _banner(self):
        self.log("小莹智能工作台已启动", "ok")
        self.log("执行层：流程框架 ｜ 调度服务 ｜ 指令库 34 条", "info")
        sec = self.cfg.get("_secrets") or {}
        if sec.get("migrated"):
            self.log(f"安全：已将 {sec.get('migrated')} 个明文 Key/Token 迁移为 DPAPI 密文", "ok")
        elif sec.get("state") == "sealed":
            self.log("安全：config.json 中的 Key/Token 已启用 DPAPI 加密", "ok")
        elif sec.get("state") == "error":
            self.log("安全：密钥库初始化失败，请检查 config.json：" + str(sec.get("error")), "warn")
        if self._auto_sel:
            a = self._auto_sel
            if a.get("error"):
                self.log("自动选档失败，沿用当前档位：" + str(a["error"]), "warn")
            else:
                ass = a.get("assess") or {}
                if a.get("changed"):
                    self.log(f"已按本机硬件自动切换到「{PROFILE_TITLES.get(a['profile'], a['profile'])}」"
                             f"（{ass.get('mode', '')}）", "ok")
                else:
                    self.log(f"当前档位「{PROFILE_TITLES.get(a['profile'], a['profile'])}」"
                             f"已适配本机硬件（{ass.get('mode', '')}）", "info")
                for w in ass.get("warnings", []):
                    self.log(w, "warn")
                hw = ass.get("hardware") or {}
                gp = hw.get("gpu") or {}
                primary = gp.get("primary") or {}
                gpu_name = primary.get("name") or ("未检测到 NVIDIA 独显" if not gp.get("available") else "显卡")
                self.log(f"硬件扫描：CPU {hw.get('cpu', '?')} 线程 · 内存 {hw.get('ram_gb', '?')}GB · "
                         f"{gpu_name} · 显存 {ass.get('vram_gb', 0):g}GB", "info")
        # 模型健康检查、Ollama 探测和 Excel COM 检测都可能耗时数秒，
        # 放到界面显示后的后台线程，不再让主窗口启动时白等
        self.after(200, self._start_startup_checks)
        # 运行资源（models/ollama/webview2…）改到界面起来之后**后台**补齐：
        # 首装/重装不再卡在下载窗里等半小时，缺的那部分能力只是稍后可用。
        from . import app_log
        try:
            from . import asset_boot
            asset_boot.start(self, delay_ms=1200)
        except Exception as exc:
            app_log.warn("资源后台补齐启动", exc)
        # 卡顿采样器：平时零开销地盯事件循环，Ctrl+Alt+F 就地把 3 秒手感记成 JSON
        try:
            from . import jank_probe
            self.jank = jank_probe.JankProbe(self, app_log.log_dir(), context=self._jank_context)
        except Exception as exc:
            self.jank = None
            app_log.warn("卡顿采样器启动", exc)
        # 全局滚动忙闲钩子：任何页面开始滚，背景星场/极光都让路。
        # 以前只有主工作台那条链路传了 on_busy，设置页/利润页/选品页滚动时星场照画，
        # 滚动重绘和星场重绘抢同一帧，手感就是"一卡一卡"。
        try:
            from . import smooth_scroll
            smooth_scroll.add_busy_hook(self._on_any_scroll)
        except Exception as exc:
            app_log.warn("滚动忙闲钩子注册", exc)

    def _start_ocr_probe(self) -> None:
        if self._ocr_probe_started:
            return
        self._ocr_probe_started = True

        def worker():
            try:
                ok = bool(self.ocr.available)
                engine = self.ocr.engine if ok else ""
                err = "" if ok else str(self.ocr.error or "")
            except Exception as exc:
                ok, engine, err = False, "", f"OCR 检测异常：{exc}"
            self.q.put(("ocr_state", (ok, engine, err)))

        threading.Thread(target=worker, name="ocr-probe", daemon=True).start()

    def _start_startup_checks(self) -> None:
        if self._startup_checks_started:
            return
        self._startup_checks_started = True

        def emit(text: str, level: str = "info") -> None:
            self.q.put(("log", text, level))

        def worker():
            # 本地模型健康接口最多等 1.2 秒；Ollama / Excel COM 检测也不阻塞界面
            try:
                if self.llm.ready:
                    local = ("127.0.0.1" in self.llm.endpoint("chat")["base_url"]
                             or "localhost" in self.llm.endpoint("chat")["base_url"])
                    if local:
                        h = self.llm.health(timeout=1.2, cache_seconds=20)
                        ids = h.get("models") or []
                        if h.get("ok") and ids:
                            missing = self._missing_profile_models(ids)
                            if missing and not self._idle_work_off():
                                emit("模型未下载：" + "、".join(missing) + "；已转入后台自动下载", "warn")
                                self.q.put(("pull_models", missing))
                            elif missing:
                                emit("模型未下载：" + "、".join(missing)
                                     + "；后台下载已关，需要时在设置里点下载", "warn")
                            else:
                                emit(f"视觉模型就绪：{self.llm.model}", "ok")
                        elif not h.get("ok"):
                            emit(f"本地模型服务未启动：{h.get('error') or self.llm.endpoint('chat')['base_url']}"
                                 "（后台会自动拉起，稍等片刻）", "warn")
                        else:
                            emit(f"视觉模型就绪：{self.llm.model}", "ok")
                    else:
                        emit(f"视觉模型就绪：{self.llm.model}", "ok")
                else:
                    emit("未配置大模型：AI 六件套中的视觉定位/识别不可用，标准指令与 OCR 仍可跑", "warn")
            except Exception as exc:
                emit(f"模型体检失败：{exc}", "warn")
            # complex（云端兜底）端点自动探活：不可达静默回落本地，不阻断启动。
            try:
                cx = self.llm._complex_endpoint("chat")
                if cx and cx.get("base_url"):
                    import urllib.request as _urq
                    _u = str(cx["base_url"]).rstrip("/")
                    if not _u.endswith("/models"):
                        _u = _u + ("/models" if not _u.endswith("/v1") else "/models")
                    _req = _urq.Request(_u, headers={"Authorization": f"Bearer {cx.get('api_key', '')}"})
                    with _urq.urlopen(_req, timeout=2.0) as _r:
                        _r.read(512)
                    emit(f"云端复杂任务端点已连通：{cx.get('model')}", "ok")
                else:
                    emit("未配置独立云端复杂任务端点；复杂任务走当前本地模型，失败后可在设置接入云端。", "info")
            except Exception as cx_exc:
                emit(f"云端复杂任务端点暂不可达，已回落本地模型：{str(cx_exc)[:120]}", "warn")
            try:
                from . import health
                for item in health.check_all():
                    emit(f"体检 · {item.get('name')}：{item.get('detail')}",
                         "ok" if item.get("ok") else "warn")
            except Exception as exc:
                emit(f"启动体检失败：{exc}", "warn")

        threading.Thread(target=worker, name="startup-checks", daemon=True).start()

    # ------------------------------------------------------------ 样式
    def _install_pace(self):
        """全局记一次"人还在操作"，动画据此决定跑满帧还是降到 60 帧。

        只挂一次 bind_all，回调里就一个时间戳赋值，开销可以忽略；
        任一绑定失败也不该影响启动，所以整段兜住。
        """
        try:
            from . import pace
            pace.touch()
            events = ("<Motion>", "<ButtonPress>", "<KeyPress>", "<MouseWheel>",
                      "<Button-4>", "<Button-5>", "<<Paste>>")
            for ev in events:
                try:
                    self.bind_all(ev, lambda _e: pace.touch(), add="+")
                except Exception:
                    continue
        except Exception:
            pass

    def _style_ttk(self):
        fam = self.th["family"]
        C = theme.C
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure(".", background=C["bg"], foreground=C["text"], font=(fam, 9))
        st.configure("TNotebook", background=C["bg"], borderwidth=0, tabmargins=[4, 4, 4, 0])
        st.configure("TNotebook.Tab", background=C["panel"], foreground=C["sub"], padding=[12, 5],
                     font=(fam, 9))
        st.map("TNotebook.Tab", background=[("selected", C["panel2"])],
               foreground=[("selected", C["text"])])
        st.configure("Treeview", background=C["panel2"], fieldbackground=C["panel2"],
                     foreground=C["text"], rowheight=22, borderwidth=0, font=(fam, 9))
        st.configure("Treeview.Heading", background=C["panel"], foreground=C["sub"], borderwidth=0,
                     font=(fam, 8))
        st.map("Treeview", background=[("selected", C["accent"])])
        st.configure("Vertical.TScrollbar", background=C["panel2"], troughcolor=C["bg"],
                     bordercolor=C["bg"], arrowcolor=C["sub"], width=10)
        st.map("Vertical.TScrollbar", background=[("active", C["accent2"]),
                                                   ("!disabled", C["panel2"])],
               arrowcolor=[("active", C["text"])])

    def _btn(self, parent, text, cmd, kind="normal", width=None, small=False):
        """玻璃按钮：真实渲染的材质图（上亮边 / 下暗边 / 外投影），按下会下沉 1px。"""
        C = theme.C
        k2 = {"normal": "glass", "ghost": "glass", "back": "glass",
              "dark": "dark", "primary": "primary", "ai": "primary",
              "danger": "danger"}.get(kind, "glass")
        b = glass.GlassButton(
            parent, text=text, command=cmd, kind=k2,
            font=(self.th["family"], 10 if small else 11, "bold" if k2 in ("primary", "dark") else "normal"),
            padx=11 if small else 15, pady=5 if small else 7,
            fg=("#C23A3A" if kind == "danger" else (C["accent"] if kind == "back" else None)),
        )
        return b

    # ------------------------------------------------------------ 主框架
    def _build(self):
        C = theme.C
        self._build_top()

        self.statusbar = tk.Frame(self, bg=C["panel"], height=28)
        self.statusbar.pack(side="bottom", fill="x")
        self.statusbar.pack_propagate(False)

        self.bottom = tk.Frame(self, bg=C["bg"], height=230)
        self.bottom.pack(side="bottom", fill="x")
        self.bottom.pack_propagate(False)
        self._build_bottom()

        body = tk.Frame(self, bg=C["bg"])
        body.pack(fill="both", expand=True)

        self.left = tk.Frame(body, bg=C["panel"], width=320)
        self.left.pack(side="left", fill="y")
        self.left.pack_propagate(False)
        self._build_left()

        self.right = tk.Frame(body, bg=C["panel"], width=430)
        self.right.pack(side="right", fill="y")
        self.right.pack_propagate(False)
        self._build_right()

        self.center = tk.Frame(body, bg=C["bg"])
        self.center.pack(side="left", fill="both", expand=True)
        self._build_center()

        self._build_status()
        self.bind("<F5>", lambda e: self.act_run())
        self.bind("<Control-Shift-P>", lambda e: self.quick_add())
        self.bind("<Control-s>", lambda e: self.act_save())
        self.bind("<Control-b>", lambda e: self.act_browser())
        self.bind("<Control-k>", lambda e: self._focus_command_search())
        self.bind("<F1>", lambda e: self.act_diagnostics())

    def _focus_command_search(self):
        """Ctrl+K：把焦点送到左侧指令搜索框，输入即筛选。"""
        try:
            self.search_ent.focus_set()
            self.search_ent.select_range(0, "end")
            self.search_ent.icursor("end")
            return "break"
        except Exception:
            return None

    def _build_top(self):
        C = theme.C
        top = tk.Frame(self, bg=C["panel"], height=64)
        top.pack(side="top", fill="x")
        top.pack_propagate(False)

        # 顶部也是一层流动星云：按钮浮在星场上，而不是一块死黑面板
        top_flow_canvas = tk.Canvas(top, bg=C["bg"], highlightthickness=0)
        top_flow_canvas.place(x=0, y=0, relwidth=1, relheight=1)
        self.top_flow = CosmicFlow(top_flow_canvas, top="#080314", bottom="#241046",
                                   base=True, stars=38, glows=2, tag="top_flow",
                                   fps=18, seed=31901)
        # Canvas 的 lower 是 tag_lower，窗口层级不用动：它比后创建的按钮先创建，天然在底层

        # 左侧：返回主页 + 品牌
        self._btn(top, "←  工作台", self.act_workbench, kind="back", small=True).pack(
            side="left", padx=(10, 4), pady=12)
        logo = tk.Canvas(top, width=30, height=30, bg=C["panel"], highlightthickness=0)
        logo.pack(side="left", padx=(8, 8), pady=13)
        logo.create_oval(1, 1, 29, 29, fill=C["nav"], outline="")
        logo.create_text(15, 15, text="莹", fill="#fff", font=(self.th["family"], 11, "bold"))

        tk.Label(top, text="小莹 AI", bg=C["panel"], fg=C["text"],
                 font=(self.th["family"], 12, "bold")).pack(side="left")
        tk.Label(top, text="选品助手", bg=C["panel"], fg=C["sub"],
                 font=(self.th["family"], 9)).pack(side="left", padx=8, pady=(3, 0))

        # 常用入口单独做成显眼按钮，不和普通工具挤在一起
        self._btn(top, "◉  浏览器  Ctrl+B", self.act_browser, kind="dark", small=True).pack(
            side="left", padx=(14, 2), pady=12)

        right = tk.Frame(top, bg=C["panel"])
        right.pack(side="right", padx=10)
        self.btn_run = self._btn(right, "▶ 运行", self.act_run, kind="primary")
        self.btn_run.pack(side="right", padx=3)
        self.btn_stop = self._btn(right, "■ 停止", self.act_stop, kind="danger", small=True)
        self.btn_stop.pack(side="right", padx=3)
        # 低频功能收进“更多”，工具栏只留高频动作，界面更干净
        more = tk.Menubutton(right, text="更多  ⌄", bg=C["panel"], fg=C["sub"],
                             activebackground=C["hover"], activeforeground=C["accent"],
                             relief="flat", bd=0, cursor="hand2",
                             font=(self.th["family"], 10), padx=12, pady=6)
        menu = tk.Menu(more, tearoff=0, font=(self.th["family"], 10))
        for text, cmd in (("FastMoss API", self.act_fastmoss_panel),
                          ("运行自检  F1", self.act_diagnostics),
                          ("一键自检与修复", self.act_selfcheck),
                          ("体检医生（崩溃急救）", self.act_doctor),
                          ("回到工作台", self.act_workbench)):
            menu.add_command(label=text, command=cmd)
        more.configure(menu=menu)
        more.pack(side="right", padx=2)

        # 流动极光分隔线：流程自动化页也有“活着”的宇宙光
        try:
            self.aurora = AuroraStrip(self, height=10, bg=C["bg"])
            self.aurora.pack(fill="x")
        except Exception:
            pass
        tk.Frame(self, bg=C["line"], height=1).pack(fill="x")

    # ------------------------------------------------------------ 左侧指令库
    def _build_left(self):
        C = theme.C
        head = tk.Frame(self.left, bg=C["panel"])
        head.pack(fill="x", padx=12, pady=(12, 4))
        tk.Label(head, text="指令", bg=C["panel"], fg=C["text"],
                 font=(self.th["family"], 13, "bold")).pack(side="left")
        try:
            from . import yingdao_lib
            _yd_total = len(yingdao_lib.load_blocks())
        except Exception:
            _yd_total = 0
        tk.Label(head, text=f"{len(OPS)}+{_yd_total}", bg=C["panel"], fg=C["sub"],
                 font=(self.th["family"], 9)).pack(side="left", padx=6)
        tk.Label(head, text="≡", bg=C["panel"], fg=C["sub"], font=(self.th["family"], 11)).pack(side="right")

        sbox = tk.Frame(self.left, bg=C["panel2"], highlightthickness=1,
                        highlightbackground=C["line"])
        sbox.pack(fill="x", padx=10, pady=(2, 10))
        tk.Label(sbox, text="⌕", bg=C["panel2"], fg=C["sub"],
                 font=(self.th["family"], 12)).pack(side="left", padx=(8, 2))
        self.search_ent = ent = tk.Entry(sbox, textvariable=self.search_var, bg=C["panel2"], fg=C["text"], relief="flat",
                       insertbackground=C["text"], font=(self.th["family"], 10))
        ent.pack(side="left", fill="x", expand=True, pady=8, padx=(0, 8))
        self.search_ph = tk.Label(ent, text="搜索指令（Ctrl+K）", bg=C["panel2"], fg=C["sub"],
                                  font=(self.th["family"], 10), cursor="xterm")
        self.search_ph.place(x=1, rely=0.5, anchor="w")
        self.search_ph.bind("<Button-1>", lambda e: ent.focus_set())
        ent.bind("<Up>", lambda e: (self._cmd_move(-1), "break"))
        ent.bind("<Down>", lambda e: (self._cmd_move(1), "break"))
        ent.bind("<Return>", lambda e: (self._cmd_activate(self._cmd_hits[self._cmd_sel] if self._cmd_sel >= 0 and self._cmd_hits else None), "break"))

        ybar = tk.Frame(self.left, bg=C["panel"])
        ybar.pack(fill="x", padx=10, pady=(0, 6))
        tk.Label(ybar, text="快捷入口", bg=C["panel"], fg=C["sub"],
                 font=(self.th["family"], 9), anchor="w").pack(fill="x", pady=(0, 4))
        quick = tk.Frame(ybar, bg=C["panel"])
        quick.pack(fill="x")
        for i in range(3):
            quick.grid_columnconfigure(i, weight=1, uniform="quick")
        self.quick_btns: Dict[str, tk.Button] = {}
        for idx, (label, cat) in enumerate((("AI 操作屏幕", "AI操作屏幕 CUA"),
                                            ("流程控制", "流程控制"))):
            b = tk.Button(quick, text=label, command=lambda c=cat: self._quick_cat(c),
                          bd=0, relief="flat", bg=C["panel2"], fg=C["text"],
                          activebackground=C["hover"], activeforeground=C["text"],
                          font=(self.th["family"], 9), padx=4, pady=7, cursor="hand2",
                          highlightthickness=1, highlightbackground=C["line"])
            b.grid(row=0, column=idx, sticky="we", padx=(0, 5))
            self.quick_btns[cat] = b
        tk.Label(ybar, text="点一级类目展开；再点一次收起", bg=C["panel"], fg=C["sub"],
                 font=(self.th["family"], 8), anchor="w").pack(fill="x", pady=(5, 0))

        self.cmd_wrap = tk.Frame(self.left, bg=C["panel"])
        self.cmd_wrap.pack(fill="both", expand=True)
        self.cmd_canvas = tk.Canvas(self.cmd_wrap, bg=C["panel"], highlightthickness=0)
        sb = ttk.Scrollbar(self.cmd_wrap, orient="vertical", command=self.cmd_canvas.yview)
        self.cmd_canvas.configure(yscrollcommand=sb.set)
        smooth_scroll.bind_scrollbar(self.cmd_canvas, sb,
                                     on_busy=self._ambient_pause, on_idle=self._ambient_resume)
        self.cmd_canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.cmd_frame = tk.Frame(self.cmd_canvas, bg=C["panel"])
        self.cmd_canvas.create_window((0, 0), window=self.cmd_frame, anchor="nw", tags="inner")
        self.cmd_frame.bind("<Configure>",
                            lambda e: self.cmd_canvas.configure(scrollregion=self.cmd_canvas.bbox("all")))
        self.cmd_canvas.bind("<Configure>",
                             lambda e: self.cmd_canvas.itemconfigure("inner", width=e.width))
        for seq, d in (("<MouseWheel>", 0), ("<Button-4>", -1), ("<Button-5>", 1)):
            self.cmd_canvas.bind(seq, lambda e, d=d: self._scroll_widget(self.cmd_canvas, e, d))
        self._bind_wheel_globally()
        self._render_cmds()

    def focus_search(self) -> bool:
        """Ctrl+K：聚焦指令搜索框；宿主窗未起时先唤起工作台再延迟聚焦。"""
        ent = getattr(self, "search_ent", None)
        try:
            if ent is not None and ent.winfo_exists():
                ent.focus_set()
                try:
                    ent.select_range(0, "end")
                except Exception as e:
                    swallow.note("app.search_focus_select", e)
                return True
        except Exception as e:
            swallow.note("app.search_focus", e)
        try:
            self.act_workbench()
            def _later() -> None:
                e2 = getattr(self, "search_ent", None)
                try:
                    if e2 and e2.winfo_exists():
                        e2.focus_set()
                        e2.select_range(0, "end")
                except Exception as e:
                    swallow.note("app.search_focus_later", e)
            self.after(200, _later)
        except Exception as e:
            swallow.note("app.search_focus_fallback", e)
        return False

    def _schedule_render_cmds(self) -> None:
        """搜索输入防抖：连续按键只在停顿后全量重建一次命令树，避免每敲一字就 destroy/rebuild。"""
        if self._cmd_search_job is not None:
            try:
                self.after_cancel(self._cmd_search_job)
            except Exception:
                pass
        self._cmd_search_job = self.after(140, self._render_cmds)

    def _op_match(self, op: Dict[str, Any], cat: str, kw: str) -> bool:
        """指令命中：名称 / 类目 / 说明 / 别名任一包含关键词即可；
        纯字母数字关键词再按中文首字母命中（如 txs 命中「填写输入框」）。"""
        if not kw:
            return True
        hay = [str(op.get("name") or ""), cat, str(op.get("desc") or "")]
        for al in (op.get("alias") or []):
            hay.append(str(al))
        if any(kw in h.lower() for h in hay):
            return True
        if not any("一" <= c <= "鿿" for c in kw):
            from . import pinyin_min
            return any(pinyin_min.match_by_initial(h, kw) for h in hay)
        return False

    def _render_cmds(self):
        C = theme.C
        for w in self.cmd_frame.winfo_children():
            w.destroy()
        self._cmd_hits = []
        self._cmd_sel = -1
        kw = self.search_var.get().strip().lower()
        try:
            if kw:
                self.search_ph.place_forget()
            else:
                self.search_ph.place(x=1, rely=0.5, anchor="w")
        except Exception:
            pass
        # 快捷入口高亮
        try:
            for cat, btn in getattr(self, "quick_btns", {}).items():
                on = (self.pinned_cat == cat and not kw)
                btn.configure(bg=C["accent"] if on else C["panel2"],
                              fg="#ffffff" if on else C["text"],
                              highlightbackground=C["accent"] if on else C["line"])
        except Exception:
            pass
        if self.pinned_cat and not kw:
            topbar = tk.Frame(self.cmd_frame, bg=C["panel"], cursor="hand2")
            topbar.pack(fill="x", padx=6, pady=(4, 2))
            tk.Label(topbar, text="←  全部指令", bg=C["panel"], fg=C["accent"],
                     font=(self.th["family"], 9), cursor="hand2").pack(side="left", padx=4)
            topbar.bind("<Button-1>", lambda e: self._clear_quick())
            for w in topbar.winfo_children():
                w.bind("<Button-1>", lambda e: self._clear_quick())

        cats = [self.pinned_cat] if (self.pinned_cat and not kw) else CATEGORIES
        for cat in cats:
            items = [o for o in OPS if o["category"] == cat]
            if kw:
                items = [o for o in items if self._op_match(o, cat, kw)]
            if not items:
                continue
            pinned = bool(self.pinned_cat and not kw)
            collapsed = self.collapsed.get(cat, True) and not kw and not pinned
            header = tk.Frame(self.cmd_frame, bg=C["panel"], cursor="hand2")
            header.pack(fill="x", padx=4, pady=(7, 2))
            tk.Label(header, text="▸" if collapsed else "▾", bg=C["panel"], fg=C["sub"],
                     font=(self.th["family"], 9), width=2).pack(side="left", padx=(4, 0))
            tk.Label(header, text=cat, bg=C["panel"], fg=C["text"],
                     font=(self.th["family"], 10, "bold")).pack(side="left")
            tk.Label(header, text=str(len(items)), bg=C["panel"], fg=C["sub"],
                     font=(self.th["family"], 8)).pack(side="right", padx=8)
            for w in header.winfo_children():
                w.bind("<Button-1>", lambda e, c=cat: self._toggle_cat(c))
            if collapsed:
                continue
            for op in items:
                self._cmd_row(op)
        # ---- 影刀标准指令库：一级 / 二级类目分层 ----
        self._render_yingdao(kw)
        try:
            self.cmd_frame.update_idletasks()
            self.cmd_canvas.configure(scrollregion=self.cmd_canvas.bbox("all"))
        except Exception:
            pass

    def _quick_cat(self, cat: str) -> None:
        self.pinned_cat = None if self.pinned_cat == cat else cat
        if self.pinned_cat:
            self.collapsed[cat] = False
        self._render_cmds()

    def _clear_quick(self) -> None:
        self.pinned_cat = None
        self._render_cmds()

    def _toggle_cat(self, cat):
        if self.pinned_cat == cat:
            self.pinned_cat = None
        else:
            self.collapsed[cat] = not self.collapsed.get(cat, True)
        self._render_cmds()

    def _cmd_row(self, op):
        C = theme.C
        row = tk.Frame(self.cmd_frame, bg=C["panel"], cursor="hand2")
        row.pack(fill="x", padx=4, pady=1)
        icon = tk.Label(row, text=icon_of(op), bg=C["panel"], fg=C["sub"], width=3,
                        font=(self.th["family"], 11))
        icon.pack(side="left", padx=(18, 4), pady=6)
        name = tk.Label(row, text=op["name"], bg=C["panel"], fg=C["text"], anchor="w",
                        font=(self.th["family"], 10))
        name.pack(side="left", fill="x", expand=True)
        widgets = [row, icon, name]
        if op["category"] == "AI操作屏幕 CUA":
            widgets.append(tk.Label(row, text="AI", bg=C["panel"], fg=C["ai"],
                                    font=(self.th["family"], 6, "bold")))
            widgets[-1].pack(side="right", padx=(0, 6))

        entry = {"op": op, "widgets": widgets, "row": row}
        self._cmd_hits.append(entry)

        def paint(bg):
            for w in widgets:
                try:
                    w.configure(bg=bg)
                except Exception as e:
                    swallow.note("app.cmd_hits_paint", e)

        def enter(_e):
            paint(C["panel2"])

        def leave(_e):
            if self._cmd_hits.index(entry) != self._cmd_sel:
                paint(C["panel"])

        for w in widgets:
            w.bind("<Enter>", enter)
            w.bind("<Leave>", leave)
            w.bind("<Button-1>", lambda e, o=op, en=entry: (self._cmd_pick(en), self.describe_op(o)))
            w.bind("<Double-Button-1>", lambda e, o=op: self.add_step(o["type"]))

    def _cmd_pick(self, entry) -> None:
        """键盘 / 鼠标选中某条指令：刷新高亮位置。"""
        self._cmd_sel = self._cmd_hits.index(entry) if entry in self._cmd_hits else -1
        C = theme.C
        for i, en in enumerate(self._cmd_hits):
            paint_bg = C["panel2"] if i == self._cmd_sel else C["panel"]
            for w in en["widgets"]:
                try:
                    w.configure(bg=paint_bg)
                except Exception as e:
                    swallow.note("app.cmd_hits_repaint", e)

    def _cmd_activate(self, entry) -> None:
        if not entry:
            return
        self._cmd_pick(entry)
        self.describe_op(entry["op"])

    def _cmd_move(self, delta: int) -> None:
        if not self._cmd_hits:
            return
        n = len(self._cmd_hits)
        self._cmd_sel = (self._cmd_sel + delta) % n if self._cmd_sel >= 0 else (0 if delta > 0 else n - 1)
        self._cmd_activate(self._cmd_hits[self._cmd_sel])

    # ------------------------------------------------------------ 影刀指令库
    def _render_yingdao(self, kw: str):
        from . import yingdao_lib
        groups = yingdao_lib.tree_groups(kw)
        if not groups:
            return
        C = theme.C
        for l1, subs in groups:
            key1 = "yd:" + l1
            collapsed1 = self.collapsed.get(key1, True) and not kw
            total = sum(len(bl) for _, bl in subs)
            header = tk.Frame(self.cmd_frame, bg=C["panel"], cursor="hand2")
            header.pack(fill="x", padx=4, pady=(7, 2))
            tk.Label(header, text="▸" if collapsed1 else "▾", bg=C["panel"], fg=C["sub"],
                     font=(self.th["family"], 9), width=2).pack(side="left", padx=(4, 0))
            tk.Label(header, text=l1, bg=C["panel"], fg=C["text"],
                     font=(self.th["family"], 10, "bold")).pack(side="left")
            tk.Label(header, text=str(total), bg=C["panel"], fg=C["sub"],
                     font=(self.th["family"], 8)).pack(side="right", padx=8)
            for w in header.winfo_children():
                w.bind("<Button-1>", lambda e, k=key1: self._toggle_yd(k))
            if collapsed1:
                continue
            multi = len(subs) > 1
            for l2, blocks in subs:
                key2 = key1 + "\x1f" + l2
                if multi:
                    collapsed2 = self.collapsed.get(key2, True) and not kw
                    h2 = tk.Frame(self.cmd_frame, bg=C["panel"], cursor="hand2")
                    h2.pack(fill="x", padx=4, pady=(2, 1))
                    tk.Label(h2, text="·", bg=C["panel"], fg=C["sub"],
                             font=(self.th["family"], 9), width=2).pack(side="left", padx=(18, 0))
                    tk.Label(h2, text=l2, bg=C["panel"], fg=C["sub"],
                             font=(self.th["family"], 9, "bold")).pack(side="left")
                    tk.Label(h2, text=str(len(blocks)), bg=C["panel"], fg=C["sub"],
                             font=(self.th["family"], 8)).pack(side="right", padx=8)
                    for w in h2.winfo_children():
                        w.bind("<Button-1>", lambda e, k=key2: self._toggle_yd(k))
                    if collapsed2:
                        continue
                for b in blocks:
                    self._yd_row(b, deep=multi)

    def _toggle_yd(self, key: str):
        self.collapsed[key] = not self.collapsed.get(key, True)
        self._render_cmds()

    def _yd_row(self, b: Dict[str, Any], deep: bool = False):
        from . import yingdao_lib
        C = theme.C
        row = tk.Frame(self.cmd_frame, bg=C["panel"], cursor="hand2")
        row.pack(fill="x", padx=4, pady=1)
        indent = 36 if deep else 18
        icon = tk.Label(row, text="影", bg=C["panel"], fg=C["sub"], width=3,
                        font=(self.th["family"], 10))
        icon.pack(side="left", padx=(indent, 4), pady=6)
        name = tk.Label(row, text=b.get("name") or b["id"], bg=C["panel"], fg=C["text"],
                        anchor="w", font=(self.th["family"], 10))
        name.pack(side="left", fill="x", expand=True)
        rd = yingdao_lib.readiness(b["id"])
        if rd == "ready":
            dot, fg = "●", C["ai"]
        elif rd == "not_ready":
            dot, fg = "◐", C["warn"]
        else:
            dot, fg = "·", C["sub"]
        tag = tk.Label(row, text=dot, bg=C["panel"], fg=fg,
                       font=(self.th["family"], 8))
        tag.pack(side="right", padx=(0, 6))
        widgets = [row, icon, name, tag]

        def enter(_e):
            for w in widgets:
                w.configure(bg=C["panel2"])

        def leave(_e):
            for w in widgets:
                w.configure(bg=C["panel"])

        for w in widgets:
            w.bind("<Enter>", enter)
            w.bind("<Leave>", leave)
            w.bind("<Button-1>", lambda e, blk=b: self._describe_yd(blk))
            w.bind("<Double-Button-1>", lambda e, blk=b: self._insert_yd(blk))

    def _describe_yd(self, b: Dict[str, Any]):
        from . import yingdao_lib
        self.set_status_right(f"{b.get('name')} · {b.get('category', '')}")
        self.log(f"{b.get('name')}：{b.get('desc') or '影刀标准指令'}", "ai")
        rd = yingdao_lib.readiness(b["id"])
        if rd == "not_ready":
            self.log("　状态：当前环境不可执行 — " + yingdao_lib.readiness_note(b["id"]), "warn")
        elif rd == "placeholder":
            self.log("　状态：内部占位/容器块，无独立动作", "sub")
        elif rd == "ready":
            self.log("　状态：已接入本地执行层，参数补全即可运行", "ok")

    def _insert_yd(self, b: Dict[str, Any]):
        from . import yingdao_lib
        rd = yingdao_lib.readiness(b["id"])
        if rd == "not_ready":
            messagebox.showinfo("当前环境不可执行",
                                yingdao_lib.readiness_note(b["id"]), parent=self)
            return
        if rd == "placeholder":
            messagebox.showinfo("占位块", "该指令为内部占位/容器块，不能单独插入执行。", parent=self)
            return
        op_type, params, errs = yingdao_lib.to_step(b["id"])
        if op_type is None:
            messagebox.showinfo("执行器缺失",
                                (errs[0] if errs else "该指令未接入执行层") + "\n\n可先在指令库查看参数规格。",
                                parent=self)
            return
        if errs:
            messagebox.showwarning("参数不通过", "\n".join(errs[:6]), parent=self)
            return
        before = len(self.wf.steps)
        self.add_step(op_type, params)
        if len(self.wf.steps) > before:
            self.log(f"已添加影刀指令：{b.get('name')} → {op_type}（参数面板补全）")

    def describe_op(self, op):
        self.log(f"{op['name']}：{op['desc']}", "ai")
        self.set_status_right(f"{op['name']} · {op['category']}")

    # ------------------------------------------------------------ 中间流程
    def _build_center(self):
        C = theme.C
        strip = tk.Frame(self.center, bg=C["bg"], height=34)
        strip.pack(fill="x", padx=8, pady=(8, 0))
        strip.pack_propagate(False)
        tab = tk.Frame(strip, bg=C["panel2"])
        tab.pack(side="left")
        tk.Label(tab, text="主流程.flow", bg=C["panel2"], fg=C["text"],
                 font=(self.th["family"], 9)).pack(padx=12, pady=6)
        tk.Label(strip, text="＋", bg=C["bg"], fg=C["sub"],
                 font=(self.th["family"], 11), cursor="hand2").pack(side="left", padx=8)
        self._btn(strip, "＋ 添加指令", self.quick_add, kind="ai", small=True).pack(side="right")

        wrap = tk.Frame(self.center, bg=C["bg"])
        wrap.pack(fill="both", expand=True, padx=8, pady=6)
        self.canvas = tk.Canvas(wrap, bg=C["bg"], highlightthickness=0)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        smooth_scroll.bind_scrollbar(self.canvas, sb,
                                     on_busy=self._ambient_pause, on_idle=self._ambient_resume)
        self.canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.steps_frame = tk.Frame(self.canvas, bg=C["bg"])
        self.canvas.create_window((0, 0), window=self.steps_frame, anchor="nw", tags="inner")
        self.steps_frame.bind("<Configure>",
                              lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>",
                         lambda e: self.canvas.itemconfigure("inner", width=e.width))
        for seq, d in (("<MouseWheel>", 0), ("<Button-4>", -1), ("<Button-5>", 1)):
            self.canvas.bind(seq, lambda e, d=d: self._scroll_widget(self.canvas, e, d))
        self._bind_wheel_globally()
        # 主流程画布本身也是流动星场：空状态/步骤之间的留白会看到星云在动
        self.center_flow = CosmicFlow(self.canvas, top="#060211", bottom="#1C0D3A",
                                      base=True, stars=60, glows=3, tag="center_flow",
                                      fps=20, seed=31902)
        self.render_steps()

    # ------------------------------------------------------------ 滚轮
    def _bind_wheel_globally(self):
        """鼠标停在任意子控件（含行 Label）上也能滚动对应的画布。"""
        if getattr(self, "_wheel_bound", False):
            return
        self._wheel_bound = True
        self.bind_all("<MouseWheel>", lambda e: self._scroll_at(e.x_root, e.y_root, e.delta))
        self.bind_all("<Button-4>", lambda e: self._scroll_at(e.x_root, e.y_root, 1))
        self.bind_all("<Button-5>", lambda e: self._scroll_at(e.x_root, e.y_root, -1))

    def _wheel_units(self, delta) -> int:
        """滚轮步数。兼容高精度滚轮/触控板：delta 常为 ±40/±60，按 120 取整会变成 0 → 完全不动。"""
        d = int(delta or 0)
        if d == 0:
            return 0
        n = max(1, int(abs(d) / 120 + 0.5)) if abs(d) >= 120 else 1
        # 一格滚轮滚动 4 个单位（原来是 3，用户反馈偏迟钝）
        return -n * 4 if d > 0 else n * 4

    def _ambient_flows(self):
        """当前在跑的背景动画层（顶栏星云 / 主画布星场）。"""
        out = []
        for name in ("top_flow", "center_flow", "aurora"):
            flow = getattr(self, name, None)
            if flow is not None and hasattr(flow, "pause"):
                out.append(flow)
        return out

    def _ambient_pause(self):
        for flow in self._ambient_flows():
            flow.pause()

    def _ambient_resume(self):
        for flow in self._ambient_flows():
            flow.resume()

    def _on_any_scroll(self, busy):
        """任意页面滚动的忙闲通知（smooth_scroll 全局钩子）。"""
        if busy:
            self._ambient_pause()
        else:
            self._ambient_resume()

    def _smoother(self):
        """滚动缓动器：全窗口共用一个实例，字幕/日志/列表不会各排一条节拍。"""
        sm = getattr(self, "_smooth", None)
        if sm is None:
            sm = smooth_scroll.scroller_for(self, on_busy=self._ambient_pause,
                                            on_idle=self._ambient_resume)
            self._smooth = sm
        return sm

    def _wheel_text(self, text, event, linux_dir=0):
        """只读 Text（state=disabled）也响应滚轮，同样走单帧节流。"""
        delta = getattr(event, "delta", 0) or 0
        if linux_dir:
            delta = linux_dir * 120
        units = self._wheel_units(delta) or -1
        if self._smoother().scroll(text, units):
            return "break"
        try:
            text.yview_scroll(units, "units")
        except Exception:
            pass
        return "break"

    def _scroll_widget(self, canvas, event, linux_dir=0):
        delta = getattr(event, "delta", 0) or 0
        if linux_dir:
            delta = linux_dir * 120
        units = self._wheel_units(delta) or -1
        if self._smoother().scroll(canvas, units):
            return "break"
        try:
            canvas.yview_scroll(units, "units")
        except Exception:
            pass
        return "break"

    def _inside(self, widget, target):
        while widget is not None:
            if widget == target:
                return True
            widget = getattr(widget, "master", None)
        return False

    def _scroll_at(self, x_root, y_root, delta):
        """鼠标停在哪就滚鼠标下面最近的可滚容器（Canvas），Text/列表/表格交给它们自己。

        以前只认 cmd_canvas / canvas 两个画布，鼠标停在它们的子控件上或其它页面上就完全不动；
        现在沿父链一路往上找，任何 Canvas 都能被滚轮带动。
        """
        try:
            w = self.winfo_containing(x_root, y_root)
        except Exception:
            return
        if w is None:
            return
        # 只处理本窗口内的控件；其它 Toplevel（如工作台 / 选品页）有自己的滚动逻辑，
        # 两边 bind_all 抢同一个事件会互相滚、把画面滚丢。判断不了就放行。
        if isinstance(w, (tk.Text, tk.Listbox, ttk.Treeview, ttk.Combobox, tk.Spinbox)):
            return
        units = self._wheel_units(delta)
        if not units:
            return
        cur = w
        for _ in range(14):
            if cur is None:
                break
            if isinstance(cur, tk.Canvas):
                try:
                    sr = str(cur.cget("scrollregion") or "").strip()
                except Exception:
                    sr = ""
                # 只在明确设了滚动范围的画布上滚，避免把装饰/动画画布滚出视口变白屏
                if sr:
                    if self._smoother().scroll(cur, units):
                        return
                    try:
                        cur.yview_scroll(units, "units")
                    except Exception:
                        pass
                    return
            cur = getattr(cur, "master", None)

    def render_steps(self, with_props: bool = True):
        C = theme.C
        for w in self.steps_frame.winfo_children():
            w.destroy()

        draft = bool(getattr(self, "draft_mode", False) and getattr(self, "draft_steps", []))
        steps = self.draft_steps if draft else self.wf.steps
        if draft:
            bar = tk.Frame(self.steps_frame, bg=C["panel2"],
                           highlightbackground=C["warn"], highlightthickness=1)
            bar.pack(fill="x", pady=(0, 6))
            tk.Label(bar, text=f"草案区 · 共 {len(steps)} 步 · 还没载入正式流程",
                     bg=C["panel2"], fg=C["warn"], font=(self.th["family"], 9, "bold")).pack(
                anchor="w", padx=10, pady=(6, 0))
            tk.Label(bar, text="确认后才会变成正式节点；也可以直接改参数再确认",
                     bg=C["panel2"], fg=C["sub"], font=(self.th["family"], 8)).pack(anchor="w", padx=10)
            row = tk.Frame(bar, bg=C["panel2"])
            row.pack(fill="x", padx=8, pady=(4, 8))
            self._btn(row, "确认并载入画布", self.confirm_draft, kind="ai", small=True).pack(side="left")
            self._btn(row, "放弃草案", self.discard_draft, kind="ghost", small=True).pack(side="left", padx=6)

        if not steps:
            empty = tk.Frame(self.steps_frame, bg=C["panel"], highlightbackground=C["line"],
                             highlightthickness=1)
            empty.pack(fill="x", pady=4)
            tk.Label(empty, text="流程还是空的", bg=C["panel"], fg=C["text"],
                     font=(self.th["family"], 12, "bold")).pack(pady=(26, 2))
            tk.Label(empty, text="双击左侧指令，或按 Ctrl+Shift+P 打开指令面板", bg=C["panel"],
                     fg=C["sub"], font=(self.th["family"], 9)).pack(pady=(0, 24))

        for i, step in enumerate(steps):
            sel = step.id == self.sel_id and not draft
            recover = (not draft) and step.id == getattr(self, "recovery_step_id", None)
            card = tk.Frame(self.steps_frame, bg=C["panel"],
                            highlightbackground=(C["err"] if recover else
                                                 (C["warn"] if draft else
                                                  (C["accent"] if sel else C["line"]))),
                            highlightthickness=(2 if recover else 1), cursor="hand2")
            card.pack(fill="x", pady=2)

            line = tk.Frame(card, bg=C["panel"])
            line.pack(fill="x")
            num = tk.Label(line, text=str(i + 1), bg=C["panel"], fg=C["sub"], width=3,
                           font=(self.th["family"], 9))
            num.pack(side="left", padx=(10, 0), pady=(10, 0))
            iconbox = tk.Label(line, text=icon_of(OP_MAP.get(step.type, {})), bg=C["panel2"],
                               fg=C["text"], width=2, font=(self.th["family"], 11))
            iconbox.pack(side="left", pady=(8, 0), ipady=3)

            body = tk.Frame(line, bg=C["panel"])
            body.pack(side="left", fill="x", expand=True, padx=10, pady=(8, 0))
            tk.Label(body, text=step.display(), bg=C["panel"], fg=C["text"], anchor="w",
                     font=(self.th["family"], 10, "bold")).pack(anchor="w")
            desc = step.summary() or OP_MAP.get(step.type, {}).get("desc", "")
            if desc:
                tk.Label(body, text=desc, bg=C["panel"], fg=C["sub"], anchor="w",
                         justify="left", wraplength=520,
                         font=(self.th["family"], 8)).pack(anchor="w")

            tools = tk.Frame(line, bg=C["panel"])
            tools.pack(side="right", padx=8, pady=(8, 0))
            if draft:
                tk.Label(tools, text="草案", bg=C["panel2"], fg=C["warn"],
                         font=(self.th["family"], 7, "bold")).pack(padx=6)
            elif recover:
                tk.Label(tools, text="⚠ 待处理", bg=C["danger_bg"], fg=C["danger_fg"],
                         font=(self.th["family"], 7, "bold")).pack(padx=6)
            else:
                for label, cmd in (("↑", lambda s=step: self.move_step(s, -1)),
                                   ("↓", lambda s=step: self.move_step(s, 1)),
                                   ("✕", lambda s=step: self.del_step(s))):
                    tk.Button(tools, text=label, command=cmd, bg=C["panel"], fg=C["sub"], relief="flat",
                              bd=0, width=2, cursor="hand2", font=(self.th["family"], 8),
                              activebackground=C["panel2"], activeforeground=C["text"]).pack(side="left")
                if not step.enabled:
                    tk.Label(tools, text="已禁用", bg=C["panel"], fg=C["warn"],
                             font=(self.th["family"], 9)).pack(side="left", padx=4)

            tk.Frame(self.steps_frame, bg=C["line"], width=1, height=6).pack(anchor="w", padx=(100, 0))

            if not draft:
                for w in (card, num, iconbox, body):
                    w.bind("<Button-1>", lambda e, s=step: self.select_step(s.id))
                if OP_MAP.get(step.type, {}).get("dialog"):
                    for w in (card, num, iconbox, body):
                        w.bind("<Double-Button-1>",
                               lambda e, s=step: self._open_xiaoying_dialog(s))

        add = tk.Frame(self.steps_frame, bg=C["bg"], cursor="hand2")
        add.pack(fill="x", pady=8)
        hint = tk.Label(add, text="＋  点击添加指令（Ctrl+Shift+P），或从左侧指令区双击", bg=C["bg"],
                        fg=C["sub"], font=(self.th["family"], 9), cursor="hand2")
        hint.pack(anchor="w", padx=14)
        for w in (add, hint):
            w.bind("<Button-1>", lambda e: self.quick_add())
        self._bind_wheel_globally()
        if with_props:
            self.render_props()

    def select_step(self, sid):
        self.sel_id = sid
        self.render_steps()
        try:
            self.bottom_nb.select(self.props_tab)
        except Exception:
            pass

    def add_step(self, op_type, params=None):
        op = OP_MAP.get(op_type)
        if not op:
            return
        if op.get("dialog") and params is None:
            self._open_xiaoying_dialog(None, create_type=op_type)
            return
        p = dict(params or {})
        for f in op.get("fields", []):
            p.setdefault(f["key"], f.get("default", ""))
        step = Step(type=op_type, name=op["name"], params=p)
        if op_type == "yingdao_run" and p.get("block"):
            try:
                from .yingdao_lib import get_block
                b = get_block(str(p["block"]))
                if b:
                    step.name = b.get("name") or step.name
            except Exception:
                pass
        self.wf.steps.append(step)
        self.sel_id = step.id
        self.render_steps()
        # 双击加入指令后，自动把底部标签切到「流程参数」，无需再手动点
        try:
            self.bottom_nb.select(self.props_tab)
        except Exception:
            pass
        self.log(f"已添加：{op['name']}")

    def _open_xiaoying_dialog(self, step=None, create_type: str = "xiaoying_ai"):
        """【小莹 - 自定义 AI 操作屏幕】配置弹窗：指令 / 步数 / 变量 / 单步调试。"""
        C = theme.C
        op = OP_MAP.get(create_type or "xiaoying_ai", {})
        defaults = {f["key"]: f.get("default", "") for f in op.get("fields", [])}
        src = dict(step.params) if step is not None else defaults
        caps_text = "引擎：pyautogui 就绪"
        try:
            from .rpa_engine import HybridDesktopEngine
            c = HybridDesktopEngine().capabilities()
            caps_text = ("引擎：UIA " + ("就绪" if c.get("uia") else "缺失") +
                         " · 本地 OCR " + ("就绪" if c.get("rapidocr") else "缺失") +
                         " · pyautogui 就绪")
        except Exception:
            pass

        win = tk.Toplevel(self)
        win.title("小莹 - 自定义 AI 操作屏幕")
        win.configure(bg=C["bg"])
        win.geometry("660x500")
        self.update_idletasks()
        px, py = self.winfo_rootx(), self.winfo_rooty()
        pw, ph = self.winfo_width(), self.winfo_height()
        x = px + max(0, (pw - 660) // 2)
        y = py + max(0, (ph - 500) // 3)
        win.geometry("660x500+%d+%d" % (x, y))
        win.transient(self)
        win.grab_set()

        head = tk.Frame(win, bg=C["bg"])
        head.pack(fill="x", padx=16, pady=(14, 2))
        tk.Label(head, text="小莹 - 自定义 AI 操作屏幕", bg=C["bg"], fg=C["text"],
                 font=(self.th["family"], 12, "bold")).pack(anchor="w")
        tk.Label(head, text="说清要做什么，小莹会边想边操作；思考过程实时写进运行日志。",
                 bg=C["bg"], fg=C["sub"], font=(self.th["family"], 8)).pack(anchor="w", pady=(2, 0))

        body = tk.Frame(win, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=16, pady=8)

        tk.Label(body, text="指令输入", bg=C["bg"], fg=C["sub"],
                 font=(self.th["family"], 8)).pack(anchor="w")
        txt = tk.Text(body, height=7, bg=C["panel"], fg=C["text"], relief="flat", wrap="word",
                      insertbackground=C["text"], font=(self.th["family"], 9), padx=8, pady=6,
                      highlightbackground=C["line"], highlightthickness=1)
        txt.insert("1.0", str(src.get("instruction") or ""))
        txt.pack(fill="x", pady=(2, 8))

        row = tk.Frame(body, bg=C["bg"])
        row.pack(fill="x", pady=(0, 6))
        left = tk.Frame(row, bg=C["bg"])
        left.pack(side="left", fill="x", expand=True)
        tk.Label(left, text="最大执行步数", bg=C["bg"], fg=C["sub"],
                 font=(self.th["family"], 8)).pack(anchor="w")
        step_var = tk.StringVar(value=str(src.get("max_steps") or "10"))
        tk.Entry(left, textvariable=step_var, bg=C["panel"], fg=C["text"], relief="flat",
                 insertbackground=C["text"], font=(self.th["family"], 9), width=10).pack(
            anchor="w", ipady=4, pady=(2, 0))

        right = tk.Frame(row, bg=C["bg"])
        right.pack(side="left", fill="x", expand=True, padx=(18, 0))
        tk.Label(right, text="结果保存至（变量名）", bg=C["bg"], fg=C["sub"],
                 font=(self.th["family"], 8)).pack(anchor="w")
        var_var = tk.StringVar(value=str(src.get("save_to") or "extracted_data"))
        tk.Entry(right, textvariable=var_var, bg=C["panel"], fg=C["text"], relief="flat",
                 insertbackground=C["text"], font=(self.th["family"], 9)).pack(
            fill="x", ipady=4, pady=(2, 0))

        tk.Label(body, text="后续步骤用 {{变量名}} 引用结果，例如 {{extracted_data}}；"
                            "敏感动作（支付/提交/删除）会停下来等你确认。",
                 bg=C["bg"], fg=C["sub"], font=(self.th["family"], 8)).pack(anchor="w")
        tk.Label(body, text=caps_text, bg=C["bg"], fg=C["ok"],
                 font=(self.th["family"], 8)).pack(anchor="w", pady=(2, 0))
        if not getattr(self.llm, "ready", False):
            tk.Label(body, text="未配置大模型 API Key：暂只支持「点击 XXX」单步指令（config.json → llm.api_key）。",
                     bg=C["bg"], fg=C["warn"], font=(self.th["family"], 8),
                     wraplength=600, justify="left").pack(anchor="w", pady=(2, 0))
        tk.Label(body, text="支持动作：click 点击 · input 输入 · hotkey 快捷键 · scroll 滚动 · "
                            "done 完成（结果写入变量）",
                 bg=C["bg"], fg=C["sub"], font=(self.th["family"], 8)).pack(anchor="w", pady=(6, 0))
        tk.Label(body, text="坐标口径：x / y 为 0-1000 归一化；优先按屏幕文字点击，"
                            "文字找不到才用坐标兜底。",
                 bg=C["bg"], fg=C["sub"], font=(self.th["family"], 8)).pack(anchor="w", pady=(2, 0))
        status = tk.Label(body, text="", bg=C["bg"], fg=C["err"],
                          font=(self.th["family"], 8), wraplength=600, justify="left")
        status.pack(anchor="w", pady=(4, 0))

        def collect():
            instruction = txt.get("1.0", "end").strip()
            if not instruction:
                status.configure(text="请先写指令，例如「关闭当前弹窗」")
                return None
            try:
                n = int(float(step_var.get().strip()))
            except Exception:
                status.configure(text="最大执行步数要是 1-50 的整数")
                return None
            if not (1 <= n <= 50):
                status.configure(text="最大执行步数要在 1-50 之间")
                return None
            var = var_var.get().strip() or "extracted_data"
            if not re.fullmatch(r"[A-Za-z_\u4e00-\u9fa5][\w\u4e00-\u9fa5]*", var):
                status.configure(text="变量名只能用中英文、数字、下划线，且不能以数字开头")
                return None
            status.configure(text="")
            return {"instruction": instruction, "max_steps": str(n), "save_to": var}

        def do_run():
            p = collect()
            if not p:
                return
            status.configure(text="单步调试已开始，思考过程在下方运行日志里", fg=C["warn"])
            self._run_single_step({"type": "xiaoying_ai", "params": p,
                                   "name": "小莹 - 自定义 AI 操作屏幕（单步调试）"},
                                  "单步调试")

        def do_ok():
            p = collect()
            if not p:
                return
            if step is not None:
                step.params.update(p)
                self.sel_id = step.id
                self.render_steps()
                self.log("已更新「小莹 - 自定义 AI 操作屏幕」配置", "ai")
            else:
                new = Step(type="xiaoying_ai", name=op.get("name") or "小莹 - 自定义 AI 操作屏幕",
                           params=p)
                self.wf.steps.append(new)
                self.sel_id = new.id
                self.render_steps()
                self.log("已添加「小莹 - 自定义 AI 操作屏幕」", "ai")
            win.destroy()

        foot = tk.Frame(win, bg=C["bg"])
        foot.pack(fill="x", padx=16, pady=(4, 14))
        self._btn(foot, "运行指令（单步调试）", do_run, kind="ai").pack(side="left")
        self._btn(foot, "确定", do_ok, kind="primary").pack(side="right")
        self._btn(foot, "取消", win.destroy, kind="ghost").pack(side="right", padx=8)

    def del_step(self, step):
        self.wf.steps = [s for s in self.wf.steps if s.id != step.id]
        if self.sel_id == step.id:
            self.sel_id = None
        self.render_steps()

    def move_step(self, step, delta):
        idx = self.wf.steps.index(step)
        j = idx + delta
        if 0 <= j < len(self.wf.steps):
            self.wf.steps[idx], self.wf.steps[j] = self.wf.steps[j], self.wf.steps[idx]
            self.render_steps()

    def quick_add(self):
        C = theme.C
        win = tk.Toplevel(self)
        win.title("添加指令")
        win.configure(bg=C["bg"])
        win.geometry("540x580")
        win.transient(self)
        win.grab_set()
        var = tk.StringVar()
        tk.Entry(win, textvariable=var, bg=C["panel2"], fg=C["text"], relief="flat",
                 insertbackground=C["text"], font=(self.th["family"], 10)).pack(
            fill="x", padx=12, pady=10, ipady=6)
        lb = tk.Listbox(win, bg=C["panel"], fg=C["text"], relief="flat", font=(self.th["family"], 9),
                        selectbackground=C["accent"], highlightthickness=0)
        lb.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        shown = []

        def refill(*_a):
            lb.delete(0, "end")
            shown.clear()
            kw = var.get().strip().lower()
            for o in OPS:
                if kw and kw not in o["name"].lower() and kw not in o["category"].lower():
                    continue
                shown.append(o)
                lb.insert("end", f"  {o['icon']}  {o['name']}      · {o['category']}")

        _add_job = {"id": None}
        def _schedule_refill(*_a):
            if _add_job["id"] is not None:
                try:
                    win.after_cancel(_add_job["id"])
                except Exception:
                    pass
            _add_job["id"] = win.after(150, refill)

        var.trace_add("write", _schedule_refill)
        refill()

        def pick(*_a):
            sel = lb.curselection()
            if not sel:
                return
            self.add_step(shown[sel[0]]["type"])
            win.destroy()

        lb.bind("<Double-Button-1>", pick)
        lb.bind("<Return>", pick)
        tk.Label(win, text="双击或回车添加 · Esc 关闭", bg=C["bg"], fg=C["sub"],
                 font=(self.th["family"], 8)).pack(pady=(0, 10))
        var.set("")
        lb.focus_set()
        win.bind("<Escape>", lambda e: win.destroy())

    # ------------------------------------------------------------ 底部面板
    def _build_bottom(self):
        C = theme.C
        self.bottom_nb = ttk.Notebook(self.bottom)
        self.bottom_nb.pack(fill="both", expand=True, padx=8, pady=(2, 4))

        logf = tk.Frame(self.bottom_nb, bg=C["panel"])
        self.bottom_nb.add(logf, text="运行日志")
        self.log_text = tk.Text(logf, bg=C["log_bg"], fg=C["log_fg"], relief="flat",
                                font=("Consolas", 8) if sys.platform == "win32" else ("DejaVu Sans Mono", 8),
                                padx=10, pady=6, wrap="word", insertbackground=C["text"])
        lsb = ttk.Scrollbar(logf, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=lsb.set, state="disabled")
        smooth_scroll.bind_scrollbar(self.log_text, lsb,
                                     on_busy=self._ambient_pause, on_idle=self._ambient_resume)
        self.log_text.pack(side="left", fill="both", expand=True)
        lsb.pack(side="right", fill="y")
        for tag, color in (("info", C["log_fg"]), ("ok", C["ok"]), ("warn", C["warn"]),
                           ("error", C["err"]), ("ai", C["ai"]), ("sub", C["sub"])):
            self.log_text.tag_configure(tag, foreground=color)
        # 只读 Text（state=disabled）不会响应滚轮，必须自己接管
        for seq, d in (("<MouseWheel>", 0), ("<Button-4>", -1), ("<Button-5>", 1)):
            self.log_text.bind(seq, lambda e, dd=d: self._wheel_text(self.log_text, e, dd))
        tk.Button(logf, text="清空日志", command=self._clear_log, bg=C["panel2"], fg=C["sub"],
                  relief="flat", bd=0, font=(self.th["family"], 7), cursor="hand2").place(
            relx=1.0, rely=0.0, anchor="ne", x=-16, y=5)

        dataf = tk.Frame(self.bottom_nb, bg=C["panel"])
        self.bottom_nb.add(dataf, text="数据表格")
        self.data_tree = ttk.Treeview(dataf, show="headings", height=5)
        self.data_tree.pack(fill="both", expand=True, padx=8, pady=6)
        tk.Button(dataf, text="导出 CSV", command=self.export_data, bg=C["panel2"], fg=C["sub"],
                  relief="flat", bd=0, font=(self.th["family"], 7), cursor="hand2").place(
            relx=1.0, rely=1.0, anchor="se", x=-14, y=-8)

        errf = tk.Frame(self.bottom_nb, bg=C["panel"])
        self.bottom_nb.add(errf, text="错误列表")
        self.err_tree = ttk.Treeview(errf, columns=("t", "step", "msg"), show="headings", height=5)
        for c, w, t in (("t", 80, "时间"), ("step", 150, "步骤"), ("msg", 660, "错误信息")):
            self.err_tree.heading(c, text=t)
            self.err_tree.column(c, width=w, anchor="w")
        self.err_tree.pack(fill="both", expand=True, padx=8, pady=6)

        propsf = tk.Frame(self.bottom_nb, bg=C["panel"])
        self.props_tab = propsf
        self.bottom_nb.add(propsf, text="流程参数")
        self.props = tk.Frame(propsf, bg=C["panel"])
        self.props.pack(fill="both", expand=True, padx=12, pady=6)
        self._build_props_placeholder()

        elsf = tk.Frame(self.bottom_nb, bg=C["panel"])
        self.bottom_nb.add(elsf, text="元素库")
        top = tk.Frame(elsf, bg=C["panel"])
        top.pack(fill="x", padx=10, pady=(5, 2))
        self.elem_hint = tk.Label(top, text="元素库 · 拖拽框选控件，自动读取 UIA 选择器",
                                  bg=C["panel"], fg=C["sub"], font=(self.th["family"], 8))
        self.elem_hint.pack(side="left")
        tk.Button(top, text="网页拾取", command=self.pick_web_element, bg=C["accent2"], fg="#ffffff",
                  relief="flat", bd=0, font=(self.th["family"], 8, "bold"), cursor="hand2",
                  padx=9).pack(side="right", padx=5)
        tk.Button(top, text="可视化拾取", command=self.pick_element, bg=C["accent"], fg="#ffffff",
                  relief="flat", bd=0, font=(self.th["family"], 8, "bold"), cursor="hand2",
                  padx=9).pack(side="right")
        tk.Button(top, text="刷新", command=self._refresh_elements, bg=C["panel2"], fg=C["text"],
                  relief="flat", bd=0, font=(self.th["family"], 8), cursor="hand2").pack(side="right", padx=5)
        tk.Button(top, text="删除", command=self.delete_element, bg=C["panel2"], fg=C["sub"],
                  relief="flat", bd=0, font=(self.th["family"], 8), cursor="hand2").pack(side="right")
        tk.Button(top, text="测试/自愈", command=self.test_element, bg=C["panel2"], fg=C["text"],
                  relief="flat", bd=0, font=(self.th["family"], 8), cursor="hand2").pack(side="right", padx=5)
        tk.Button(top, text="选择器仓库", command=self.open_selector_center, bg=C["panel2"], fg=C["text"],
                  relief="flat", bd=0, font=(self.th["family"], 8), cursor="hand2").pack(side="right", padx=5)
        tk.Button(top, text="插入输入", command=lambda: self.insert_element_step("input"),
                  bg=C["panel2"], fg=C["text"], relief="flat", bd=0,
                  font=(self.th["family"], 8), cursor="hand2", padx=6).pack(side="right", padx=5)
        tk.Button(top, text="插入点击", command=lambda: self.insert_element_step("click"),
                  bg=C["accent2"], fg="#ffffff", relief="flat", bd=0,
                  font=(self.th["family"], 8, "bold"), cursor="hand2", padx=7).pack(side="right")

        body = tk.Frame(elsf, bg=C["panel"])
        body.pack(fill="both", expand=True, padx=10, pady=(0, 7))
        self.elem_tree = ttk.Treeview(body, columns=("name", "src", "health", "where"), show="headings", height=3)
        for c, w, t in (("name", 270, "元素名称"), ("src", 60, "定位"), ("health", 90, "自愈状态"),
                        ("where", 380, "窗口 / 坐标")):
            self.elem_tree.heading(c, text=t)
            self.elem_tree.column(c, width=w, anchor="w")
        self.elem_tree.pack(fill="both", expand=True)
        self.elem_tree.bind("<Double-1>", lambda e: self.insert_element_step("click"))
        self.elem_store = ep.ElementStore()
        self._refresh_elements()

        imgf = tk.Frame(self.bottom_nb, bg=C["panel"])
        self.bottom_nb.add(imgf, text="图像库")
        itop = tk.Frame(imgf, bg=C["panel"])
        itop.pack(fill="x", padx=10, pady=5)
        tk.Label(itop, text="「点击图像 / 图像匹配」可用的模板图（assets 与 runtime 下的 png/jpg）",
                 bg=C["panel"], fg=C["sub"], font=(self.th["family"], 8)).pack(side="left")
        tk.Button(itop, text="刷新", command=self._refresh_images, bg=C["panel2"], fg=C["text"],
                  relief="flat", bd=0, font=(self.th["family"], 8), cursor="hand2").pack(side="right")
        ibody = tk.Frame(imgf, bg=C["panel"])
        ibody.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.img_list = tk.Listbox(ibody, width=30, bg=C["panel2"], fg=C["text"], relief="flat",
                                   font=(self.th["family"], 8), highlightthickness=0)
        self.img_list.pack(side="left", fill="y")
        self.img_list.bind("<<ListboxSelect>>", self._preview_image)
        self.img_prev = tk.Label(ibody, text="选中左侧图片查看预览", bg=C["panel2"], fg=C["sub"],
                                 font=(self.th["family"], 8))
        self.img_prev.pack(side="left", fill="both", expand=True, padx=(10, 0))
        self._img_paths = {}
        self._refresh_images()

        ocf = tk.Frame(self.bottom_nb, bg=C["panel"])
        self.bottom_nb.add(ocf, text="OpenCore 调度")
        row = tk.Frame(ocf, bg=C["panel"])
        row.pack(fill="x", padx=10, pady=5)
        self.oc_state = tk.Label(row, text="调度未启动", bg=C["panel"], fg=C["sub"],
                                 font=(self.th["family"], 8))
        self.oc_state.pack(side="left")
        self._btn(row, "刷新", self.oc_refresh, kind="ghost", small=True).pack(side="right", padx=3)
        self._btn(row, "打开调度中心", self.open_scheduler, kind="primary", small=True).pack(side="right", padx=3)
        self._btn(row, "入队当前流程", self.oc_enqueue, small=True).pack(side="right", padx=3)
        self._btn(row, "启动调度+API", self.oc_start, small=True).pack(side="right", padx=3)
        self.jobs = ttk.Treeview(ocf, columns=("time", "name", "state"), show="headings", height=3)
        for c, w, t in (("time", 90, "时间"), ("name", 360, "作业"), ("state", 90, "状态")):
            self.jobs.heading(c, text=t)
            self.jobs.column(c, width=w, anchor="w")
        self.jobs.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        dbf = tk.Frame(self.bottom_nb, bg=C["panel"])
        self.bottom_nb.add(dbf, text="调试 / 历史")
        drow = tk.Frame(dbf, bg=C["panel"])
        drow.pack(fill="x", padx=10, pady=5)
        self.debug_state = tk.Label(drow, text="断点调试未启动 · 运行历史持久化在 runtime/run_history.db",
                                    bg=C["panel"], fg=C["sub"], font=(self.th["family"], 8))
        self.debug_state.pack(side="left")
        self._btn(drow, "打开调试中心", self.open_debug_center, kind="primary", small=True).pack(side="right", padx=3)
        self._btn(drow, "从上次失败续跑", self.resume_last_failed, kind="ghost", small=True).pack(side="right", padx=3)
        self._btn(drow, "调试运行", lambda: self.act_run(debug=True), small=True).pack(side="right", padx=3)
        self._btn(drow, "暂停", self.debug_pause, kind="ghost", small=True).pack(side="right", padx=3)
        self._btn(drow, "单步", self.debug_step, kind="ghost", small=True).pack(side="right", padx=3)
        self._btn(drow, "继续", self.debug_resume, kind="ghost", small=True).pack(side="right", padx=3)
        self._btn(drow, "停止", self.debug_stop, kind="ghost", small=True).pack(side="right", padx=3)
        self.hist_preview = ttk.Treeview(dbf, columns=("time", "name", "status", "next"),
                                         show="headings", height=3)
        for c, w, t in (("time", 150, "时间"), ("name", 430, "流程"),
                        ("status", 90, "状态"), ("next", 100, "下一步/失败步")):
            self.hist_preview.heading(c, text=t)
            self.hist_preview.column(c, width=w, anchor="w" if c == "name" else "center")
        self.hist_preview.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.hist_preview.bind("<Double-1>", lambda e: self.resume_selected_history())
        self._refresh_history()

        self.bottom_nb.select(0)

    def _clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _build_props_placeholder(self):
        C = theme.C
        for w in self.props.winfo_children():
            w.destroy()
        tk.Label(self.props, text="选中流程中的某一步，这里编辑它的参数", bg=C["panel"], fg=C["sub"],
                 font=(self.th["family"], 9)).pack(anchor="w", pady=8)

    def render_props(self):
        C = theme.C
        step = next((s for s in self.wf.steps if s.id == self.sel_id), None)
        for w in self.props.winfo_children():
            w.destroy()
        if not step:
            self._build_props_placeholder()
            return
        op = OP_MAP.get(step.type, {})
        if step.type == "yingdao_run":
            try:
                from .yingdao_lib import get_block
                blk = get_block(str(step.params.get("block") or ""))
                if blk:
                    dyn = [{"key": "block", "label": "指令ID", "type": "text",
                            "default": blk["id"]}]
                    for pi in (blk.get("inputs") or []):
                        t = str(pi.get("type") or "str").lower()
                        ftype = "bool" if t == "bool" else ("textarea" if t.startswith(("list", "dict")) or t == "any" else "text")
                        lb = f"{pi.get('name')}（{pi.get('type') or 'any'}{'，必填' if pi.get('required') else ''}）"
                        dyn.append({"key": pi.get("name"), "label": lb, "type": ftype, "default": ""})
                    op = dict(op)
                    op["fields"] = dyn
                    op["desc"] = blk.get("name", "") + " · " + str(blk.get("desc") or "")
            except Exception:
                pass
        head = tk.Frame(self.props, bg=C["panel"])
        head.pack(fill="x")
        tk.Label(head, text=f"{icon_of(op)}  {step.display()}", bg=C["panel"], fg=C["text"],
                 font=(self.th["family"], 10, "bold")).pack(side="left")
        tk.Label(head, text=f"   {op.get('category','')} · {op.get('desc','')}", bg=C["panel"],
                 fg=C["sub"], font=(self.th["family"], 8)).pack(side="left")
        enabled = tk.BooleanVar(value=step.enabled)

        def toggle():
            step.enabled = enabled.get()
            self.render_steps(with_props=False)

        tk.Checkbutton(head, text="启用", variable=enabled, command=toggle, bg=C["panel"], fg=C["sub"],
                       selectcolor=C["panel2"], activebackground=C["panel"], bd=0,
                       font=(self.th["family"], 8)).pack(side="right")

        grid = tk.Frame(self.props, bg=C["panel"])
        grid.pack(fill="x", pady=6)
        fields = op.get("fields", [])
        if op.get("dialog"):
            bar = tk.Frame(self.props, bg=C["panel"])
            bar.pack(fill="x", pady=(4, 0))
            self._btn(bar, "打开配置弹窗（指令 / 步数 / 变量）",
                      lambda: self._open_xiaoying_dialog(step), kind="ai", small=True).pack(anchor="w")
        if not fields:
            tk.Label(grid, text="该指令无需参数", bg=C["panel"], fg=C["sub"],
                     font=(self.th["family"], 8)).pack(anchor="w")
            return
        cols = 2
        row_idx = 0
        col_idx = 0
        for f in fields:
            if f.get("type") == "textarea":
                cell = tk.Frame(grid, bg=C["panel"])
                cell.grid(row=row_idx, column=0, columnspan=cols, sticky="we", padx=(0, 8), pady=3)
                tk.Label(cell, text=f["label"], bg=C["panel"], fg=C["sub"],
                         font=(self.th["family"], 8)).pack(anchor="w")
                txt = tk.Text(cell, height=4, bg=C["panel2"], fg=C["text"], relief="flat",
                              wrap="word", insertbackground=C["text"], font=(self.th["family"], 8),
                              padx=6, pady=4)
                txt.insert("1.0", str(step.params.get(f["key"], f.get("default", ""))))
                txt.pack(fill="x")

                def on_text(_e=None, key=f["key"], widget=txt):
                    step.params[key] = widget.get("1.0", "end").strip()
                    self.render_steps(with_props=False)

                txt.bind("<KeyRelease>", on_text)
                row_idx += 1
                col_idx = 0
                continue

            cell = tk.Frame(grid, bg=C["panel"])
            cell.grid(row=row_idx, column=col_idx, sticky="we", padx=(0, 18), pady=3)
            tk.Label(cell, text=f["label"], bg=C["panel"], fg=C["sub"],
                     font=(self.th["family"], 8)).pack(anchor="w")
            var = tk.StringVar(value=str(step.params.get(f["key"], f.get("default", ""))))

            def on_change(*_a, key=f["key"], var=var, ftype=f.get("type")):
                v = var.get()
                step.params[key] = (v.lower() in ("1", "true", "是")) if ftype == "bool" else v
                self.render_steps(with_props=False)

            if f.get("type") == "bool":
                tk.Checkbutton(cell, variable=var, onvalue="True", offvalue="False", command=on_change,
                               bg=C["panel"], activebackground=C["panel"], selectcolor=C["panel2"],
                               bd=0, font=(self.th["family"], 8)).pack(anchor="w")
            elif f.get("type") == "select":
                cbx = ttk.Combobox(cell, values=f.get("options", []), textvariable=var, width=24,
                                   state="readonly")
                cbx.pack(fill="x")
                cbx.bind("<<ComboboxSelected>>", on_change)
            else:
                ent = tk.Entry(cell, textvariable=var, bg=C["panel2"], fg=C["text"], relief="flat",
                               insertbackground=C["text"], font=(self.th["family"], 8))
                ent.pack(fill="x", ipady=3)
                ent.bind("<KeyRelease>", on_change)

            col_idx += 1
            if col_idx >= cols:
                col_idx = 0
                row_idx += 1
        for c in range(cols):
            grid.columnconfigure(c, weight=1)

    # ------------------------------------------------------------ 右侧 AI 助手
    def _build_right(self):
        C = theme.C
        head = tk.Frame(self.right, bg=C["panel"])
        head.pack(fill="x", padx=12, pady=(10, 2))
        tk.Label(head, text="AI 助手", bg=C["panel"], fg=C["text"],
                 font=(self.th["family"], 11, "bold")).pack(side="left")
        self.agent_state = tk.Label(head, text="● 在线", bg=C["panel"], fg=C["ok"],
                                    font=(self.th["family"], 8))
        self.agent_state.pack(side="left", padx=8)
        tk.Label(head, text="⋯", bg=C["panel"], fg=C["sub"],
                 font=(self.th["family"], 11)).pack(side="right")

        self.ai_stack = tk.Frame(self.right, bg=C["panel"])
        self.ai_stack.pack(fill="both", expand=True)

        self.ai_empty = tk.Frame(self.ai_stack, bg=C["panel"])
        self.ai_empty.place(relwidth=1, relheight=1)
        tk.Frame(self.ai_empty, bg=C["panel"], height=14).pack()
        tk.Label(self.ai_empty, text="聊天，用 AI 搭建自动化流程", bg=C["panel"], fg=C["text"],
                 font=(self.th["family"], 12, "bold")).pack()
        tk.Label(self.ai_empty, text="说清要做什么，小莹会拆成可执行的步骤", bg=C["panel"], fg=C["sub"],
                 font=(self.th["family"], 8)).pack(pady=(2, 8))
        tk.Label(self.ai_empty, text="从以下开始", bg=C["panel"], fg=C["sub"],
                 font=(self.th["family"], 8)).pack(anchor="w", padx=18)

        for title, sub, color, action in (
            ("Excel 随机数分析", "读表 → 打点 → 写回", C["ok"], lambda: self.quick_start("excel")),
            ("网页数据采集", "开网页 → 等待 → AI 抓取", C["err"], lambda: self.quick_start("web")),
            ("API 关键词选品", "搜索 → 去重筛选 → 导出", C["ok"], lambda: self.quick_start("api_scan")),
            ("浏览器榜单采集", "开榜 → 等待 → 提商品 → 筛选", C["err"], lambda: self.quick_start("browser_scan")),
            ("生成当前应用说明", "介绍指令库与调度用法", C["warn"], lambda: self.quick_start("doc")),
        ):
            card = tk.Frame(self.ai_empty, bg=C["panel2"], cursor="hand2")
            card.pack(fill="x", padx=14, pady=2)
            dot = tk.Label(card, text="●", bg=C["panel2"], fg=color, font=(self.th["family"], 9))
            dot.pack(side="left", padx=(8, 6), pady=6)
            txt = tk.Frame(card, bg=C["panel2"])
            txt.pack(side="left", fill="x", expand=True, pady=4)
            tk.Label(txt, text=title, bg=C["panel2"], fg=C["text"], anchor="w",
                     font=(self.th["family"], 9)).pack(anchor="w")
            tk.Label(txt, text=sub, bg=C["panel2"], fg=C["sub"], anchor="w",
                     font=(self.th["family"], 9)).pack(anchor="w")
            arrow = tk.Label(card, text="›", bg=C["panel2"], fg=C["sub"],
                             font=(self.th["family"], 11))
            arrow.pack(side="right", padx=8)
            for w in [card, txt, dot, arrow] + list(txt.winfo_children()):
                w.bind("<Button-1>", lambda e, fn=action: fn())

        self.ai_chat = tk.Frame(self.ai_stack, bg=C["panel"])
        wrap = tk.Frame(self.ai_chat, bg=C["panel"],
                        highlightbackground=C["line"], highlightthickness=1)
        wrap.pack(fill="both", expand=True, padx=10, pady=(6, 4))
        self.chat = tk.Text(wrap, bg=C["panel"], fg=C["text"], relief="flat", wrap="word",
                            font=(self.th["family"], 9), padx=10, pady=8,
                            insertbackground=C["text"], state="disabled")
        csb = ttk.Scrollbar(wrap, orient="vertical", command=self.chat.yview)
        self.chat.configure(yscrollcommand=csb.set)
        self.chat.pack(side="left", fill="both", expand=True)
        csb.pack(side="right", fill="y")
        self.chat.tag_configure("user", foreground=C["accent"], spacing1=4)
        self.chat.tag_configure("bot", foreground=C["text"], spacing1=2)
        self.chat.tag_configure("sys", foreground=C["sub"], spacing1=6, spacing3=2)

        # 小莹宠物条：常驻在输入框上方，会呼吸、眨眼、漂浮
        self.pet_strip = tk.Frame(self.right, bg=C["panel"], height=112)
        self.pet_strip.pack(fill="x", padx=10)
        self.pet_strip.pack_propagate(False)
        self.pet = PetCanvas(self.pet_strip, size=104, bg=C["panel"], on_click=self._pet_clicked)
        self.pet.pack(side="left", padx=(2, 4), pady=2)
        self.pet_say = tk.Label(self.pet_strip, text="小莹待命中…\n点我开始干活",
                                bg=C["panel"], fg=C["sub"], justify="left", anchor="nw",
                                wraplength=250, font=(self.th["family"], 8))
        self.pet_say.pack(side="left", fill="both", expand=True, padx=(4, 4), pady=(22, 0))

        comp = tk.Frame(self.right, bg=C["panel"])
        comp.pack(fill="x", padx=10, pady=(4, 10))
        box = tk.Frame(comp, bg=C["panel"], highlightbackground=C["line"], highlightthickness=1)
        box.pack(fill="x")
        self.chat_in = tk.Text(box, height=3, bg=C["panel"], fg=C["text"], relief="flat",
                               font=(self.th["family"], 9), padx=8, pady=6, insertbackground=C["text"])
        self.chat_in.pack(fill="x")
        self.chat_in.bind("<Return>", self._on_chat_enter)
        tk.Label(box, text="Enter 直接发送，Shift+Enter 换行", bg=C["panel"], fg=C["sub"],
                 font=(self.th["family"], 9)).pack(anchor="w", padx=8, pady=(0, 4))

        row = tk.Frame(comp, bg=C["panel"])
        row.pack(fill="x", pady=(6, 0))
        model = self.llm.model if self.llm.ready else MODEL_FALLBACK
        tk.Label(row, text=f"⚙ {model}", bg=C["panel"], fg=C["sub"],
                 font=(self.th["family"], 9)).pack(side="left")
        tk.Button(row, text="➤", command=self.chat_send, bg=C["accent"], fg="#fff", relief="flat",
                  bd=0, width=3, cursor="hand2", font=(self.th["family"], 10)).pack(side="right")
        self._btn(row, "模型体检", self._model_check, small=True).pack(side="right", padx=4)
        self._btn(row, "操作屏幕", self.agent_run, kind="ai", small=True).pack(side="right", padx=4)
        self._btn(row, "生成流程", self.plan_flow, small=True).pack(side="right", padx=4)

    def _model_check(self):
        """把模型调用成功率、延迟、置信度和反馈样本摊开给用户看。"""
        self._append_chat("user", "模型体检")
        try:
            rep = model_eval.report_text(self.cfg)
        except Exception as e:
            rep = f"体检失败：{e}"
        self._append_chat("bot", rep)
        self.log("模型体检完成", "ok")

    def _show_chat(self):
        self.ai_chat.place(relwidth=1, relheight=1)

    def _append_chat(self, who, text):
        self._show_chat()
        self.chat.configure(state="normal")
        if who == "user":
            self.chat.insert("end", f"\n你 · {time.strftime('%H:%M')}\n", "sys")
            self.chat.insert("end", f"{text}\n", "user")
        elif who == "sys":
            self.chat.insert("end", f"{text}\n", "sys")
        else:
            self.chat.insert("end", f"\n小莹 · {time.strftime('%H:%M')}\n", "sys")
            self.chat.insert("end", f"{text}\n", "bot")
        self.chat.see("end")
        self.chat.configure(state="disabled")
        # 悬浮对话框同步显示；用户可以不看主界面，只在小窗里聊。
        try:
            fc = getattr(self, "float_chat", None)
            if fc is not None and fc.winfo_exists():
                fc.append(who, text)
        except Exception:
            pass

    def _on_chat_enter(self, e):
        if e.state & 0x1:
            return None
        self.chat_send()
        return "break"

    def _pet_clicked(self):
        self._speak("别戳啦～ 要我干活就说一句")
        try:
            self.chat_in.focus_set()
        except Exception:
            pass

    def _speak(self, text):
        try:
            self.pet_say.configure(text=text)
        except Exception:
            pass

    def _pet_think(self, text="小莹正在思考…"):
        try:
            self.pet.set_mode("think")
        except Exception:
            pass
        self._speak(text)

    def _pet_happy(self, text="搞定啦～ 还想做点什么？"):
        try:
            self.pet.set_mode("happy", 2.0)
        except Exception:
            pass
        self._speak(text)

    def chat_send(self):
        text = self.chat_in.get("1.0", "end").strip()
        if not text:
            return
        self.chat_in.delete("1.0", "end")
        self.handle_chat_text(text)

    def handle_chat_text(self, text: str):
        """主界面和悬浮对话框共用：聊天、执行、生成流程都从这里进。"""
        text = (text or "").strip()
        if not text:
            return
        self._append_chat("user", text)
        self._pet_think("小莹在想怎么回答…")

        # 轻量反馈闭环：用户用“纠正：……”记下正确答案，不训练权重，
        # 只作为后续同类请求的少样本参考。不会把这句话发给模型。
        m = _RE_CORRECT.match(text)
        if m:
            corr = m.group(1).strip()
            if corr:
                r = self.assistant.record_feedback(corr, verdict="corrected")
                if r.get("ok"):
                    self._append_chat("bot", "已记下这条纠正，后面同类任务会优先参考。"
                                             "（记录只保存在本机 runtime/model_feedback.jsonl）")
                    self.log("已记录一条模型纠正样本", "ok")
                else:
                    self._append_chat("bot", f"纠正没记下来：{r.get('error')}")
                return

        # 偏好管理：查看 / 删除 / 清空长期偏好（对话指令，不落云端）。
        low = text.replace(" ", "")
        if low in ("查看偏好", "我的偏好", "记住了什么", "偏好列表", "看看偏好", "已记的偏好"):
            from . import memory_store
            prefs = memory_store.get_memory().all_preferences()
            if not prefs:
                self._append_chat("bot", "还没有记下长期偏好；说「记住：目标市场=马来西亚」即可记录。")
            else:
                lines = [f"· {k}：{v}" for k, v in prefs.items()]
                self._append_chat("bot", "已记下的长期偏好：\n" + "\n".join(lines))
            return

        md = _RE_FORGET.match(text)
        if md:
            key = md.group(1).strip()
            from . import memory_store
            ok = memory_store.get_memory().clear_preference(key)
            self._append_chat("bot", f"已删除偏好「{key}」。" if ok else f"没有找到偏好「{key}」。")
            return

        if low in ("清空偏好", "清空记忆偏好", "清除所有偏好", "清空所有偏好"):
            from . import memory_store
            ms = memory_store.get_memory()
            for k in list(ms.all_preferences().keys()):
                ms.clear_preference(k)
            self._append_chat("bot", "已清空全部长期偏好。")
            return

        # 长期偏好：用户说「记住：xxx=yyy」「以后都 xxx」，写入本地长期记忆，
        # 后续对话/执行自动带上；只存本机 runtime/memory.json，不上传。
        mp = _RE_REMEMBER.match(text)
        if mp:
            rest = mp.group(1).strip()
            kv = _RE_KV.match(rest)
            key, val = (kv.group(1).strip(), kv.group(2).strip()) if kv else ("常用要求", rest)
            if key and val:
                try:
                    from . import memory_store
                    r = memory_store.get_memory().set_preference(key, val, source="user")
                    if r.get("ok"):
                        self._append_chat("bot", f"已记住「{key}：{val}」，后面会自动按这个来；"
                                                 "和本次要求冲突时，以你这次说的为准。")
                        self.log("已记录一条长期偏好", "ok")
                    else:
                        self._append_chat("bot", f"偏好没记下来：{r.get('error')}")
                except Exception as e:
                    self._append_chat("bot", f"偏好没记下来：{e}")
                return

        low = text.replace(" ", "")
        # ---- 修改建议卡片的确认 / 取消（必须先确认才动流程） ----
        if self._pending_patch:
            if low in ("确认修改", "确认", "确认应用", "应用"):
                self._apply_pending_patch()
                return
            if low in ("取消", "取消修改", "算了", "不改了"):
                self._pending_patch = None
                self._append_chat("bot", "已取消，正式流程没有改动。")
                return
        if low in ("撤销", "撤销上一次修改", "回退"):
            snap = self.canvas_ai.undo()
            if snap:
                self.wf = self._wf_from_dict(snap)
                self.render_steps()
                self._append_chat("bot", "已撤销上一次修改。")
                self.log("撤销一次画布修改", "warn")
            else:
                self._append_chat("bot", "没有可以撤销的修改。")
            return

        # ---- 规划澄清的补充信息 ----
        if self._pending_plan:
            self._continue_plan(text)
            return

        # ---- 改流程指令：走 canvas 建议卡片，不直接改 ----
        if (self.assistant.available and self.wf.steps and
                _RE_CANVAS.match(text)):
            self._suggest_canvas(text)
            return

        # ---- 一句话执行：查/打开/下载/操作屏幕走通用执行路由 ----
        if self._is_action_text(text):
            self._run_action(text)
            return

        # ---- 普通对话：统一走侧边栏；模型没起时由 _sidebar_ask 自动急救并重试 ----
        self._sidebar_ask(text)

    def _wf_from_dict(self, d: dict) -> Workflow:
        wf = Workflow(d.get("name") or self.wf.name)
        for s in d.get("steps") or []:
            wf.steps.append(Step.from_dict(s))
        return wf

    def _is_action_text(self, text: str) -> bool:
        """判断一句话是不是“要我去做”，而不是“问我问题”。"""
        core = text.strip().strip("，。！？!? ")
        # 纯闲聊/纯日期问答不走执行路由；只要句子里出现“查/搜/打开/下载”
        # 这类动作，即使带“今天”也照样去执行，不能再被“今天”误判成闲聊。
        if _RE_GREETING.fullmatch(core):
            return False
        if _RE_DATE_Q.fullmatch(core):
            return False
        if _RE_QUESTION.match(core) and not _RE_QUESTION_ACTION.search(core):
            return False
        return bool(_RE_ACTION_HINT.search(core))

    def _run_action(self, text: str):
        """复用执行层：能生成的直接生成，能读网页的走浏览器，其余走 CUA。"""
        low = text.replace(" ", "")
        # 几个高频、无副作用的动作走确定性路径，避免模型绕一圈。
        if low in ("打开浏览器", "浏览器") or "打开浏览器" in low:
            self.act_browser()
            self._append_chat("bot", "浏览器已打开。")
            return
        if low in ("停止", "全部停止", "停下") or "全部停止" in low:
            self.act_stop()
            self._append_chat("bot", "已全部停止。")
            return
        if low in ("设置", "打开设置") or "打开设置" in low:
            self.act_settings()
            return

        self.abort.clear()
        self._append_chat("sys", "收到，我开始执行；需要确认的步骤会弹窗。")

        def work():
            try:
                from .direct_agent_ui import DirectRouter
                router = DirectRouter(
                    self,
                    emit=lambda m, lv="info": self.q.put(("log", m, lv)),
                    confirm=lambda t, p: self._confirm_threadsafe(t, p),
                    abort=self.abort,
                )
                r = router.run(text)
            except Exception as e:
                r = {"ok": False, "message": f"执行失败：{e}"}
            self.q.put(("action_result", r))

        threading.Thread(target=work, daemon=True).start()

    def _sidebar_ask(self, text: str):
        ctx = self._chat_context()
        self._chat_history.append({"role": "user", "content": text[:400]})
        self._chat_history = self._chat_history[-40:]

        def work():
            try:
                out = self.sidebar.ask(text, ctx, history=self._chat_history)
            except Exception as e:
                out = {"status": "error", "message": f"助手调用失败：{e}", "mode": "chat", "suggestions": []}

            # 模型调用失败 → 轻量急救一次（拉起 Ollama / 切回 11434 / 卸载卡死模型），
            # 成功后自动重试，用户不用自己点设置页。
            if self._is_model_error(out) and self._can_heal_model():
                self.q.put(("chat", "sys", "本地模型服务刚才断了，正在自动重启并重试，通常 10–40 秒；不用关窗口。"))
                reset = ("500" in str(out.get("message") or "") or
                         "repeat" in str(out.get("message") or "").lower())
                try:
                    rr = _doctor.quick_repair_model(root=ROOT, reset=reset, sink=lambda m: None)
                except Exception as e:
                    rr = {"ok": False, "message": str(e)}
                if rr.get("ok"):
                    try:
                        fresh = load_config()
                        self.cfg = fresh
                        self.assistant.refresh_llm(fresh)
                    except Exception:
                        pass
                    try:
                        out = self.sidebar.ask(text, ctx, history=self._chat_history)
                    except Exception as e:
                        out = {"status": "error", "message": f"助手调用失败：{e}",
                               "mode": "chat", "suggestions": []}

            if out.get("status") == "error" and _doctor is not None:
                out["message"] = _doctor.friendly_error(out.get("message") or "")
            self.q.put(("sidebar", out))

        threading.Thread(target=work, daemon=True).start()

    def _is_model_error(self, out: dict) -> bool:
        if out.get("status") != "error":
            return False
        if _doctor is None:
            return False
        try:
            return _doctor.is_model_failure(out.get("message") or "")
        except Exception:
            return False

    def _can_heal_model(self) -> bool:
        """同一时间只让一个线程做急救，且 90 秒内不重复折腾模型。"""
        with self._model_heal_lock:
            if time.time() - self._last_model_heal < 90:
                return False
            self._last_model_heal = time.time()
            return True

    def _chat_context(self) -> dict:
        from .ai_sidebar import build_context
        return build_context("运行中" if self.running else "未运行", "-", [],
                             {"elements": [], "ocr_blocks": []}, [], self.wf.name)

    def _suggest_canvas(self, text: str):
        wf_dict = self.wf.to_dict()

        def work():
            try:
                res = self.canvas_ai.suggest(text, wf_dict)
            except Exception as e:
                res = {"status": "error", "message": f"助手调用失败：{e}"}
            self.q.put(("canvas_card", res))

        threading.Thread(target=work, daemon=True).start()

    def _apply_pending_patch(self):
        pend = self._pending_patch or {}
        res = self.canvas_ai.confirm(pend.get("suggestion") or {}, self.wf.to_dict())
        if res.get("ok"):
            self.wf = self._wf_from_dict(res["wf"])
            self.render_steps()
            self._append_chat("bot", "已应用修改。可以说「撤销」回退。")
            self.log("画布修改已应用（确认后生效）", "ai")
        else:
            self._append_chat("bot", "修改未应用：" + str(res.get("message")))
            self.log("画布修改静态校验失败，原流程保持不变：" + str(res.get("message")), "error")
        self._pending_patch = None

    def _continue_plan(self, answer: str):
        pend = self._pending_plan or {}
        self._pending_plan = None
        orig = pend.get("text") or ""
        self._run_planner(orig, [answer])

    def _run_planner(self, text: str, clarifications: Optional[List[str]] = None):
        self._plan_text = text
        self._pet_think("小莹在拆解需求，生成流程草案…")

        def work():
            try:
                out = self.planner.plan(text, {"elements": [], "ocr_blocks": []},
                                        variables=[], clarifications=clarifications)
            except Exception as e:
                out = {"status": "error", "message": f"规划失败：{e}"}
            self.q.put(("plan_ai", out))

        threading.Thread(target=work, daemon=True).start()

    def plan_flow(self):
        text = self.chat_in.get("1.0", "end").strip()
        if not text:
            self._append_chat("sys", "先在输入框写下需求，例如「每天抓取 TikTok 马来西亚站热销榜并存成 Excel」")
            return
        self.chat_in.delete("1.0", "end")
        self._append_chat("user", text)
        if self.assistant.available:
            self._run_planner(text)
            return
        # 助手不可用：降级到旧版 agent.plan，仍不自动载入
        self._pet_think("小莹在拆解需求，生成流程草案…")
        ctx = self._make_ctx()
        agent = Xiaoying(ctx, on_event=lambda m, l="info": self.q.put(("log", m, l)))

        def work():
            self.q.put(("plan", agent.plan(text)))

        threading.Thread(target=work, daemon=True).start()

    def _set_draft(self, steps: List[dict], summary: str = ""):
        draft: List[Step] = []
        for s in steps:
            op = OP_MAP.get(s.get("type") or s.get("step_type"))
            if not op:
                continue
            p = dict(s.get("params") or {})
            for f in op.get("fields", []):
                p.setdefault(f["key"], f.get("default", ""))
            draft.append(Step(type=op["type"], name=op["name"], params=p))
        if not draft:
            self._append_chat("bot", "草案为空，没法载入。")
            return
        self.draft_steps = draft
        self.draft_mode = True
        self.render_steps()
        self._append_chat("bot", f"草案已生成（{len(draft)} 步，在中间画布的草案区）。" +
                          (f"\n摘要：{summary}" if summary else "") +
                          "\n确认无误点「确认并载入画布」，或直接说「放弃草案」。")
        self.log(f"AI 草案：{len(draft)} 步，尚未载入正式流程", "ai")

    def confirm_draft(self):
        if not self.draft_steps:
            return
        self.wf = Workflow("AI 生成流程")
        self.wf.steps = self.draft_steps
        self.wf.path = None
        self.draft_steps = []
        self.draft_mode = False
        self.render_steps()
        self._append_chat("bot", f"已载入正式流程（{len(self.wf.steps)} 步），可以运行了。")
        self.log("草案已载入正式流程", "ok")

    def discard_draft(self):
        self.draft_steps = []
        self.draft_mode = False
        self.render_steps()
        self._append_chat("bot", "已放弃草案，正式流程保持不变。")

    def _apply_plan(self, out):
        """旧版 agent.plan 的结果也统一进草案区，不直接改正式流程。"""
        if not out.get("ok"):
            self._append_chat("bot", out.get("message") or "生成失败")
            return
        steps = []
        for s in out.get("steps", []):
            if OP_MAP.get(s.get("type")):
                steps.append({"type": s["type"], "params": s.get("params") or {}})
        if not steps:
            self._append_chat("bot", "没生成出可用步骤，换个说法再试。")
            return
        self._set_draft(steps, out.get("name") or "")

    def agent_run(self):
        text = self.chat_in.get("1.0", "end").strip()
        if not text:
            text = "把当前窗口里可见的表单填完"
        self.chat_in.delete("1.0", "end")
        self._append_chat("user", text)
        self.abort.clear()
        self.agent_state.configure(text="接管屏幕中…", fg=theme.C["warn"])
        self._pet_think("小莹接管屏幕中…")
        ctx = self._make_ctx()
        agent = Xiaoying(ctx, on_event=lambda m, l="info": self.q.put(("log", m, l)))

        def work():
            try:
                out = agent.run(text, max_steps=int(self.cfg.get("runtime", {}).get("max_agent_steps", 15)))
                self.q.put(("chat", "bot", out.get("message") or "完成"))
            except Aborted:
                self.q.put(("chat", "bot", "已停止"))
            except Exception as e:
                self.q.put(("chat", "bot", f"执行异常：{e}"))
            finally:
                self.q.put(("agent_state", ("● 在线", theme.C["ok"])))

        threading.Thread(target=work, daemon=True).start()

    def quick_start(self, kind):
        if kind == "excel":
            self.wf = Workflow("Excel 随机数分析")
            self.wf.steps = [
                Step(type="read_excel", name="读取 Excel",
                     params={"path": "runtime/示例数据.xlsx", "sheet": "", "max_rows": "200"}),
                Step(type="log", name="打印日志", params={"message": "已读取源表"}),
                Step(type="write_excel", name="写入 Excel",
                     params={"path": "runtime/随机结果.xlsx",
                             "data": "[['样本','随机值'],['A',12],['B',27]]"}),
            ]
            self.wf.path = None
            self.render_steps()
            self._append_chat("bot", "已放入 Excel 模板：读表 → 打点 → 写回。把路径换成你的文件即可。")
        elif kind == "web":
            self.wf = Workflow("网页数据采集")
            self.wf.steps = [
                Step(type="open_url", name="打开网页",
                     params={"url": "https://www.fastmoss.com/zh/dashboard", "browser": "default", "wait": "3"}),
                Step(type="wait", name="等待", params={"seconds": "2"}),
                Step(type="extract_data", name="提取屏幕数据(AI)",
                     params={"instruction": "提取页面列表中的标题、数值", "keys": "标题,数值", "region": "full"}),
            ]
            self.wf.path = None
            self.render_steps()
            self._append_chat("bot", "已放入采集模板：打开网页 → 等待 → AI 提取。改 URL 就能跑。")
        else:
            self._append_chat(
                "bot",
                "这套工作台分三层：\n"
                "1) 执行层 Robot Framework + RPA Framework，流程可导出 .robot 直接跑；\n"
                "2) 指令层 34 条：AI操作屏幕 6 件套 + 网页 / 桌面 / 键鼠 / 数据；\n"
                "3) 调度层 OpenCore：作业队列 + HTTP API（/api/health、/api/jobs）。\n"
                "用法：双击指令 → 改参数 → 运行；或直接让我生成流程。",
            )

    # ------------------------------------------------------------ 运行
    def _make_ctx(self) -> Ctx:
        return Ctx(self.cfg, llm=self.llm, ocr=self.ocr, log=lambda m, l="info": self.log(m, l),
                   ask_text=self._ask_text_threadsafe, abort=self.abort,
                   confirm=self._confirm_threadsafe)

    def act_run(self, debug: bool = False, resume_state: Optional[Dict[str, Any]] = None,
                run_key: str = ""):
        if self.running:
            return
        if not self.wf.steps:
            messagebox.showinfo("提示", "流程为空，先从左侧添加指令")
            return
        self.abort.clear()
        self._set_running(True)
        self.err_tree.delete(*self.err_tree.get_children())
        self._clear_recovery()

        self.log(f"开始运行「{self.wf.name}」" + ("（调试模式）" if debug else ""), "ok")
        ctx = self._make_ctx()
        wf = self.wf
        if run_key:
            key = run_key
        else:
            key = str(wf.path or wf.name or "")
        if debug:
            self.debug.enabled = True
            self.debug.bind(wf, ctx, enabled=True)
            self.debug_state.configure(text="调试运行中…", fg=theme.C["ok"])

        route = enodes.route_workflow(wf, self.cfg)
        if debug and route.backend != "local":
            self.log("调试模式强制本地执行（断点/单步不能跨节点）", "warn")
            route = enodes.route_workflow(wf, self.cfg, force="local")
        for w in route.warnings:
            self.log("路由告警：" + w, "warn")
        self.log(f"执行节点：{route.backend}（{route.reason}）", "info")
        if route.backend != "local" and not route.fallback:
            def remote_work():
                rid = ""
                t0 = time.time()
                run_rec = {}
                try:
                    run_rec = self.history.start(wf, trigger="ui", trigger_key=key, idem=False)
                    rid = str(run_rec.get("id") or "")
                except Exception as e:
                    self.log("远程运行历史记录失败：" + str(e), "warn")
                try:
                    r = enodes.dispatch(self.cfg, wf, ctx.vars,
                                        log=lambda m, lv="info": self.q.put(("log", m, lv)))
                    self.q.put(("remote", r))
                    if rid:
                        results = r.get("results") or []
                        bad = next((x for x in results if not x.get("ok")), None)
                        idx = int(bad.get("index") or 0) if bad else None
                        step = str(bad.get("name") or "") if bad else ""
                        msg = str(r.get("error") or (bad or {}).get("message") or "") if bad or not r.get("ok") else ""
                        self.history.finish(rid, "done" if r.get("ok") else "failed", bool(r.get("ok")),
                                            idx, step, msg, round(time.time() - t0, 1))
                except Exception as e:
                    self.q.put(("remote", {"ok": False, "backend": route.backend,
                                           "error": str(e), "rows": [], "results": []}))
                    if rid:
                        try:
                            self.history.finish(rid, "failed", False, None, "",
                                                str(e), round(time.time() - t0, 1))
                        except Exception:
                            pass
                finally:
                    self.q.put(("running", 0))
                    self.q.put(("history_refresh",))
            threading.Thread(target=remote_work, daemon=True).start()
            return

        def on_step(idx, step, res):
            if not res.ok:
                self.q.put(("error", (idx + 1, step.display(), res.message)))
            rec = (res.extra or {}).get("recovery") if isinstance(res.extra, dict) else None
            if rec:
                self.q.put(("recovery", {"idx": idx + 1, "step": step, "rec": rec}))
            if isinstance(res.data, dict) and isinstance(res.data.get("rows"), list):
                self.q.put(("data", res.data["rows"]))

        def work():
            try:
                res = Runner(ctx, on_step=on_step,
                             debug=self.debug if debug else None,
                             store=self.history, run_key=key, trigger="ui",
                             idem=bool((self.cfg.get("execution") or {}).get("idempotency", True))).run(
                                 wf, resume_state=resume_state)
                self.log(f"运行结束：{'全部成功' if res.get('ok') else '有失败步骤'}，用时 {res.get('seconds')}s"
                         f"｜状态 {res.get('status')}｜运行 ID {res.get('run_id')}",
                         "ok" if res.get("ok") else "error")
            except Aborted:
                self.log("用户已停止", "warn")
            except Exception:
                self.log("运行异常：" + traceback.format_exc(limit=2).replace("\n", " "), "error")
            finally:
                try:
                    self.debug.enabled = False
                except Exception:
                    pass
                self.q.put(("running", 0))
                self.q.put(("history_refresh",))

        threading.Thread(target=work, daemon=True).start()

    def act_stop(self):
        """全局停止：流程、选品流水线、自主模式、浏览器动作一起停。"""
        self.abort.set()
        try:
            self.debug.stop()
        except Exception:
            pass
        try:
            wb = getattr(self, "_workbench", None)
            if wb is not None:
                wb.stop_event.set()
                wb.pause_event.clear()
        except Exception:
            pass
        # 自主模式 / 其它子窗口如果带 stop_event，也一起停
        try:
            for child in self.winfo_children():
                ev = getattr(child, "stop_event", None)
                if ev is not None:
                    ev.set()
        except Exception:
            pass
        # 浏览器加载中的页面最容易在停止后弹出来，这里直接收掉
        try:
            from .browser import browser
            browser().close()
        except Exception:
            pass
        self.log("已全部停止（流程 / 选品 / 浏览器）", "warn")

    def _set_running(self, running):
        self.running = running
        self.btn_run.configure(state="disabled" if running else "normal")
        self.btn_stop.configure(state="normal" if running else "disabled")

    # ------------------------------------------------------------ 文件
    def act_new(self):
        if self.wf.steps and not messagebox.askyesno("新建流程", "当前流程未保存，确定清空？"):
            return
        self.wf = Workflow("主流程.flow")
        self.sel_id = None
        self.render_steps()
        self.log("已新建流程", "ok")

    def act_open(self):
        p = filedialog.askopenfilename(title="打开流程", initialdir=str(ROOT / "workflows"),
                                       filetypes=[("流程 JSON", "*.json"), ("全部", "*.*")])
        if not p:
            return
        try:
            self.wf = Workflow.load(p)
            self.sel_id = None
            self.render_steps()
            self.log(f"已打开：{p}", "ok")
        except Exception as e:
            messagebox.showerror("打开失败", str(e))

    def act_save(self):
        if not self.wf.path:
            p = filedialog.asksaveasfilename(title="保存流程", initialdir=str(ROOT / "workflows"),
                                             defaultextension=".json",
                                             initialfile=f"{self.wf.name.replace('.flow','')}.json",
                                             filetypes=[("流程 JSON", "*.json")])
            if not p:
                return
            self.wf.path = p
        self.wf.save(self.wf.path)
        self.log(f"已保存：{self.wf.path}", "ok")

    def act_autopilot(self):
        from .autopilot_ui import AutopilotDialog
        AutopilotDialog(self)

    def act_yingdao_lib(self):
        """打开影刀标准指令库（346 条，官方元数据）。"""
        try:
            from .yingdao_ui import open_window
            open_window(self)
        except Exception as e:
            self.log(f"打开影刀指令库失败：{e}", "error")
            messagebox.showerror("影刀指令库", f"打开失败：{e}")

    def act_direct_agent(self):
        """兼容旧入口：现在统一打开悬浮对话框，不再进“执行台”大窗口。"""
        self.open_float_chat()

    def ensure_ball(self):
        """常驻桌面的白色悬浮小球；点小球才弹出聊天框。"""
        try:
            ball = getattr(self, "chat_ball", None)
            if ball is not None and ball.winfo_exists():
                ball.lift()
                return ball
            from .chat_float import ChatBall
            self.chat_ball = ChatBall(self, on_open_chat=self.open_float_chat,
                                      on_open_workbench=self.show_workbench,
                                      on_close_chat=self.close_float_chat)
            return self.chat_ball
        except Exception as e:
            self.log(f"悬浮小球创建失败：{e}", "warn")
            return None

    def show_workbench(self):
        """把收在后台的工作台唤到前台（白球右键 / 对话里都能进）。"""
        try:
            self._reveal_workbench(force_show=True)
        except Exception as e:
            self.log(f"打开工作台失败：{e}", "warn")

    def _apply_cursor_policy(self) -> None:
        """按配置隐藏/恢复系统真实指针（只在小莹窗口内生效）。"""
        try:
            ui = self.cfg.get("ui") or {}
            hide = bool(ui.get("hide_system_cursor", False))
            cur = "none" if hide else "arrow"
            self.configure(cursor=cur)
            self.option_add("*Cursor", cur)
        except Exception:
            pass

    def close_float_chat(self):
        """右键菜单里的“关闭对话框”：只收起面板，小球留在桌面上。"""
        try:
            fc = getattr(self, "float_chat", None)
            if fc is not None and fc.winfo_exists():
                fc.withdraw()
        except Exception:
            pass

    def open_float_chat(self):
        """打开置顶悬浮对话框：发什么就直接执行/回答。小球保留在桌面上。"""
        try:
            fc = getattr(self, "float_chat", None)
            if fc is not None and fc.winfo_exists():
                fc.deiconify()
                fc.lift()
                fc.focus_force()
                return fc
            from .chat_float import FloatingChat
            self.float_chat = FloatingChat(self)
            return self.float_chat
        except Exception as e:
            from . import app_log
            app_log.record("error", "悬浮对话框", e)
            messagebox.showerror("小莹对话框", f"打开失败：{e}", parent=self)
            return None

    def act_browser(self):
        """打开内置浏览器。

        银白工作台内嵌浏览器通道已停用，这里不再回调工作台 _open_browser
        （会与本方法形成自递归、异常被吞），统一走独立多标签浏览器窗口。
        """
        self._act_browser_legacy()

    def _act_browser_legacy(self):
        """兜底：工作台不可用时退回独立多标签浏览器（WebView2 主页，不依赖 Chrome）。"""
        from .browser import browser, HOME_URL
        b = browser()
        if b.running():
            def show_current():
                r = b.show()
                self.q.put(("browser", r))
            threading.Thread(target=show_current, daemon=True).start()
            return
        self.log("正在启动多标签浏览器（首次约 5-10 秒）…", "info")
        self.set_status_right("正在启动多标签浏览器…")

        def work():
            r = b.ensure(HOME_URL)
            if r.get("ok"):
                b.show()
            self.q.put(("browser", r))

        threading.Thread(target=work, daemon=True).start()

    def _handle_remote(self, r):
        backend = str(r.get("backend") or (r.get("route") or {}).get("backend") or "remote")
        ok = bool(r.get("ok"))
        rows = r.get("rows") or []
        for item in (r.get("results") or []):
            if isinstance(item, dict) and not item.get("ok", True):
                self.add_error(item.get("index") or "-", item.get("name") or "远程步骤",
                               item.get("message") or "失败")
        if rows:
            self.show_data(rows)
        if ok:
            self.log(f"{backend} 执行完成：{len(rows)} 行数据回传", "ok")
            self.set_status_right(f"{backend} 执行完成")
        else:
            self.log(f"{backend} 执行失败：" + str(r.get("error") or r.get("conclusion") or "未知"), "error")
            self.set_status_right(f"{backend} 执行失败")
            if r.get("run_url"):
                self.log("运行详情：" + str(r.get("run_url")), "info")
        self._pet_happy("远程结果回来了，看看表格页～" if ok else "远程执行失败了，看日志")

    def _handle_browser_event(self, r):
        if r.get("ok"):
            self.log("内置浏览器已打开；登录一次后 Cookie 会自动保存", "ok")
            self.set_status_right("内置浏览器已打开")
        else:
            self.log("内置浏览器启动失败：" + str(r.get("error") or r), "error")
            self.set_status_right("内置浏览器启动失败")
            messagebox.showerror("内置浏览器", "启动失败：\n" + str(r.get("error") or r))

    def act_fastmoss_panel(self):
        """打开内置浏览器里的 FastMoss API 控制台（保存 Key / 搜索 / 导出）。"""
        from .browser import browser
        b = browser()
        self.log("正在打开 FastMoss API 控制台…", "info")
        self.set_status_right("正在打开 FastMoss API 控制台…")

        def work():
            r = b.panel()
            if r.get("ok"):
                b.show()
            self.q.put(("fastmoss_panel", r))

        threading.Thread(target=work, daemon=True).start()

    def _handle_fastmoss_panel_event(self, r):
        if r.get("ok"):
            self.log("FastMoss API 控制台已打开：保存 Key 后即可直接走官方接口取数", "ok")
            self.set_status_right("FastMoss API 控制台已打开")
        else:
            self.log("FastMoss API 控制台打开失败：" + str(r.get("error") or r), "error")
            self.set_status_right("FastMoss API 控制台打开失败")
            messagebox.showerror("FastMoss API", "打开失败：\n" + str(r.get("error") or r))

    def _ensure_float_ball(self):
        """桌面常驻一颗小球：点一下用系统默认浏览器打开当前所在的页面。"""
        from . import swallow
        if getattr(self, "_float_ball", None) is not None:
            try:
                if self._float_ball.win.winfo_exists():
                    return
            except Exception as exc:
                swallow.note("app.float_ball_alive", exc)
        try:
            from .float_ball import FloatBall
            self._float_ball = FloatBall(
                self, on_click=self._open_page_in_browser,
                state_path=ROOT / "runtime" / "float_ball.json")
        except Exception as exc:
            swallow.note("app.float_ball", exc)

    def _open_page_in_browser(self):
        """把当前所在的业务页交给系统默认浏览器。

        页面资源都按站点根引用，file:// 打开会 404，所以先把 docs 挂到
        127.0.0.1 的本地端口上；取不到当前页就打半自动选品。
        """
        from . import web_shell, local_web, swallow
        wb = getattr(self, "_workbench", None)
        try:
            key = web_shell.current_page(wb)
        except Exception as exc:
            swallow.note("app.current_page", exc)
            key = "selection"
        url = local_web.url(web_shell.page_rel(key), docs=ROOT / "docs")
        if not url:
            try:
                self.log("浏览器打开失败：本地页面服务没起来", "warn")
            except Exception as exc:
                swallow.note("app.open_in_browser_log", exc)
            return

        def _go():
            try:
                import webbrowser
                webbrowser.open(url)
            except Exception as exc:
                from . import swallow
                swallow.note("app.open_in_browser", exc)

        # 唤起浏览器要几百毫秒，放后台线程，别让小球点下去卡一下
        threading.Thread(target=_go, name="open-in-browser", daemon=True).start()

    def act_workbench(self):
        """打开统一工作台：RPA 工具 / 半自动选品。"""
        try:
            existing = getattr(self, "_workbench", None)
            if existing is not None and existing.winfo_exists():
                existing.deiconify()
                existing.lift()
                existing.focus_force()
                return
            from .selection_ui import open_workbench
            try:
                self._main_geometry = self.geometry()
            except Exception:
                pass
            self.withdraw()
            self._workbench = open_workbench(self)
        except Exception as exc:
            messagebox.showerror("工作台", "打开工作台失败：\n" + str(exc))

    @staticmethod
    def _geom_sane(geom: str) -> bool:
        """几何是否值得还原：够大、且左上角落在虚拟屏幕内。

        最小化时 Windows 会把窗口记成 160x28+-32000+-32000，
        这种值一旦还原，用户看到的就是「软件没了，只剩悬浮球」。
        """
        m = re.match(r"^(\d+)x(\d+)\+([\-+]?\d+)\+([\-+]?\d+)$", str(geom or ""))
        if not m:
            return False
        w, h, x, y = (int(v) for v in m.groups())
        if w < 700 or h < 480:
            return False
        try:
            import ctypes
            u = ctypes.windll.user32
            SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
            SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79
            vw = u.GetSystemMetrics(SM_CXVIRTUALSCREEN)
            vh = u.GetSystemMetrics(SM_CYVIRTUALSCREEN)
            vx = u.GetSystemMetrics(SM_XVIRTUALSCREEN)
            vy = u.GetSystemMetrics(SM_YVIRTUALSCREEN)
        except Exception:
            return True
        if x < vx - 80 or y < vy - 80:
            return False
        if x > vx + vw - 120 or y > vy + vh - 120:
            return False
        return True

    def show_main(self):
        """回到主界面时钉住原位置，避免 Windows 层叠窗口把页面甩到别处。

        记下的几何不合理（最小化残值、跑到屏幕外）就干脆不动，
        让窗口停在系统给的正常位置，总比"看不见"强。
        """
        geom = str(getattr(self, "_main_geometry", "") or "")
        try:
            self.deiconify()
            if self._geom_sane(geom):
                self.geometry(geom)
            self.lift()
            self.focus_force()
        except Exception:
            pass

    def act_execution_nodes(self):
        """执行节点设置：本地 / Windows / GitHub Actions 路由。"""
        try:
            from .execution_ui import open_window
            open_window(self)
        except Exception as e:
            self.log(f"打开执行节点设置失败：{e}", "error")
            messagebox.showerror("执行节点", f"打开失败：{e}")

    def act_diagnostics(self):
        """一键自检：把“模型/OCR/网关/额度/磁盘/WebView2”集中显示，不用翻日志。"""
        C = theme.C
        win = tk.Toplevel(self)
        win.title("运行自检")
        win.configure(bg=C["bg"])
        win.geometry("760x640")
        win.transient(self)

        head = tk.Frame(win, bg=C["panel"], height=76)
        head.pack(fill="x")
        head.pack_propagate(False)
        tk.Label(head, text="运行自检", bg=C["panel"], fg=C["text"],
                 font=(self.th["family"], 16, "bold")).pack(anchor="w", padx=20, pady=(14, 0))
        tk.Label(head, text="不修改任何配置，只检查当前电脑上的依赖、状态和最近异常。",
                 bg=C["panel"], fg=C["sub"], font=(self.th["family"], 9)).pack(anchor="w", padx=20)

        summary = tk.Label(win, text="", bg=C["bg"], fg=C["sub"],
                           font=(self.th["family"], 10))
        summary.pack(anchor="w", padx=20, pady=(12, 6))
        body = tk.Frame(win, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=20)
        rows: Dict[str, tk.Label] = {}
        details: Dict[str, str] = {}
        states: Dict[str, bool] = {}
        for key, title in (
            ("gateway", "本地网关"),
            ("model", "AI 模型"),
            ("ocr", "OCR"),
            ("fastmoss", "FastMoss 额度"),
            ("webview2", "WebView2"),
            ("disk", "输出盘"),
            ("runtime", "运行目录"),
            ("crash", "最近异常"),
        ):
            card = tk.Frame(body, bg=C["panel"], highlightbackground=C["border"],
                            highlightthickness=1)
            card.pack(fill="x", pady=3)
            tk.Label(card, text=title, bg=C["panel"], fg=C["text"],
                     font=(self.th["family"], 10, "bold"), width=14,
                     anchor="w").pack(side="left", padx=12, pady=9)
            value = tk.Label(card, text="检测中…", bg=C["panel"], fg=C["sub"],
                             font=(self.th["family"], 10), anchor="w")
            value.pack(side="left", fill="x", expand=True, padx=4)
            rows[key] = value

        def _row(key, ok, text, detail=""):
            details[key] = f"{text}" + (f" · {detail}" if detail else "")
            states[key] = (ok is not False)
            fg = C["sub"] if ok is None else (C["ok"] if ok else C["warn"])
            try:
                rows[key].configure(text=text, fg=fg)
            except Exception:
                pass

        def refresh():
            # 网关
            if getattr(self, "gateway_url", ""):
                _row("gateway", True, "已启动 · " + str(self.gateway_url))
            else:
                _row("gateway", False, "未启动（浏览器/RPA 的本地调用会受影响）")
            # 模型
            try:
                if self.llm.ready:
                    _row("model", True, f"就绪 · {self.llm.model}")
                else:
                    _row("model", False, "未就绪（检查端点、模型名或 Key）")
            except Exception as exc:
                _row("model", False, "检测失败", str(exc)[:80])
            # OCR
            try:
                if self.ocr.available:
                    _row("ocr", True, f"可用 · {self.ocr.engine}")
                else:
                    _row("ocr", False, "未安装或不可用（坐标兜底会受影响）")
            except Exception as exc:
                _row("ocr", False, "检测失败", str(exc)[:80])
            # FastMoss
            try:
                from . import fastmoss_api
                st = fastmoss_api.status()
                if st.get("configured"):
                    _row("fastmoss", True, "接口密钥已配置")
                else:
                    _row("fastmoss", None, "未配置密钥（会自动走网页流水线）")
            except Exception as exc:
                _row("fastmoss", False, "检测失败", str(exc)[:80])
            # WebView2
            try:
                import glob
                paths = []
                for base in (os.environ.get("LOCALAPPDATA", ""),
                             r"C:\Program Files (x86)\Microsoft\EdgeWebView",
                             r"C:\Program Files\Microsoft\EdgeWebView"):
                    if base:
                        paths.extend(glob.glob(os.path.join(base, "Application", "*", "msedgewebview2.exe")))
                        paths.extend(glob.glob(os.path.join(base, "EdgeWebView", "Application", "*", "msedgewebview2.exe")))
                if paths:
                    _row("webview2", True, "已安装 · " + os.path.basename(os.path.dirname(paths[0])))
                else:
                    _row("webview2", False, "未检测到（内置浏览器可能打不开）")
            except Exception as exc:
                _row("webview2", False, "检测失败", str(exc)[:80])
            # 磁盘
            try:
                import shutil
                free = shutil.disk_usage(ROOT).free / (1024 ** 3)
                label = f"可用 {free:.1f} GB"
                _row("disk", free >= 2.0, label, "低于 2GB 时输出/浏览器缓存可能失败" if free < 2.0 else "")
            except Exception as exc:
                _row("disk", False, "检测失败", str(exc)[:80])
            # 运行目录
            try:
                ok = os.access(str(ROOT), os.W_OK)
                _row("runtime", ok, ("可写 · " if ok else "不可写 · ") + str(ROOT))
            except Exception as exc:
                _row("runtime", False, "检测失败", str(exc)[:80])
            # 最近异常
            try:
                crash = ROOT / "runtime" / "logs" / "crash.log"
                if crash.exists():
                    _row("crash", False, "发现异常记录 · " + str(crash))
                else:
                    _row("crash", True, "没有崩溃记录")
            except Exception:
                _row("crash", True, "没有崩溃记录")
            bad = sum(1 for ok in states.values() if not ok)
            summary.configure(text=("全部正常" if not bad else f"{bad} 项需要处理")
                              + " · 本次检测不做修改")

        def copy_report():
            try:
                self.clipboard_clear()
                self.clipboard_append("\n".join(f"{k}: {v}" for k, v in details.items()))
                messagebox.showinfo("运行自检", "检测结果已复制到剪贴板。", parent=win)
            except Exception as exc:
                messagebox.showerror("运行自检", f"复制失败：{exc}", parent=win)

        foot = tk.Frame(win, bg=C["bg"])
        foot.pack(fill="x", padx=20, pady=14)
        tk.Button(foot, text="重新检测", command=refresh, bg=C["nav"], fg="#fff",
                  bd=0, relief="flat", padx=16, pady=7, cursor="hand2",
                  font=(self.th["family"], 10)).pack(side="left")
        tk.Button(foot, text="复制结果", command=copy_report, bg=C["panel2"], fg=C["text"],
                  bd=0, relief="flat", padx=16, pady=7, cursor="hand2",
                  font=(self.th["family"], 10)).pack(side="left", padx=8)
        tk.Button(foot, text="关闭", command=win.destroy, bg=C["panel2"], fg=C["sub"],
                  bd=0, relief="flat", padx=16, pady=7, cursor="hand2",
                  font=(self.th["family"], 10)).pack(side="right")
        refresh()
        try:
            win.lift()
            win.focus_force()
            win.attributes("-topmost", True)
            win.after(600, lambda: win.attributes("-topmost", False))
        except Exception:
            pass

    def act_settings(self):
        """设置：银白玻璃弹窗（左图标导航 + 右行式设置项，见 settings_ui）。"""
        try:
            from .settings_ui import open_settings
            return open_settings(self)
        except Exception as e:
            try:
                self.log(f"打开设置失败：{e}", "error")
            except Exception:
                pass
            messagebox.showerror("设置", f"打开失败：{e}")

    def act_doctor_report(self, days: int = 0) -> None:
        """一键体检：只读检查，报告落 runtime/reports/doctor-*.md。

        全放后台线程：库里做 integrity_check、日志要扫几万行，直接在主线程跑
        会让窗口僵住一秒多——那个卡顿用户能看见。这里只负责「发出去」。
        """
        import threading
        try:
            d = int(days or ((self.cfg.get("reports") or {}).get("days") or 1))
        except Exception:
            d = 1
        self.log(f"体检开始 · 日志近 {d} 天", "info")

        def worker():
            try:
                from . import doctor
                out = doctor.write(days=d)
                self.log(f"体检完成：{out}", "ok")
            except Exception as e:
                self.log(f"体检失败：{e}", "error")
        threading.Thread(target=worker, daemon=True).start()

    def act_weekly_report(self, days: int = 0) -> None:
        """生成选品周报：天数默认取配置 reports.days，报告落 runtime/reports。"""
        import threading
        try:
            d = int(days or ((self.cfg.get("reports") or {}).get("days") or 7))
        except Exception:
            d = 7
        self.log(f"周报生成中 · 近 {d} 天", "info")

        def worker():
            try:
                from . import weekly
                out = weekly.write(days=d)
                self.log(f"周报完成：{out}", "ok")
            except Exception as e:
                self.log(f"周报失败：{e}", "error")
        threading.Thread(target=worker, daemon=True).start()

    def _refresh_model_catalog(self) -> Optional[str]:
        """生成“设置同名档位”的模型库目录，返回路径。"""
        try:
            from .model_catalog import ensure_catalog
            p = ensure_catalog(self.cfg, PROFILE_TITLES, PROFILE_HARDWARE)
            return str(p)
        except Exception as e:
            try:
                self.log(f"模型库目录生成失败：{e}", "warn")
            except Exception:
                pass
            return None

    def _open_model_library(self) -> None:
        p = self._refresh_model_catalog()
        if not p:
            messagebox.showwarning("模型库", "模型库目录生成失败，请查看运行日志。")
            return
        try:
            os.startfile(p)  # type: ignore[attr-defined]
        except Exception:
            try:
                import subprocess
                subprocess.Popen(["explorer", p])
            except Exception as e:
                messagebox.showwarning("模型库", f"打不开模型库目录：{e}\n\n路径：{p}")

    # ------------------------------------------------------------ 设置工具
    def _open_profit_settings(self, parent=None) -> None:
        """批量选品的成本假设与净利率下限：图形化读写 config profit 段，替代手改 config.json。"""
        C = theme.C
        from . import selection_data
        from .config import save_config

        # (key, 标签, 口径 pct/money, 说明)
        fields = [
            ("min_margin", "净利率下限", "pct", "低于此估算净利率的商品在批量选品跳过；0=不过滤"),
            ("goods_cost_ratio", "商品成本占售价比", "pct", "采购+包装+头程+认证 占售价比"),
            ("platform_rate", "平台佣金率", "pct", "商品未返回佣金时的兜底费率"),
            ("payment_rate", "支付手续费率", "pct", "收款渠道手续费"),
            ("creator_rate", "达人佣金率(缺省)", "pct", "商品自带佣金优先，缺失时用此值"),
            ("return_rate", "退货率", "pct", "退款/退货订单占比"),
            ("cod_rate", "COD 拒收率", "pct", "非 COD 填 0"),
            ("last_cost_myr", "尾程配送(MYR/单)", "money", "正向一程配送"),
            ("wh_cost_myr", "仓储/操作(MYR/单)", "money", "打包、上架、操作分摊"),
            ("other_cost_myr", "其他变动成本(MYR/单)", "money", "耗材、赠品、资金占用等"),
            ("ad_cost_myr", "广告费/单(MYR)", "money", "广告花费 ÷ 下单数"),
        ]

        win = tk.Toplevel(parent or self)
        win.title("利润成本假设 · 批量选品口径")
        win.configure(bg=C["bg"])
        win.geometry("620x560")
        win.transient(parent or self)
        try:
            win.grab_set()
        except Exception:
            pass

        cur = dict(self.cfg.get("profit") or {})
        tk.Label(win, text="成本假设用于批量选品的估算净利率；榜单拿不到 1688 真实采购价，"
                           "结果是估算口径，不是真实到手利润。",
                 bg=C["bg"], fg=C["sub"], wraplength=580, justify="left",
                 font=(self.th["family"], 9)).pack(anchor="w", padx=16, pady=(14, 6))

        enabled_var = tk.BooleanVar(value=bool(cur.get("enabled", False)))
        tk.Checkbutton(win, text="启用估算净利率过滤（关闭则批量筛选仍按佣金代理口径）",
                       variable=enabled_var, bg=C["bg"], fg=C["text"], selectcolor=C["panel2"],
                       activebackground=C["bg"], activeforeground=C["text"],
                       font=(self.th["family"], 10)).pack(anchor="w", padx=16, pady=(0, 8))

        body = tk.Frame(win, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        vars_: Dict[str, tk.StringVar] = {}
        for i, (key, label, kind, note) in enumerate(fields):
            tk.Label(body, text=label, bg=C["bg"], fg=C["sub"], anchor="w",
                     font=(self.th["family"], 9)).grid(row=i, column=0, sticky="w", padx=(0, 8), pady=4)
            raw = cur.get(key)
            if kind == "pct":
                try:
                    shown = f"{float(raw) * 100:g}" if raw not in (None, "") else ""
                except Exception:
                    shown = ""
            else:
                shown = "" if raw in (None, "") else str(raw)
            v = tk.StringVar(value=shown)
            vars_[key] = v
            tk.Entry(body, textvariable=v, bg=C["panel2"], fg=C["text"], relief="flat",
                     insertbackground=C["text"], width=14, justify="right",
                     font=(self.th["family"], 9)).grid(row=i, column=1, sticky="w", padx=4, pady=4, ipady=3)
            tk.Label(body, text=note, bg=C["bg"], fg=C["sub"], anchor="w", wraplength=300,
                     font=(self.th["family"], 8)).grid(row=i, column=2, sticky="w", padx=8, pady=4)
        body.grid_columnconfigure(2, weight=1)

        def save() -> None:
            raw: Dict[str, Any] = {"enabled": bool(enabled_var.get())}
            for key, _label, kind, _note in fields:
                raw[key] = vars_[key].get().strip()
            normalized = selection_data.normalize_profit_cfg(raw, defaults=cur)
            self.cfg.setdefault("profit", {}).update(normalized)
            save_config(self.cfg)
            self.log("利润成本假设已保存；估算净利率为成本率假设口径，非真实采购价。", "ok")
            win.destroy()

        foot = tk.Frame(win, bg=C["bg"])
        foot.pack(fill="x", padx=16, pady=(0, 12))
        self._btn(foot, "取消", win.destroy, kind="ghost").pack(side="right", padx=(8, 0))
        self._btn(foot, "保存", save, kind="primary").pack(side="right", padx=8)

    def _open_browser_settings(self, parent=None) -> None:
        """内置浏览器连接：代理 / 账号 profile / UA / IPC 超时，图形化读写 config browser 段。"""
        C = theme.C
        from . import browser as _browser
        from .config import save_config

        cur = dict(self.cfg.get("browser") or {})
        win = tk.Toplevel(parent or self)
        win.title("浏览器连接 · 代理 / 账号隔离 / UA")
        win.configure(bg=C["bg"])
        win.geometry("620x360")
        win.transient(parent or self)
        try:
            win.grab_set()
        except Exception:
            pass

        tk.Label(win, text="这些选项在内置浏览器下次启动时生效；改完需重启内置浏览器才会应用到已开窗口。",
                 bg=C["bg"], fg=C["sub"], wraplength=580, justify="left",
                 font=(self.th["family"], 9)).pack(anchor="w", padx=16, pady=(14, 8))

        body = tk.Frame(win, bg=C["bg"])
        body.pack(fill="x", padx=16, pady=(0, 8))
        rows = [
            ("proxy", "代理服务器", "host:port，空=直连；例 127.0.0.1:7890（含 http:// 也可）"),
            ("profile", "账号 / 配置名", "留空=默认目录；不同账号填不同名，登录态各自隔离"),
            ("user_agent", "自定义 UA", "留空=WebView2 默认；一般无需修改"),
            ("call_timeout", "IPC 超时(秒)", "指令默认等待上限 5..120；各操作显式超时不受此限"),
        ]
        vars_: Dict[str, tk.StringVar] = {}
        for i, (key, label, note) in enumerate(rows):
            tk.Label(body, text=label, bg=C["bg"], fg=C["sub"], anchor="w", width=16,
                     font=(self.th["family"], 9)).grid(row=i, column=0, sticky="w", padx=(0, 8), pady=6)
            shown = "" if cur.get(key) in (None, "") else str(cur.get(key))
            v = tk.StringVar(value=shown)
            vars_[key] = v
            tk.Entry(body, textvariable=v, bg=C["panel2"], fg=C["text"], relief="flat",
                     insertbackground=C["text"], width=22,
                     font=(self.th["family"], 9)).grid(row=i, column=1, sticky="w", padx=4, pady=6, ipady=3)
            tk.Label(body, text=note, bg=C["bg"], fg=C["sub"], anchor="w", wraplength=280,
                     font=(self.th["family"], 8)).grid(row=i, column=2, sticky="w", padx=8, pady=6)
        body.grid_columnconfigure(2, weight=1)

        def save() -> None:
            raw = {key: vars_[key].get() for key, _label, _note in rows}
            normalized = _browser.normalize_browser_cfg(raw, defaults=cur)
            self.cfg.setdefault("browser", {}).update(normalized)
            save_config(self.cfg)
            self.log("浏览器连接配置已保存；下次启动内置浏览器时生效。", "ok")
            win.destroy()

        foot = tk.Frame(win, bg=C["bg"])
        foot.pack(fill="x", padx=16, pady=(0, 12))
        self._btn(foot, "取消", win.destroy, kind="ghost").pack(side="right", padx=(8, 0))
        self._btn(foot, "保存", save, kind="primary").pack(side="right", padx=8)

    def _open_excel_connector(self, parent=None) -> None:
        C = theme.C
        from . import connectors
        from .config import save_config
        win = tk.Toplevel(parent or self)
        win.title("Excel / WPS 连接器")
        win.configure(bg=C["bg"])
        win.geometry("760x430")
        win.transient(parent or self)
        conn = (self.cfg.get("connectors") or {}).get("excel") or {}
        path_var = tk.StringVar(value=str(conn.get("path") or ""))
        prog_var = tk.StringVar(value=str(conn.get("progid") or ""))
        tk.Label(win, text="电脑本身需要安装 Microsoft Office 或 WPS；安装包不内置 Office/WPS。",
                 bg=C["bg"], fg=C["sub"], wraplength=700, justify="left",
                 font=(self.th["family"], 9)).pack(anchor="w", padx=16, pady=(14, 8))
        detected = connectors.detect()
        tk.Label(win, text="自动检测：" + ("；".join(f"{d['name']} {d.get('path') or d.get('progid')}" for d in detected)
                                           if detected else "未检测到（可手动填写路径或 ProgID）"),
                 bg=C["bg"], fg=C["ok"] if detected else C["warn"], wraplength=700, justify="left",
                 font=(self.th["family"], 9)).pack(anchor="w", padx=16, pady=(0, 10))
        row = tk.Frame(win, bg=C["bg"])
        row.pack(fill="x", padx=16, pady=4)
        tk.Label(row, text="Excel/WPS 路径", bg=C["bg"], fg=C["sub"], width=16, anchor="w",
                 font=(self.th["family"], 9)).pack(side="left")
        tk.Entry(row, textvariable=path_var, bg=C["panel2"], fg=C["text"], relief="flat",
                 insertbackground=C["text"], font=(self.th["family"], 9)).pack(side="left", fill="x", expand=True, ipady=3)
        row2 = tk.Frame(win, bg=C["bg"])
        row2.pack(fill="x", padx=16, pady=4)
        tk.Label(row2, text="ProgID", bg=C["bg"], fg=C["sub"], width=16, anchor="w",
                 font=(self.th["family"], 9)).pack(side="left")
        tk.Entry(row2, textvariable=prog_var, bg=C["panel2"], fg=C["text"], relief="flat",
                 insertbackground=C["text"], font=(self.th["family"], 9)).pack(side="left", fill="x", expand=True, ipady=3)
        note = tk.Label(win, text="示例：C:\\Program Files\\WPS Office\\ksolaunch.exe 或 KWPS.Application；"
                                  "留空则每次自动检测。", bg=C["bg"], fg=C["sub"], wraplength=700,
                        justify="left", font=(self.th["family"], 8))
        note.pack(anchor="w", padx=16, pady=(6, 10))

        def save_conn() -> None:
            connectors.save(self.cfg, path_var.get(), prog_var.get())
            save_config(self.cfg)
            self.log("Excel/WPS 连接器已保存；未安装时会在调用节点处明确报错。", "ok")
            win.destroy()

        self._btn(win, "取消", win.destroy, kind="ghost").pack(side="right", padx=(8, 16), pady=16)
        self._btn(win, "保存", save_conn, kind="primary").pack(side="right", pady=16)

    def _open_cache_cleaner(self, parent=None) -> None:
        C = theme.C
        from . import cache_cleaner
        win = tk.Toplevel(parent or self)
        win.title("清理缓存")
        win.configure(bg=C["bg"])
        win.geometry("640x460")
        win.transient(parent or self)
        labels = {"logs": "日志文字", "failures": "失败截图", "images": "商品主图",
                  "exports": "导出快照", "tmp": "临时文件", "img_search": "搜款主图"}
        body = tk.Frame(win, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=16, pady=(14, 6))
        tk.Label(body, text="只删可再生产物；商品库、跟品清单、回填结果、模型、配置不动。",
                 bg=C["bg"], fg=C["sub"], wraplength=580, justify="left",
                 font=(self.th["family"], 9)).pack(anchor="w", pady=(0, 8))
        vars_map = {}
        # 统计先建占位标签引用，后台 rglob 算完再回填文字，避免打开弹窗时主线程扫目录。
        stat_labels = {}
        for key, label in labels.items():
            v = tk.BooleanVar(value=True)
            vars_map[key] = v
            lb = tk.Checkbutton(body, text=f"{label}：统计中…",
                                variable=v, bg=C["bg"], fg=C["sub"], selectcolor=C["panel2"],
                                activebackground=C["bg"], activeforeground=C["text"],
                                anchor="w", font=(self.th["family"], 9))
            lb.pack(anchor="w", pady=2)
            stat_labels[key] = lb
        browser_var = tk.BooleanVar(value=False)
        bst_lb = tk.Checkbutton(body, text="浏览器 Cache / Code Cache：统计中…"
                                  "（不删登录资料，浏览器开着也能清）",
                                variable=browser_var, bg=C["bg"], fg=C["sub"],
                                selectcolor=C["panel2"],
                                activebackground=C["bg"], activeforeground=C["text"], anchor="w",
                                font=(self.th["family"], 9))
        bst_lb.pack(anchor="w", pady=(8, 2))

        def _fill_stats() -> None:
            try:
                st = cache_cleaner.stats()
                bst = cache_cleaner.browser_cache_stats()
            except Exception:
                st, bst = {}, {}
            def apply() -> None:
                if not win.winfo_exists():
                    return
                for key, lb in stat_labels.items():
                    s = st.get(key) or {}
                    lb.configure(text=f"{labels[key]}：{int(s.get('files', 0))} 个 / "
                                       f"{s.get('mb', 0)} MB / 最旧 {s.get('oldest_days', 0)} 天")
                bst_lb.configure(text=f"浏览器 Cache / Code Cache：{int(bst.get('files', 0))} 个 / "
                                      f"{bst.get('mb', 0)} MB（不删登录资料，浏览器开着也能清）")
            self.after(0, apply)

        threading.Thread(target=_fill_stats, name="cache-stats", daemon=True).start()
        days_row = tk.Frame(body, bg=C["bg"])
        days_row.pack(anchor="w", pady=(8, 0))
        tk.Label(days_row, text="保留最近天数", bg=C["bg"], fg=C["sub"],
                 font=(self.th["family"], 9)).pack(side="left")
        cur_days = (self.cfg.get("cache") or {}).get("keep_days") or cache_cleaner.DEFAULT_KEEP_DAYS
        try:
            cur_days = int(cur_days)
        except Exception:
            cur_days = cache_cleaner.DEFAULT_KEEP_DAYS
        if cur_days not in cache_cleaner.KEEP_DAYS_CHOICES:
            cur_days = cache_cleaner.DEFAULT_KEEP_DAYS
        days_var = tk.StringVar(value=str(cur_days))
        ttk.Combobox(days_row, textvariable=days_var,
                     values=[str(d) for d in cache_cleaner.KEEP_DAYS_CHOICES],
                     width=6, state="readonly", font=(self.th["family"], 9)
                     ).pack(side="left", padx=8, ipady=2)
        tk.Label(days_row, text="（超期的截图、文字日志、导出快照与历史记录自动清）",
                 bg=C["bg"], fg=C["sub"], font=(self.th["family"], 8)).pack(side="left")
        result = tk.Label(win, text="", bg=C["bg"], fg=C["sub"], wraplength=580, justify="left",
                          font=(self.th["family"], 9))
        result.pack(anchor="w", padx=16, pady=(8, 0))

        def do_clean() -> None:
            try:
                days = int(days_var.get())
            except Exception:
                days = cache_cleaner.DEFAULT_KEEP_DAYS
            if days not in cache_cleaner.KEEP_DAYS_CHOICES:
                days = cache_cleaner.DEFAULT_KEEP_DAYS
            cats = [k for k, v in vars_map.items() if v.get()]
            want_browser = bool(browser_var.get())
            # 扫描目录与删文件挪后台线程，避免大缓存目录 rglob 把主线程卡住；
            # 清理中按钮置忙，结果回主线程再写。
            result.configure(text="正在清理缓存…", fg=C["sub"])

            def work() -> None:
                try:
                    out = cache_cleaner.clean(cats, days=days)
                    db_out = cache_cleaner.clean_db_history(days)
                    db_rows = 0
                    for part in (db_out.get("selection") or {}, db_out.get("runs") or {}):
                        if isinstance(part, dict):
                            db_rows += sum(int(v) for v in part.values() if isinstance(v, (int, float)))
                    browser_note = ""
                    if want_browser:
                        try:
                            from .browser import browser
                            b = browser()
                            if b.running():
                                # 浏览器开着时走 WebView2 原生清理，避免文件被占用；不删 Cookie
                                br = b.clear_cache()
                                if br.get("ok"):
                                    out["mb"] = round(out.get("mb", 0) + br.get("freed_mb", 0), 1)
                                    browser_note = f"浏览器缓存释放 {br.get('freed_mb', 0)} MB（登录状态保留）。"
                                else:
                                    browser_note = "浏览器缓存清理失败：" + str(br.get("error") or br)
                            else:
                                br = cache_cleaner.clean_browser_cache()
                                out["deleted"] += br.get("deleted", 0)
                                out["mb"] = round(out.get("mb", 0) + br.get("mb", 0), 1)
                                browser_note = f"浏览器缓存释放 {br.get('mb', 0)} MB（登录状态保留）。"
                        except Exception as exc:
                            browser_note = f"浏览器缓存清理失败：{exc}"
                    self.cfg.setdefault("cache", {})["keep_days"] = days
                    db_note = f"；清理历史记录 {db_rows} 条" if db_rows else ""
                    text = (f"已删除 {out.get('deleted')} 个文件，释放 {out.get('mb')} MB{db_note}。\n"
                            + browser_note).strip()
                    fg = C["ok"] if "失败" not in browser_note else C["warn"]
                    self.after(0, lambda: (
                        result.configure(text=text, fg=fg),
                        self.log(f"手动清理缓存：{out.get('deleted')} 个文件 / {out.get('mb')} MB{db_note}；{browser_note}", "ok"),
                    ))
                except Exception as exc:
                    self.after(0, lambda: result.configure(
                        text=f"清理失败：{exc}", fg=C["warn"]))

            threading.Thread(target=work, name="cache-clean", daemon=True).start()

        self._btn(win, "关闭", win.destroy, kind="ghost").pack(side="right", padx=(8, 16), pady=14)
        self._btn(win, "开始清理", do_clean, kind="primary").pack(side="right", pady=14)

    # ------------------------------------------------------------ 数据 / 元素
    def show_data(self, rows):
        self.data_rows = rows
        cols = []
        for r in rows[:20]:
            if isinstance(r, dict):
                for k in r.keys():
                    if k not in cols:
                        cols.append(k)
        if not cols:
            cols = ["文本"]
        self.data_tree.delete(*self.data_tree.get_children())
        self.data_tree.configure(columns=cols, show="headings")
        for c in cols:
            self.data_tree.heading(c, text=str(c))
            self.data_tree.column(c, width=max(90, 620 // len(cols)), anchor="w")
        for r in rows[:300]:
            if isinstance(r, dict):
                self.data_tree.insert("", "end", values=[r.get(c, "") for c in cols])
            else:
                self.data_tree.insert("", "end", values=[r])
        self.bottom_nb.select(1)
        self.log(f"数据表格已更新：{len(rows)} 行 / {len(cols)} 列", "ok")

    def export_data(self):
        if not self.data_rows:
            messagebox.showinfo("提示", "还没有数据，先跑一次「提取屏幕数据(AI)」")
            return
        p = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")],
                                         initialfile=f"data_{time.strftime('%H%M%S')}.csv")
        if not p:
            return
        import csv

        rows = self.data_rows
        if rows and isinstance(rows[0], dict):
            cols = list(rows[0].keys())
            with open(p, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=cols)
                w.writeheader()
                w.writerows(rows)
        else:
            with open(p, "w", newline="", encoding="utf-8-sig") as f:
                csv.writer(f).writerows([[c] for c in rows])
        self.log(f"已导出 CSV：{p}", "ok")

    def open_selector_center(self):
        self._refresh_elements()
        selector_ui.open_window(self)

    def _refresh_elements(self):
        tree = getattr(self, "elem_tree", None)
        if tree is None:
            return
        for iid in tree.get_children():
            tree.delete(iid)
        items = self.elem_store.list()
        try:
            self.selector_store.sync_all(items)
        except Exception:
            pass
        for e in items:
            src = {"uia": "UIA", "ocr": "OCR", "coord": "坐标", "web": "网页"}.get(
                e.get("source"), "坐标")
            win = (e.get("window") or {}).get("title") or ""
            rect = e.get("rect") or [0, 0, 0, 0]
            where = win[:34] if win else f"({rect[0]},{rect[1]}) {rect[2] - rect[0]}×{rect[3] - rect[1]}"
            entry = self.selector_store.get(e["id"]) or {}
            health = {"healthy": "健康", "healed": "已自愈", "degraded": "失效",
                      "new": "待验证"}.get(str(entry.get("health") or "new"), "待验证")
            tree.insert("", "end", iid=e["id"], values=(e.get("name") or e["id"], src, health, where))
        if hasattr(self, "elem_hint"):
            self.elem_hint.configure(text=f"{len(items)} 个元素 · 选择器仓库自动自愈；双击列表插入点击")

    def _selected_element(self):
        if not hasattr(self, "elem_tree"):
            return None
        sel = self.elem_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "先在列表里选中一个元素")
            return None
        return self.elem_store.get(sel[0])

    def pick_element(self):
        self.log("3 秒后进入拾取模式：拖拽框选目标控件，Esc 取消", "ai")
        ep.start_pick(self, self._on_element_picked)

    def pick_web_element(self):
        self.log("网页拾取：内置浏览器会切到前台，点一下目标按钮/输入框即可，Esc 取消", "ai")
        ep.start_web_pick(self, self._on_element_picked)

    def _on_element_picked(self, item):
        self._refresh_elements()
        try:
            if self.elem_tree.exists(item["id"]):
                self.elem_tree.selection_set(item["id"])
                self.elem_tree.see(item["id"])
            self.bottom_nb.select(self.elem_tree.master.master)
        except Exception:
            pass
        self.elem_hint.configure(text=f"已拾取：{item.get('name')}（{item.get('source')}）")

    def delete_element(self):
        item = self._selected_element()
        if not item:
            return
        if not messagebox.askyesno("删除元素", f"确定删除「{item.get('name')}」？"):
            return
        self.elem_store.delete(item["id"])
        try:
            self.selector_store.delete(item["id"])
        except Exception:
            pass
        self._refresh_elements()
        self.log(f"已删除元素：{item.get('name')}", "warn")

    def test_element(self):
        item = self._selected_element()
        if not item:
            return
        try:
            if item.get("source") == "web":
                from .ops_std import web_locate
                entry = self.selector_store.get(item["id"]) or self.selector_store.ensure_from_element(item)
                r = web_locate({"selector_ref": entry.get("id") or item["id"],
                                "selector": (item.get("selector") or {}).get("css") or "",
                                "text": (item.get("selector") or {}).get("text") or "",
                                "url": (item.get("window") or {}).get("url") or ""})
                if not r.get("ok"):
                    raise RuntimeError(r.get("message") or "全部网页候选失效")
                messagebox.showinfo("定位成功",
                                    f"网页元素：{item.get('name')}\n"
                                    f"命中：{r.get('via')} · {r.get('detail') or ''}\n"
                                    f"首选候选：{entry.get('preferred') or '-'} · 健康度：{entry.get('health') or 'new'}")
                self.log(f"网页定位成功：{item.get('name')}", "ok")
                return
            from .yingdao_exec import _ctrl
            entry = self.selector_store.get(item["id"]) or self.selector_store.ensure_from_element(item)
            c = _ctrl({"window": item.get("window") or {}, "selector_ref": entry.get("id"),
                       "element": ep.selector_for_step(item)})
            r = c.BoundingRectangle
            messagebox.showinfo("定位成功",
                                f"控件：{c.Name or c.ClassName}\n矩形：[{r.left},{r.top},{r.right},{r.bottom}]\n"
                                f"首选候选：{entry.get('preferred') or '-'} · 健康度：{entry.get('health') or 'new'}")
            self.log(f"定位成功：{item.get('name')}", "ok")
        except Exception as e:
            messagebox.showerror("定位失败", f"没有找到该控件：{e}\n可重新拾取，或到「选择器仓库」重置/验证。")
            self.log(f"定位失败：{item.get('name')} {e}", "error")

    def insert_element_step(self, mode: str = "click"):
        item = self._selected_element()
        if not item:
            return
        try:
            if item.get("source") == "web":
                if mode == "input":
                    params = ep.web_input_step_params(item)
                    name = f"网页输入：{item.get('name')}"
                    step = Step(type="browser_input", name=name, params=params)
                else:
                    params = ep.web_click_step_params(item)
                    name = f"网页点击：{item.get('name')}"
                    step = Step(type="browser_click", name=name, params=params)
                self.wf.steps.append(step)
            elif item.get("source") == "uia":
                if mode == "input":
                    params = ep.input_step_params(item)
                    name = f"输入元素：{item.get('name')}"
                else:
                    params = ep.click_step_params(item)
                    name = f"点击元素：{item.get('name')}"
                step = Step(type="yingdao_run", name=name, params=params)
                self.wf.steps.append(step)
            else:
                c = ep.coord_click_params(item)
                typ = c.pop("type")
                step = Step(type=typ, name=f"坐标点击：{item.get('name')}", params=c)
                self.wf.steps.append(step)
                if mode == "input":
                    step2 = Step(type="type_text", name=f"键盘输入：{item.get('name')}",
                                 params={"text": ""})
                    self.wf.steps.append(step2)
                    step = step2
            self.sel_id = step.id
            self.render_steps()
            self.log(f"已插入：{step.name}（位置 {len(self.wf.steps)}）", "ok")
        except Exception as e:
            messagebox.showerror("插入失败", str(e))
            self.log(f"插入元素步骤失败：{e}", "error")

    def scan_elements(self):
        """保留旧 OCR 扫描入口：只写入日志，不再和可视化元素库混在一起。"""
        if not self.ocr.available:
            messagebox.showwarning("提示", "未安装 Tesseract OCR，无法扫描文字")
            return
        shot = capture()
        words = self.ocr.read(shot.image)
        self.log(f"OCR 扫描到 {len(words)} 个文字块；如需可回放的控件请用「可视化拾取」", "ok")

    def _refresh_images(self):
        self.img_list.delete(0, "end")
        self._img_paths = {}
        for d in (ROOT / "assets", ROOT / "runtime"):
            if not d.exists():
                continue
            for f in sorted(d.iterdir()):
                if f.suffix.lower() in (".png", ".jpg", ".jpeg"):
                    label = f"{d.name}/{f.name}"
                    self._img_paths[label] = f
                    self.img_list.insert("end", label)
        self.img_prev.configure(text="选中左侧图片查看预览", image="")
        self._img_thumb = None
        self.log(f"图像库：共 {len(self._img_paths)} 张模板图")

    def _preview_image(self, _e=None):
        sel = self.img_list.curselection()
        if not sel:
            return
        label = self.img_list.get(sel[0])
        path = self._img_paths.get(label)
        if not path:
            return
        try:
            im = Image.open(path)
            im.thumbnail((640, 260))
            self._img_thumb = ImageTk.PhotoImage(im)
            self.img_prev.configure(image=self._img_thumb, text="")
        except Exception as e:
            self.img_prev.configure(text=f"预览失败：{e}", image="")

    def add_error(self, idx, name, msg):
        self.err_tree.insert("", "end", values=(time.strftime("%H:%M:%S"), f"[{idx}] {name}", msg))
        self.bottom_nb.select(2)

    # ------------------------------------------------------------ 人工兜底
    def _ask_text_threadsafe(self, image, title, prompt):
        ev = threading.Event()
        payload = {"image": image, "title": title, "prompt": prompt, "ev": ev, "box": {}}
        self.q.put(("ask_text", payload))
        ev.wait(timeout=180)
        return payload["box"].get("value", "")

    def _confirm_threadsafe(self, title, prompt):
        """高风险步骤二次确认：必须由用户在 UI 明确点“是”。"""
        ev = threading.Event()
        payload = {"title": title, "prompt": prompt, "ev": ev, "box": {}}
        self.q.put(("confirm", payload))
        if not ev.wait(timeout=600):
            self.log("高风险确认超时，按拒绝处理", "warn")
            return False
        return bool(payload["box"].get("ok"))

    def open_debug_center(self):
        if self._debug_win is not None:
            try:
                if self._debug_win.winfo_exists():
                    self._debug_win.lift()
                    self._debug_win.focus_force()
                    return self._debug_win
            except Exception:
                pass
        self._debug_win = debug_ui.open_window(self)
        return self._debug_win

    def debug_pause(self):
        if not self.running:
            self.log("当前没有运行中的流程，不能暂停", "warn")
            return
        self.debug.request_pause()
        self.log("已请求暂停，将在下一步前停住", "warn")

    def debug_resume(self):
        self.debug.resume()
        self.log("继续执行", "ok")

    def debug_step(self):
        if not self.debug.state().get("paused"):
            self.log("先暂停到断点后，才能单步", "warn")
            return
        self.debug.step()
        self.log("单步执行下一步", "ok")

    def debug_stop(self):
        self.debug.stop()
        self.abort.set()
        self.log("已停止调试运行", "warn")

    def _refresh_history(self):
        try:
            rows = self.history.list(12)
        except Exception:
            rows = []
        try:
            self.hist_preview.delete(*self.hist_preview.get_children())
            for r in rows:
                self.hist_preview.insert(
                    "", "end", iid=str(r.get("id")),
                    values=(str(r.get("started") or "")[-19:], r.get("name"),
                            r.get("status"), r.get("next_index")))
        except Exception:
            pass

    def resume_run(self, run_id: str) -> bool:
        if self.running:
            messagebox.showinfo("续跑", "当前已有流程在运行，请先停止", parent=self)
            return False
        run = self.history.get(run_id)
        if not run:
            messagebox.showinfo("续跑", "找不到这条运行记录", parent=self)
            return False
        if run.get("status") == "done":
            messagebox.showinfo("续跑", "这条运行已经完成，无需续跑", parent=self)
            return False
        state = self.history.resume_state(run_id)
        if not state:
            messagebox.showinfo("续跑", "这条记录没有可用检查点", parent=self)
            return False
        path = run.get("path") or ""
        wf = None
        if path and Path(path).exists():
            try:
                wf = Workflow.load(path)
            except Exception as e:
                self.log("加载流程失败：" + str(e), "warn")
        if wf is None:
            if not messagebox.askyesno(
                    "续跑", "原流程文件不存在或读取失败。\n是否用当前画布里的流程结构，从失败步骤继续？",
                    parent=self):
                return False
            wf = self.wf
        self.wf = wf
        self.sel_id = None
        self.render_steps()
        key = run.get("trigger_key") or path or wf.name
        self.log(f"从第 {int(state.get('idx', 0)) + 1} 步续跑（运行 ID {run_id}）", "ok")
        self.act_run(resume_state=state, run_key=key)
        return True

    def resume_last_failed(self):
        rows = [r for r in self.history.list(30) if r.get("status") in ("failed", "stopped", "cancelled")]
        if not rows:
            messagebox.showinfo("续跑", "没有可续跑的失败记录", parent=self)
            return
        self.resume_run(str(rows[0]["id"]))

    def resume_selected_history(self):
        sel = self.hist_preview.selection()
        if not sel:
            self.resume_last_failed()
            return
        self.resume_run(str(sel[0]))

    def _dialog_ask(self, payload):
        C = theme.C
        win = tk.Toplevel(self)
        win.title(payload.get("title") or "需要确认")
        win.configure(bg=C["bg"])
        win.geometry("440x440")
        win.transient(self)
        win.grab_set()
        tk.Label(win, text=payload.get("prompt", ""), bg=C["bg"], fg=C["text"], wraplength=400,
                 justify="left", font=(self.th["family"], 9)).pack(padx=14, pady=(12, 6), anchor="w")
        img = downscale(payload["image"], 380)
        ph = ImageTk.PhotoImage(img)
        lab = tk.Label(win, image=ph, bg=C["bg"])
        lab.image = ph
        lab.pack(padx=14, pady=6)
        var = tk.StringVar()
        ent = tk.Entry(win, textvariable=var, bg=C["panel2"], fg=C["text"], relief="flat",
                       insertbackground=C["text"], font=(self.th["family"], 12), justify="center")
        ent.pack(fill="x", padx=14, pady=8, ipady=6)
        ent.focus_set()

        def ok(*_a):
            payload["box"]["value"] = var.get().strip()
            payload["ev"].set()
            win.destroy()

        row = tk.Frame(win, bg=C["bg"])
        row.pack(pady=8)
        self._btn(row, "确定", ok, kind="primary").pack(side="left", padx=6)
        self._btn(row, "跳过", lambda: (payload["ev"].set(), win.destroy())).pack(side="left", padx=6)
        ent.bind("<Return>", ok)

    # ------------------------------------------------------------ 调度
    def open_scheduler(self):
        scheduler_ui.open_scheduler(self)

    def oc_start(self):
        url = self.oc.start_http()
        self.oc.start_worker()
        if url:
            self.oc_state.configure(text=f"API {url}/api/health · worker 运行中", fg=theme.C["ok"])
            self.log(f"OpenCore 已启动：{url}", "ok")
        else:
            self.oc_state.configure(text="端口被占用，worker 已启动", fg=theme.C["warn"])
        self.oc_refresh()

    def oc_enqueue(self):
        if not self.wf.path:
            self.act_save()
            if not self.wf.path:
                return
        jid = self.oc.enqueue(self.wf.path, self.wf.name)
        self.log(f"已入队：{jid}", "ok")
        self.oc_refresh()

    def oc_refresh(self):
        try:
            self.jobs.delete(*self.jobs.get_children())
            for j in self.oc.jobs(20):
                self.jobs.insert("", "end", values=(str(j["created"])[-8:], j["name"], j["state"]))
            st = self.oc.stats()
            self.oc_state.configure(
                text=(f"worker {'运行中' if self.oc.worker_alive else '未启动'} · "
                      f"排队 {st.get('pending',0)} · 运行 {st.get('running',0)} · "
                      f"成功 {st.get('done',0)} · 失败 {st.get('failed',0)}"),
                fg=theme.C["ok"] if self.oc.worker_alive else theme.C["sub"])
        except Exception:
            pass

    # ------------------------------------------------------------ 日志 / 状态
    def log(self, msg, level="info"):
        if threading.current_thread() is not threading.main_thread():
            self.q.put(("log", msg, level))
            return
        self._enqueue_log(msg, level)

    def _enqueue_log(self, msg, level):
        self._log_buf.append((msg, level))
        if len(self._log_buf) > 200:
            self._flush_log()
            return
        if not self._log_flush_job:
            self._log_flush_job = self.after(30, self._flush_log)

    def _flush_log(self):
        self._log_flush_job = None
        if not getattr(self, "log_text", None):
            self._log_buf.clear()
            return
        batch = self._log_buf[:]
        self._log_buf.clear()
        if not batch:
            return
        try:
            self.log_text.configure(state="normal")
            stamp = time.strftime('%H:%M:%S')
            for msg, level in batch:
                self.log_text.insert("end", f"[{stamp}] {msg}\n", level)
            # 连续日志只安排一次滚动，避免每条日志都触发一次全量布局
            if not self._log_see_job:
                self._log_see_job = self.after(40, self._scroll_log)
            self.log_text.configure(state="disabled")
        except Exception:
            pass

    def _scroll_log(self):
        self._log_see_job = None
        try:
            # 只有"人本来就贴在底部"才自动跟随。以前无条件 see("end")，一边看日志一边
            # 往上滚会被每 40ms 拽回底部——手上的感觉就是"滑不动、卡卡的"。
            at_bottom = self.log_text.yview()[1] >= 0.999
            if at_bottom:
                self.log_text.see("end")
                # 长时间跑流水线时保留最近 1200 行，避免 Text 越来越重；
                # 只在底部裁剪，否则会把正在看的位置抽走
                lines = int(self.log_text.index("end-1c").split(".")[0])
                if lines > 1400:
                    self.log_text.delete("1.0", "201.0")
        except Exception:
            pass

    def _jank_context(self):
        """卡顿报告里写清"当时在哪"：页面名 + 日志行数 + 窗口尺寸。"""
        bits = []
        for name in ("_page", "current_page", "_tab", "active_tab"):
            val = getattr(self, name, None)
            if isinstance(val, str) and val:
                bits.append("%s=%s" % (name.strip("_"), val))
        with contextlib.suppress(tk.TclError):
            bits.append("窗口 %dx%d" % (self.winfo_width(), self.winfo_height()))
        with contextlib.suppress(tk.TclError):
            if getattr(self, "log_text", None) is not None:
                bits.append("日志 %s 行" % self.log_text.index("end-1c").split(".")[0])
        return " · ".join(bits)

    def set_status_right(self, text):
        try:
            self.status_hint.configure(text=text)
        except Exception:
            pass

    def _build_status(self):
        C = theme.C
        # 技术状态（模型档位 / OCR / 网关地址 / 引擎类型）不再在底部展示，
        # 控件对象保留以免刷新引用报错，仅不 pack 到界面。
        self.status_model = tk.Label(self.statusbar, text="", bg=C["panel"], fg=C["sub"],
                                     font=(self.th["family"], 9))
        self.status_ocr = tk.Label(self.statusbar, text="", bg=C["panel"], fg=C["sub"],
                                   font=(self.th["family"], 9))
        self.status_hint = tk.Label(self.statusbar, text="就绪", bg=C["panel"], fg=C["sub"],
                                    font=(self.th["family"], 9))
        self.status_hint.pack(side="left", padx=10)
        self.status_gateway = tk.Label(self.statusbar, text="", bg=C["panel"], fg=C["sub"],
                                       font=(self.th["family"], 9))

    def _refresh_status(self):
        C = theme.C
        prof = self.cfg.get("active_profile", "A")
        label = PROFILE_TITLES.get(prof) or (self.cfg.get("llm") or {}).get("_profile_label") or prof
        if self.llm.ready:
            self.status_model.configure(text=f"● {label} · {self.llm.model}", fg=C["ok"])
        else:
            self.status_model.configure(text=f"○ {label} 未就绪（检查端点/Key）", fg=C["warn"])
        if self._ocr_ready is None:
            self.status_ocr.configure(text="○ OCR 检测中…", fg=C["sub"])
        elif self._ocr_ready:
            self.status_ocr.configure(text=f"● OCR {self._ocr_engine}", fg=C["ok"])
        else:
            self.status_ocr.configure(text="○ OCR 未安装", fg=C["sub"])
        if getattr(self, "gateway_url", ""):
            self.status_gateway.configure(text=f"● 网关 {self.gateway_url}", fg=C["ok"])
        else:
            self.status_gateway.configure(text="○ 网关未启动", fg=C["sub"])

    def report_callback_exception(self, exc, val, tb):
        """Tk 回调异常不再只打到控制台，同时写入 crash.log，并把原因告诉用户。"""
        text = "".join(traceback.format_exception(exc, val, tb))
        # 窗口销毁后残留的定时器会抛 TclError（invalid command name 等），
        # 这是收尾噪音，不是用户操作出错：只落盘，不弹提示、不刷界面日志。
        quiet = isinstance(val, tk.TclError) and any(
            k in str(val) for k in ("invalid command name", "application has been destroyed",
                                    "can't invoke", "bad window path"))
        path = _write_crash("Tk 回调异常", text) if not quiet else ""
        if quiet:
            return
        try:
            self.log("界面回调异常：" + str(val) + ("（已写入 " + path + "）" if path else ""), "error")
        except Exception:
            pass
        # 不再静默：30 秒内只提示一次，避免同一个错误刷屏；界面本身不退出
        try:
            now = time.time()
            if now - getattr(self, "_last_crash_notice", 0) > 30:
                self._last_crash_notice = now
                friendly = _doctor.friendly_error(val) if _doctor is not None else str(val)
                self._append_chat("sys", "刚才有个界面操作出错了，程序没有退出。\n"
                                  f"原因：{friendly}\n"
                                  "可以点右上角「设置」→「一键自检修复」；详情已写进 runtime\\logs\\crash.log。")
        except Exception:
            pass

    def _poll(self):
        while True:
            try:
                item = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle_event(item)
            except Exception:
                try:
                    self.log("界面事件处理异常：" + traceback.format_exc(limit=1).replace("\n", " "), "error")
                except Exception:
                    pass
        # 后台降频：窗口不在前台时把轮询从 120ms 放到 320ms，事件涌进来立刻回 120ms。
        # 你要的“鼠标不在页面就保 60 帧、别偷偷占 CPU”，入口就在这里。
        try:
            on_front = self.state() != "iconic" and self.focus_displayof() is not None
        except Exception:
            on_front = True
        self.after(120 if on_front else 320, self._poll)

    def _handle_plan_ai(self, out: dict):
        status = out.get("status")
        if status == "clarify":
            self._pending_plan = {"text": getattr(self, "_plan_text", "")}
            qs = out.get("clarification") or []
            lines = ["先确认几件事，回我一句就行："] + [f"{i+1}. {q}" for i, q in enumerate(qs)]
            self._append_chat("bot", "\n".join(lines) if qs else (out.get("message") or "还需要补充信息"))
            self._pet_think("等你说清楚，我再生成草案")
            return
        if status == "ok":
            self._set_draft(out.get("steps") or [], out.get("summary") or "")
            self._pet_happy("流程草案已生成，看看要不要调参数")
            return
        if status == "refuse":
            self._append_chat("bot", out.get("message") or "这个请求我不能做。")
            self._pet_happy("这个我做不了，换个需求吧")
            return
        self._append_chat("bot", out.get("message") or "规划失败，请手动编排")
        self.log("规划失败，已降级为手动编排", "warn")

    def _handle_sidebar(self, out: dict):
        status = out.get("status")
        msg = out.get("message") or ""
        if out.get("compressed"):
            msg = "（早期对话已压缩，关键信息已保留）\n" + msg
        sug = out.get("suggestions") or []
        self._append_chat("bot", msg or ("助手暂时无法回答，可以继续手动操作画布" if status == "error" else ""))
        if status == "ok" and sug:
            self._show_suggestions(sug)
        self._chat_history.append({"role": "assistant", "content": msg[:400]})
        self._chat_history = self._chat_history[-40:]
        if status == "ok":
            self._pet_happy("回复好啦～ 还要再改点什么吗？")
        elif status == "refuse":
            self._pet_happy("这个请求被安全边界拦下了")

    def _show_suggestions(self, sug: List[dict]):
        """把建议动作画成真按钮；点击只是发起，执行还要过确认闸。"""
        C = theme.C
        frame = tk.Frame(self.chat, bg=C["panel2"], highlightbackground=C["line"], highlightthickness=1)
        tk.Label(frame, text="建议动作（点击后仍需确认，不会直接执行）", bg=C["panel2"], fg=C["sub"],
                 font=(self.th["family"], 9)).pack(anchor="w", padx=8, pady=(6, 2))
        row = tk.Frame(frame, bg=C["panel2"])
        row.pack(anchor="w", padx=6, pady=(0, 6))
        for s in sug[:4]:
            label = str(s.get("title") or s.get("action") or "执行")
            b = self._btn(row, label, lambda s=s: self._click_suggestion(s), kind="ghost", small=True)
            b.pack(side="left", padx=3)
            try:
                b.configure(highlightthickness=0)
            except Exception:
                pass
        self.chat.configure(state="normal")
        self.chat.window_create("end", window=frame)
        self.chat.insert("end", "\n")
        self.chat.configure(state="disabled")
        self.chat.see("end")
        self._chat_widgets.append(frame)
        self._chat_widgets = self._chat_widgets[-30:]

    def _click_suggestion(self, s: dict):
        label = str(s.get("title") or s.get("action") or "这条建议")
        if not messagebox.askyesno("确认执行",
                                   f"小莹建议：{label}\n\n执行会真的操作你的屏幕，确认继续？"):
            self.sidebar.gate.decide(s, confirmed=False)
            self._append_chat("bot", "已取消，不会执行。")
            return
        risky = is_risky_action(s)
        if risky and not messagebox.askyesno("二次确认",
                                            f"「{label}」涉及资金 / 提交 / 发送 / 删除，确认执行？"):
            self._append_chat("bot", "二次确认未通过，未执行。")
            self.log("AI 建议涉及高风险动作，被二次确认拦下", "warn")
            return
        out = self.sidebar.gate.decide(s, confirmed=True, risky=False)
        if not out.get("ok"):
            self._append_chat("bot", "未执行：" + str(out.get("message")))
            return
        step = action_to_step(s)
        if step is None:
            self._append_chat("bot", "这条建议只是提示，没有可执行的动作。")
            return
        self.log(f"M2-07 决策 + M2-08 确认通过：{label}", "ai")
        self._run_single_step(step, label)

    def _run_single_step(self, step_def: dict, label: str = ""):
        if self.running:
            self._append_chat("bot", "当前有流程在跑，等结束再执行这条。")
            return
        op = OP_MAP.get(step_def.get("type"))
        if not op:
            self._append_chat("bot", "这条动作没有对应指令，已拦下。")
            return
        p = dict(step_def.get("params") or {})
        for f in op.get("fields", []):
            p.setdefault(f["key"], f.get("default", ""))
        step = Step(type=op["type"], name=step_def.get("name") or op["name"], params=p)
        wf = Workflow(f"AI 建议：{label or step.name}")
        wf.steps = [step]
        self.abort.clear()
        self._set_running(True)
        ctx = self._make_ctx()

        def work():
            try:
                res = Runner(ctx).run(wf)
                r0 = (res.get("results") or [{}])[0]
                self.q.put(("chat", "bot",
                            f"「{label or step.name}」执行{'成功' if r0.get('ok') else '失败'}："
                            f"{r0.get('message') or ''}"))
            except Aborted:
                self.q.put(("chat", "bot", "已停止"))
            except Exception as e:
                self.q.put(("chat", "bot", f"执行异常：{e}"))
            finally:
                self.q.put(("running", 0))

        threading.Thread(target=work, daemon=True).start()

    def _handle_recovery(self, payload: dict):
        """失败诊断卡片：节点高亮 + 2 秒取消窗口；任何动作都不会自动执行。"""
        from .ai_recovery import ui_view
        rec = payload.get("rec") or {}
        step = payload.get("step")
        idx = int(payload.get("idx") or 0)
        view = ui_view(rec, step.display() if step is not None else "", idx)

        self.recovery_step_id = getattr(step, "id", None)
        self.render_steps()

        body = view["title"] + ("\n" + "\n".join(view["lines"]) if view["lines"] else "")
        self._append_chat("bot", body)

        C = theme.C
        frame = tk.Frame(self.chat, bg=C["panel2"], highlightbackground=C["err"], highlightthickness=1)
        tk.Label(frame, text="恢复建议（不会自动执行）", bg=C["panel2"], fg=C["err"],
                 font=(self.th["family"], 8, "bold")).pack(anchor="w", padx=8, pady=(6, 2))
        note = tk.Label(frame, text=("涉及资金/提交，必须人工确认" if view["risk"] == "high"
                                     else "确认后才执行，随时可取消"),
                        bg=C["panel2"], fg=C["sub"], font=(self.th["family"], 9))
        note.pack(anchor="w", padx=8)

        row = tk.Frame(frame, bg=C["panel2"])
        row.pack(anchor="w", padx=6, pady=(4, 2))
        btns = {}
        for act in view["actions"]:
            b = self._btn(row, act["label"], lambda a=act["action"]: self._recovery_do(
                a, step, view["need_human"], view["risk"]), kind="ghost", small=True)
            b.configure(state="disabled")
            b.pack(side="left", padx=3)
            btns[act["action"]] = b

        row2 = tk.Frame(frame, bg=C["panel2"])
        row2.pack(anchor="w", padx=6, pady=(0, 6))
        cd = tk.Label(row2, text="", bg=C["panel2"], fg=C["warn"], font=(self.th["family"], 9))
        cd.pack(side="left", padx=(2, 6))
        cancel = self._btn(row2, "取消", lambda: self._recovery_do("cancel", step,
                                                                  False, view["risk"]), kind="ghost", small=True)
        cancel.pack(side="left")

        self.chat.configure(state="normal")
        self.chat.window_create("end", window=frame)
        self.chat.insert("end", "\n")
        self.chat.configure(state="disabled")
        self.chat.see("end")
        self._chat_widgets.append(frame)
        self._chat_widgets = self._chat_widgets[-30:]

        delay = max(0, int(view.get("delay_ms") or 0))
        state = {"left": delay}

        def tick():
            try:
                if not frame.winfo_exists():
                    return
            except Exception:
                return
            left = state["left"]
            if left <= 0:
                cd.configure(text="可操作窗口已开启")
                for k, b in btns.items():
                    if k != "cancel":
                        b.configure(state="normal")
                return
            cd.configure(text=f"取消窗口 {left / 1000:.1f}s（现在只能取消）")
            state["left"] -= 200
            self.after(200, tick)

        tick()
        self.log(f"已生成失败诊断，节点高亮：{view['title']}", "warn")

    def _recovery_do(self, kind: str, step, need_human: bool = False, risk: str = "normal"):
        if kind == "cancel":
            self._append_chat("bot", "已取消恢复动作，流程保持暂停。")
            self._clear_recovery()
            return
        label = {"retry": "重试本步", "re_locate": "重新定位",
                 "rollback": "回滚", "human": "转人工"}.get(kind, kind)
        if need_human or risk == "high":
            if not messagebox.askyesno("人工确认", f"{label} 涉及高风险或需人工判断，确认执行？"):
                self._append_chat("bot", "未确认，流程保持暂停。")
                return
        if kind in ("retry", "re_locate"):
            if step is None:
                self._append_chat("bot", "找不到这一步，已转人工处理。")
                return
            self.log(f"按诊断建议执行：{label}", "warn")
            self._run_single_step({"type": step.type, "params": dict(step.params),
                                   "name": step.name}, label)
        elif kind == "human":
            self.log("已转人工：流程保持暂停，等待处理", "warn")
            self._append_chat("bot", "已转人工，流程保持暂停。处理完可以从这一步重新运行。")
        elif kind == "rollback":
            self._append_chat("bot", "回滚需要在画布手动调整，已转人工。")
            self.log("回滚建议已转人工", "warn")
        self._clear_recovery()

    def _clear_recovery(self):
        self.recovery_step_id = None
        try:
            self.render_steps()
        except Exception:
            pass

    def _handle_canvas_card(self, res: dict):
        status = res.get("status")
        if status == "ok" and res.get("card"):
            card = res["card"]
            before = card.get("before") or {}
            after = card.get("after") or {}
            lines = [
                "修改建议（还没生效）：",
                f"改前：{before.get('name') or '新增'} · {json.dumps(before.get('params') or {}, ensure_ascii=False)[:120]}",
                f"改后：{after.get('name') or card.get('new_step_type') or ''} · "
                f"{json.dumps(after.get('params') or card.get('patch') or {}, ensure_ascii=False)[:120]}",
                f"影响范围：后续 {card['impact']['later_nodes']} 个节点",
            ]
            if card.get("risk") == "high":
                lines.append("⚠ 高风险：这个节点涉及资金或对外发送，请仔细确认")
            lines.append("回复「确认修改」应用，或「取消」放弃。")
            self._pending_patch = {"suggestion": res}
            self._append_chat("bot", "\n".join(lines))
            self.log("生成画布修改建议卡片（未应用）", "ai")
            return
        if status == "clarify":
            self._append_chat("bot", (res.get("message") or "") + "\n" +
                              "\n".join(f"- {q}" for q in (res.get("clarification") or [])))
            return
        if status == "refuse":
            self._append_chat("bot", res.get("message") or "这个修改我不能做。")
            return
        self._append_chat("bot", res.get("message") or "无法理解这条修改指令，请手动编辑节点。")

    def _handle_event(self, item):
        kind = item[0]
        if kind == "log":
            self.log(item[1], item[2])
        elif kind == "ocr_state":
            ok, engine, err = item[1]
            self._ocr_ready = bool(ok)
            self._ocr_engine = str(engine or "")
            try:
                self._refresh_status()
            except Exception:
                pass
            if not ok:
                self.log("未检测到可用的 OCR 引擎：文字类指令需要配置大模型兜底"
                         + (f"（{err}）" if err else ""), "warn")
            else:
                self.log(f"OCR 就绪：{self._ocr_engine}", "ok")
        elif kind == "pull_models":
            self._pull_model_async(item[1])
        elif kind == "chat":
            self._append_chat(item[1], item[2])
            if item[1] == "bot":
                self._pet_happy("回复好啦～ 还要再改点什么吗？")
        elif kind == "plan":
            self._apply_plan(item[1])
            self._pet_happy("流程草案已生成，看看要不要调参数")
        elif kind == "plan_ai":
            self._handle_plan_ai(item[1])
        elif kind == "sidebar":
            self._handle_sidebar(item[1])
        elif kind == "action_result":
            r = item[1] or {}
            msg = str(r.get("message") or ("执行完成" if r.get("ok") else "执行失败"))
            files = r.get("files") or []
            if files:
                msg += "\n文件：" + "\n".join(str(x) for x in files[:6])
            self._append_chat("bot", msg)
            self.log("一句话执行：" + ("完成" if r.get("ok") else "失败"), "ok" if r.get("ok") else "error")
        elif kind == "canvas_card":
            self._handle_canvas_card(item[1])
        elif kind == "recovery":
            self._handle_recovery(item[1])
        elif kind == "ask_text":
            self._dialog_ask(item[1])
        elif kind == "confirm":
            payload = item[1]
            payload["box"]["ok"] = messagebox.askyesno(
                payload.get("title") or "高风险操作确认",
                payload.get("prompt", "") + "\n\n此操作可能产生真实副作用，确认执行吗？",
                parent=self)
            payload["ev"].set()
        elif kind == "debug_state":
            s = item[1]
            try:
                if s.get("paused"):
                    txt = f"已暂停 · 第 {s.get('index_1')} 步 · {s.get('step_name')}"
                    fg = theme.C["warn"]
                elif s.get("stopped"):
                    txt, fg = "调试已停止", theme.C["err"]
                elif s.get("enabled"):
                    txt = f"调试运行中 · 第 {s.get('index_1')} 步"
                    fg = theme.C["ok"]
                else:
                    txt, fg = "断点调试未启动 · 运行历史持久化在 runtime/run_history.db", theme.C["sub"]
                self.debug_state.configure(text=txt, fg=fg)
            except Exception:
                pass
        elif kind == "history_refresh":
            self._refresh_history()
        elif kind == "data":
            self.show_data(item[1])
        elif kind == "error":
            self.add_error(*item[1])
        elif kind == "running":
            self._set_running(bool(item[1]))
            if item[1]:
                self._pet_think("流程跑起来了，小莹盯着日志…")
            else:
                self._pet_happy("跑完啦～ 结果在下面页签里")
        elif kind == "agent_state":
            self.agent_state.configure(text=item[1][0], fg=item[1][1])
        elif kind == "remote":
            self._handle_remote(item[1])
        elif kind == "browser":
            self._handle_browser_event(item[1])
        elif kind == "fastmoss_panel":
            self._handle_fastmoss_panel_event(item[1])


def main():
    import datetime

    # Windows 高 DPI：声明系统 DPI 感知，避免 125%/150% 下整窗被系统拉伸发虚
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

    def _global_hook(exc_type, exc_value, exc_tb):
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        _write_crash("未捕获异常", text)
        try:
            if _doctor is not None:
                _doctor.report_crash("未捕获异常", text)
        except Exception:
            pass
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    sys.excepthook = _global_hook

    def boot(msg: str) -> None:
        try:
            logdir = ROOT / "runtime" / "logs"
            logdir.mkdir(parents=True, exist_ok=True)
            with open(logdir / "ui_boot.log", "a", encoding="utf-8") as f:
                f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
        except Exception:
            pass

    boot("main start")
    app = App()
    boot("App built")
    app.withdraw()
    boot("App withdrawn")
    try:
        from .selection_ui import open_workbench
        app._workbench = open_workbench(app)
        app._workbench.withdraw()
        boot("workbench built state=" + str(app._workbench.wm_state()))
        app._hide_splash()
    except Exception as exc:
        boot("workbench failed: " + repr(exc))
        app._hide_splash()
        try:
            app.destroy()
        except Exception:
            pass
    # 全局快捷键：绑定挂在根窗口上，工作台/设置弹窗都吃得到；设置里改完再 install 一次热重载。
    try:
        from . import hotkeys
        hotkeys.install(app, app.cfg)
        boot(hotkeys.summary())
    except Exception as exc:
        boot("hotkeys failed: " + repr(exc))

    def _audit_buttons() -> None:
        """启动后体检一遍按钮：没人接线的接上兜底，点了至少有一声反馈 + 一条日志。"""
        try:
            from . import button_audit

            dead = button_audit.wire(app, on_hit=lambda _t: app.bell())
            boot(button_audit.summary(dead))
        except Exception as exc:
            boot("button audit failed: " + repr(exc))

    try:
        app.after(2200, _audit_buttons)
    except Exception as exc:
        boot("button audit schedule failed: " + repr(exc))

    def _auto_weekly() -> None:
        """报告周期到了就补一份周报。

        以前周报要人记得点，实际上没人记得——断更三个月也不会有提示。
        这里只在「本周期内还没生成过」时补一次，后台线程写盘，不拖慢启动。
        """
        try:
            from . import weekly

            days = int((app.cfg.get("reports") or {}).get("days") or 7)
            if not weekly.stale(days):
                return
            out = weekly.write(days=days)
            app.log(f"周报已自动补生成 · 近 {days} 天：{out}" if out
                    else "周报自动生成失败：写盘没成功", "info" if out else "warn")
        except Exception as exc:
            boot("auto weekly failed: " + repr(exc))

    try:
        import threading
        threading.Thread(target=_auto_weekly, daemon=True, name="auto-weekly").start()
    except Exception as exc:
        boot("auto weekly schedule failed: " + repr(exc))
    boot("mainloop enter")
    app.mainloop()


if __name__ == "__main__":
    main()








