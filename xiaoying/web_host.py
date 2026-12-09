"""业务页 WebView2 宿主：在独立 STA 线程里建 WinForm，把控件窗口 SetParent 进 Tk 画布。

- Tk 主线程照旧跑，完全不碰 WinForms（避 STA/MTA 冲突）
- 控件创建后用 SetParent 嵌进 Tk 的 HWND，SetWindowPos 跟随 Tk 画布位置/尺寸
- 通信：host 线程从队列取命令（导航/JS/尺寸/隐藏），结果经 ready_cb 转回 Tk 线程
- 加载 https://xiaoying.web/shell.html（虚拟域名映射本地 docs 目录，零外网依赖）
"""
import ctypes
from ctypes import wintypes
import json
import os
import queue
import re
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Dict

_APP_DIR = Path(__file__).resolve().parent.parent
_LIB = _APP_DIR / "py" / "Lib" / "site-packages" / "webview" / "lib"
_NATIVE = _LIB / "runtimes" / "win-x64" / "native"
if _NATIVE.exists():
    os.environ["PATH"] = str(_NATIVE) + os.pathsep + os.environ.get("PATH", "")
    if str(_NATIVE) not in sys.path:
        sys.path.append(str(_NATIVE))

_USER32 = ctypes.windll.user32
_GWL_STYLE = -16
_WS_CHILD = 0x40000000
_WS_VISIBLE = 0x10000000
# 默认也写文件：这轮查空闲占用时因为没有默认日志，全程只能靠猜。
# 仍可用 XIAOYING_WEB_HOST_LOG 指到别处；_log() 自带 1MB 轮转，不会长大。
_LOG_PATH = Path(os.environ.get("XIAOYING_WEB_HOST_LOG") or
                  (_APP_DIR / "runtime" / "logs" / "web_host.log"))


_LOG_MAX = 1 << 20  # 1MB，超了滚一次，避免长期运行把日志滚成几百 MB


# 调试开关：XIAOYING_WEB_MSGLOG=1 时把网页发来的每条消息记一行
_MSGLOG = os.environ.get("XIAOYING_WEB_MSGLOG") == "1"
# 闸门判据排查开关：把每一轮的 shown/vis/iconic/fg/cov/away 打出来，
# 否则"该暂停却没暂停"这种事只能靠猜（本轮就被它坑了两次）。
_GATE_DEBUG = os.environ.get("XIAOYING_IDLE_DEBUG") == "1"


def _log(msg: str) -> None:
    try:
        if _LOG_PATH:
            # 轮转：只留当前 + 一份 .1，防止日志无限增长拖慢磁盘
            try:
                if _LOG_PATH.exists() and _LOG_PATH.stat().st_size > _LOG_MAX:
                    old = _LOG_PATH.with_suffix(_LOG_PATH.suffix + ".1")
                    try:
                        old.unlink()
                    except Exception:
                        pass
                    _LOG_PATH.rename(old)
            except Exception:
                pass
            with open(_LOG_PATH, "a", encoding="utf-8") as f:
                f.write(time.strftime("[%H:%M:%S] ") + msg + "\n")
    except Exception:
        pass


def warmup_runtime() -> None:
    """进程启动主线程预热：装配 pythonnet clr 运行时并挂 WebView2 程序集。

    pythonnet 3.x 的 clr 是懒加载模块；首个 STA 工作线程若在 clr 尚未装配完成时
    import，会拿到半成品模块，AddReference 之后 System 命名空间并未注册，
    导致 `from System.Drawing/Windows.Forms import` 抛 ModuleNotFoundError，
    整条 WebHost 构建失败、第二实例起不来。在任何 WebHost 线程启动前，于主线程
    跑一次装配，全局 clr 即完成初始化，后续线程都拿到完整模块。异常吞掉，
    交回 _entry 原有的构建失败兜底。
    """
    try:
        import clr  # noqa: F401
        clr.AddReference(str(_LIB / "Microsoft.Web.WebView2.Core.dll"))
        clr.AddReference(str(_LIB / "Microsoft.Web.WebView2.WinForms.dll"))
        from System.Drawing import Color as _SDColor  # noqa: F401
        from System.Windows.Forms import Form as _SDForm  # noqa: F401
    except Exception as exc:
        from . import swallow
        swallow.note("web_host.warmup_runtime", exc)


def _normalize_url(url: str) -> str:
    """地址栏输入 → 可导航 URL；不像域名（无点/无协议）返回空串，不做搜索跳转。"""
    s = str(url or "").strip()
    if not s:
        return ""
    if "://" not in s:
        if re.match(r"^[\w.-]+\.[a-z]{2,}", s):
            s = "https://" + s
        else:
            return ""
    return s


# 空闲时喂给页面的两段脚本：只暂停动画与 rAF，不改任何样式与数据。
# 暂停：CSS 动画挂起 + requestAnimationFrame 改为排队（ECharts 动效、
# 滚动播报、光标轨迹都跑在 rAF 上）+ 把 document 伪装成切到后台，
# 让页面里判断 document.hidden 的定时器自己收敛。
_PAUSE_JS = """
(function(){
 try{
  if(window.__xyIdle){return;}
  window.__xyIdle=1;
  var st=document.createElement('style');
  st.id='__xyIdleStyle';
  st.textContent='*,*::before,*::after{animation-play-state:paused !important;' +
                 '-webkit-animation-play-state:paused !important}';
  (document.head||document.documentElement).appendChild(st);
  if(window.requestAnimationFrame && !window.__xyRafReal){
    window.__xyRafReal=window.requestAnimationFrame;
    window.__xyRafCancelReal=window.cancelAnimationFrame;
    window.__xyRafQueue=[];
    window.__xyRafIds={};
    window.__xyRafSeq=1;
    window.requestAnimationFrame=function(cb){
      var id=window.__xyRafSeq++;
      window.__xyRafQueue.push(cb);
      window.__xyRafIds[id]=window.__xyRafQueue.length-1;
      return id;
    };
    // 必须一起打桩：只桩 rAF 不桩 cancel，页面本来要取消的回调会在恢复时
    // 被重新排上，凭空多出几条动画循环（实测把空闲 GPU 从 6.8% 顶到 25.3%）。
    window.cancelAnimationFrame=function(id){
      var i=window.__xyRafIds[id];
      if(i!==undefined){
        window.__xyRafQueue[i]=null;
        delete window.__xyRafIds[id];
      }
    };
  }
  try{
   Object.defineProperty(document,'hidden',{configurable:true,get:function(){return true;}});
   Object.defineProperty(document,'visibilityState',{configurable:true,get:function(){return 'hidden';}});
   document.dispatchEvent(new Event('visibilitychange'));
  }catch(e){}
 }catch(e){}
})();
"""

# 恢复：把样式和 rAF 原样还回去，排队里的回调重新排一次，动画无缝接上。
_RESUME_JS = """
(function(){
 try{
  if(!window.__xyIdle){return;}
  window.__xyIdle=0;
  var st=document.getElementById('__xyIdleStyle');
  if(st&&st.parentNode){st.parentNode.removeChild(st);}
  if(window.__xyRafReal){
    window.requestAnimationFrame=window.__xyRafReal;
    if(window.__xyRafCancelReal){window.cancelAnimationFrame=window.__xyRafCancelReal;}
  }
  var q=window.__xyRafQueue||[];
  window.__xyRafQueue=[];
  window.__xyRafIds={};
  for(var i=0;i<q.length;i++){
    if(q[i]){try{window.requestAnimationFrame(q[i]);}catch(e){}}
  }
  try{
   delete document.hidden;
   delete document.visibilityState;
   document.dispatchEvent(new Event('visibilitychange'));
  }catch(e){}
 }catch(e){}
})();
"""


# 求值回传：宿主执行一段 JS，把返回值 JSON 序列化后 postMessage 回 Tk，按请求 id 配对。
# body 兼容两种写法：函数体内 return 语句（STATE_JS 风格），或自执行 IIFE 表达式
# （selection_pipeline 各 _JS_* 风格）。先按函数体包裹取值；拿不到（IIFE 作为表达式
# 语句结果被丢弃）再兜底把 body 当表达式 eval，两种都能回传到返回值。异常也回一条 ok:false。
_EVAL_JS = """
(function(){
 try{
  var __r;
  try {
   __r = (function(){
__BODY__
   })();
  } catch(__e1) { __r = undefined; }
  if (typeof __r === 'undefined') {
   try { __r = eval(__BODY__); } catch(__e2) { __r = undefined; }
  }
  var __d = JSON.stringify(__r === undefined ? null : __r);
  window.chrome.webview.postMessage({__eval: __RID__, ok: true, data: __d});
 }catch(__e){
  var __m = String((__e && __e.message) || __e);
  window.chrome.webview.postMessage({__eval: __RID__, ok: false, err: __m});
 }
})();
"""


# 外部页面常驻心跳：壳页(shell.html)自带 3s hb，但第二实例导航到外部站点后，
# 新文档不带壳页脚本，宿主 20s 收不到 hb 会误判渲染假死并重载，打断首屏加载。
# 每个新文档注入这段判重心跳，外部页也按 3s 回 hb（隐藏时跳过）。
_HB_JS = r"""
(function(){
 if(window.__xyHbOn){return;}
 window.__xyHbOn = true;
 function sendHb(){
  try{
   if(document.hidden){return;}
   if(window.chrome && window.chrome.webview){window.chrome.webview.postMessage('hb');}
  }catch(e){}
 }
 sendHb();
 setInterval(sendHb, 3000);
 document.addEventListener('visibilitychange', sendHb);
})();
"""


# 本机 pythonnet 绑定下 TrySuspend 必抛 0x8007139F，试过就记下来，别反复刷异常
_SUSPEND_BORN_DEAD = False


def _suspend(core, has_ctrl: bool = True) -> str:
    """挂起 WebView2 的整条渲染管线，返回实际走的路径，方便对着日志核。

    实测过三种做法：Controller.IsVisible 在这套 pythonnet 绑定下取不到对象；
    把子窗口 SW_HIDE 掉 GPU 一点不动；只往页面里挂 CSS/rAF 也只省 2.4 个百分点，
    而最小化能省 20 个——差的都在合成侧。SDK 1.0.1443 起官方给了
    TrySuspendAsync/Resume，正是"看不见的网页不该干活"的开关。
    Application 是 _build 里的局部名，这里必须自己导入，否则 NameError 静默失效。
    """
    if core is None:
        return "无 core"
    if os.environ.get("XIAOYING_IDLE_SUSPEND", "1").strip() == "0":
        return "仅页面动画"
    if not has_ctrl:
        # Controller 在这套 pythonnet 绑定下拿不到（日志里一直是 ctrl=False），
        # 这时调 TrySuspendAsync 必抛 "control is disposed"，除了刷 30 行异常
        # 没有任何收益；页面级的两道闸（CSS 动画 + rAF 排队）已经生效。
        return "仅页面动画(控制器不可用)"
    global _SUSPEND_BORN_DEAD
    if _SUSPEND_BORN_DEAD:      # 实测这条路在本机绑定下必炸，试一次就不再刷日志
        return "仅页面动画"
    try:
        if not hasattr(core, "TrySuspendAsync"):
            _SUSPEND_BORN_DEAD = True
            return "仅页面动画"
        from System.Windows.Forms import Application
        _pump_task(core.TrySuspendAsync(), 600, Application.DoEvents, "suspend")
        # _pump_task 自己把异常吞了并记一行日志（实测 TrySuspend 首次调用会抛
        # 0x8007139F "状态不是执行请求操作的正确状态"），所以不能凭"没抛异常"
        # 就当挂起成功——必须回读 IsSuspended 确认，否则恢复时会对没挂起的
        # 实例调 Resume，白白再炸一次。
        try:
            if bool(core.IsSuspended):
                return "TrySuspendAsync"
            _SUSPEND_BORN_DEAD = True
            return "仅页面动画(挂起未生效)"
        except Exception:
            return "TrySuspendAsync(无法回读)"
    except Exception:
        _SUSPEND_BORN_DEAD = True
        _log("suspend 失败 " + traceback.format_exc(limit=1))
        return "仅页面动画"


def _resume(core, way: str) -> None:
    """只恢复真正挂起过的实例；Resume 是同步方法，不用泵消息。"""
    if not core or not str(way).startswith("TrySuspendAsync"):
        return
    try:
        core.Resume()
    except Exception:
        _log("resume 失败 " + traceback.format_exc(limit=1))


def _force_repaint(hwnd: int) -> None:
    """让宿主窗口连同里面的 WebView2 子窗口立刻重画一遍。

    reparent（把网页窗口塞进 Tk 画布）和尺寸变更之后，Chromium 那块 DC 会保持
    上一帧的画面不动，直到下一次交换链重建——实测能僵 1 秒以上，用户看到的就是
    "窗口出来了但里面一片空"。RDW_ALLCHILDREN 会把真正的 WebView2 HWND 一起带上。
    """
    if not hwnd:
        return
    try:
        _USER32.RedrawWindow(hwnd, None, None, 0x0185)   # INVALIDATE|ERASE|ALLCHILDREN|UPDATENOW
        _USER32.UpdateWindow(hwnd)
    except Exception:
        pass


def _raise_child(hwnd: int) -> None:
    """把网页子窗口提到兄弟窗口最上层并强制出帧。

    Tk 的画布是在宿主编好之后才创建的，窗口 z 序上画布压在网页子窗口上面，
    画布又整块刷成深底——所以在"提到顶层"之前，屏幕上是看不见网页的，只看见
    一块深色画布。以前这次提升要等到 ready 之后由 show() 发出，于是有一段
    "窗口出来了、里面空的"时间。挂父就提升，页面画好即见。
    """
    if not hwnd:
        return
    try:
        _USER32.ShowWindow(hwnd, 5)                                    # SW_SHOW
        _USER32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0013)              # HWND_TOP|NOMOVE|NOSIZE|NOACTIVATE
        _force_repaint(hwnd)
    except Exception:
        pass


def _wake_visible(wv) -> None:
    """把"我现在可见了"这件事明确告诉 Chromium。

    实测：宿主的 Form 是在屏幕外 -32000 建好并跑完创建流程的，Chromium 判定它
    隐藏后就不再出帧。之后我们只是 SetParent + SetWindowLong 挂进 Tk 画布，
    WinForms 的可见性属性没变，Chromium 收不到可见性变化，于是一直拿着一块
    空 DC，直到某个偶然事件（时钟刷新、鼠标进入）才出第一帧——用户看到的就是
    "窗口出来了，里面空白一秒多"。这里用控件自身的 Visible 翻一次，触发器会
    把可见性重新推给 WebView2。
    """
    if wv is None:
        return
    try:
        wv.Visible = False
        wv.Visible = True
    except Exception:
        pass


def _covered(a, b) -> float:
    """前台窗口 b 盖住窗口 a 的面积比例（0~1）。"""
    try:
        ra = ctypes.wintypes.RECT()
        rb = ctypes.wintypes.RECT()
        if not _USER32.GetWindowRect(a, ctypes.byref(ra)):
            return 1.0
        if not _USER32.GetWindowRect(b, ctypes.byref(rb)):
            return 0.0
        aw = max(1, ra.right - ra.left)
        ah = max(1, ra.bottom - ra.top)
        ix = max(0, min(ra.right, rb.right) - max(ra.left, rb.left))
        iy = max(0, min(ra.bottom, rb.bottom) - max(ra.top, rb.top))
        return (ix * iy) / float(aw * ah)
    except Exception:
        return 1.0


def _pump_task(task, timeout_ms: int, do_events, label: str = "") -> None:
    """STA 线程上等待 WinRT 异步任务**必须边泵消息边等**。

    直接 task.Wait() 会把 STA 线程堵死，WebView2 的完成回调投递到该线程的消息队列后
    没人处理，只能一路等到超时（实测白白多花 35~45 秒）。这里改成 DoEvents 轮询。
    """
    t0 = time.time()
    limit = max(1.0, timeout_ms / 1000.0)
    while True:
        try:
            if task.IsCompleted:
                break
        except Exception:
            break
        if time.time() - t0 > limit:
            _log(f"{label} 等超时 {limit:.0f}s")
            break
        try:
            do_events()
        except Exception:
            pass
        time.sleep(0.004)
    try:
        err = task.Exception
    except Exception:
        err = None
    if err:
        # 只记首行：完整堆栈有 30 行，每条都写会把日志冲爆，也拖慢 STA 线程
        first = str(err).strip().splitlines()[0][:160] if str(err).strip() else "unknown"
        _log(f"{label} 任务异常 {first}")


def _fps_cap() -> int:
    """网页侧帧率上限：跟 Tk 侧统一到「操作 90 / 空闲 60」的策略。

    以前默认 120（本机 180Hz 面板能跑满），但网页动效不受 Tk 节拍闸管辖，
    两边不一致时拖窗口会有"网页比界面快一截"的错位感；90 也和 XIAOYING_WEB_FPS
    的实测结论一致。需要临时对比可用 XIAOYING_WEB_FPS 覆盖。
    """
    try:
        n = int(str(os.environ.get("XIAOYING_WEB_FPS") or "").strip() or 90)
    except Exception:
        return 90
    return max(24, min(240, n))

class WebHost:
    """用法：
        host = WebHost(tk_widget, docs_dir, storage_dir)
        host.start()
        ok, err = host.wait_ready()
        host.navigate(url) / host.js(script) / host.resize(x, y, w, h)
        host.hide() / host.show() / host.stop()
    """

    def __init__(self, tk_widget, docs_dir: Path, storage_dir: Path,
                 webview2_runtime: Path | None = None, ready_cb=None,
                 on_message=None, vhost: str = "xiaoying.web",
                 entry: str = "shell.html", start_url: str | None = None,
                 cdp_port=None, with_toolbar: bool = False, enable_probe: bool = False):
        self.tk_widget = tk_widget
        # 是否注入店铺旁听探针（第二实例浏览器视图需要；主壳业务页不需要）
        self._enable_probe = bool(enable_probe)
        # 是否在顶部带浏览器工具条（后退/前进/刷新/主页/地址栏）；主壳业务页不开
        self._with_toolbar = bool(with_toolbar)
        # 工具条控件引用：地址框、前后按钮，导航事件回写/置灰用
        self._addr_box = None
        self._back_btn = None
        self._fwd_btn = None
        # 首屏地址：给外部网址时跳过本地 entry，省一次白屏
        self.start_url = start_url
        # CDP 端口：None 跟随 XIAOYING_CDP_PORT 环境变量；0 表示这个实例绝不开端口
        # （同一进程里两个 WebView2 抢同一个调试端口会让后启动那个直接起不来）
        self.cdp_port = cdp_port
        self.docs_dir = Path(docs_dir)
        self.storage_dir = Path(storage_dir)
        self.runtime = webview2_runtime
        self.vhost = vhost
        self.entry = entry
        self.ready_cb = ready_cb  # ready_cb(success: bool, error: str)
        self.on_message = on_message  # on_message(str)，已在 Tk 线程回调
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._ok = False
        self._error = ""
        self._stopped = False
        self._child_hwnd = 0
        self._form_hwnd = 0
        self._wv_hwnd = 0
        # 渲染层心跳：JS 每秒 postMessage('hb')。渲染进程被挂死（不报错、不退出）
        # 时窗口会白着/冻住，靠心跳发现后自动重载，不用用户重开软件。
        self._last_hb = time.time()
        self._visible = False
        self._reload_n = 0
        self._hb_giveup = False
        self._ctrl = None
        self._hb_limit = float(os.environ.get("XIAOYING_HB_RELOAD_SEC", "20"))
        # 空闲渲染闸门。实测：大屏在前台时空闲 GPU 33~35%（连续 90 秒不碰
        # 也是这个数），只杀掉它那一个 WebView2 进程就掉到 6.1%，Tk 侧降到
        # 60 帧根本管不到网页合成，故单独设闸。XIAOYING_IDLE_RENDER=0 可关。
        self._idle_render = os.environ.get("XIAOYING_IDLE_RENDER", "1").strip() != "0"
        self._occl_since = 0.0
        self._render_paused = False
        self._gate_chk = 0.0
        self._back_since = 0.0
        # 导航完成时序：新页未加载完前，回灌数据的 JS 先排队，NavigationCompleted
        # 回调里再 flush，避免注入打在旧页 / 空白页上被页面初始化覆盖。
        self._nav_done = False
        self._pending_js: list = []
        # 首帧闸：WebView2 在页面第一次画完之前整块是纯白，先别露出来，
        # 等 NavigationCompleted 再 ShowWindow，期间露出的是 Tk 的深底画布。
        self._paint_ready = False
        self._want_show = False
        # 求值回传：req_id -> on_result 回调（Tk 线程），结果经消息桥按 id 配对
        self._eval_seq = 0
        self._eval_pending: dict = {}
        # 上传：文件选择框待注入的本地路径；下载：最近下载记录（最多 50 条）
        self._pending_uploads: list = []
        self._downloads: list = []
        # 宿主侧同步命令结果（截图 / Cookie），Event 配对
        self._last_cookies: Dict[str, Any] = {}
        self._last_shot: Dict[str, Any] = {}


    # ---------- 线程安全 API ----------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._entry, name="webview-host", daemon=True)
        self._thread.start()

    def wait_ready(self, timeout: float = 45.0) -> tuple[bool, str]:
        self._ready.wait(timeout)
        return self._ok, self._error

    def navigate(self, url: str) -> None:
        self._q.put(("nav", url))

    def back(self) -> None:
        """历史后退（无可后退页面时宿主侧静默忽略）。"""
        self._q.put(("back", None))

    def forward(self) -> None:
        """历史前进（无可前进页面时宿主侧静默忽略）。"""
        self._q.put(("forward", None))

    def reload(self) -> None:
        """刷新当前页。"""
        self._q.put(("reload", None))

    def js(self, body: str) -> None:
        self._q.put(("js", body))

    def js_when_ready(self, body: str) -> None:
        """导航完成后再执行的 JS：页面未就绪时先排队，就绪回调里 flush。"""
        self._q.put(("js_deferred", body))

    def eval_script(self, body: str, on_result=None) -> int:
        """异步执行一段 JS 并取回返回值。

        body 是 JS 片段（IIFE 内 return 出来的值会被序列化回传）；
        on_result(payload) 在 Tk 线程回调，payload = {"ok":bool,"result":Any,"error":str}。
        返回请求 id；不需要回调可省略 on_result。
        """
        self._eval_seq = (self._eval_seq + 1) & 0x7FFFFFFF
        rid = self._eval_seq
        if on_result is not None:
            self._eval_pending[rid] = on_result
        self._q.put(("eval", (rid, str(body or ""))))
        return rid

    def eval_script_sync(self, body: str, timeout: float = 10.0) -> dict:
        """同步等待 eval 结果。只能在工作线程调用，别堵 Tk 主线程。"""
        done = threading.Event()
        out: dict = {"ok": False, "result": None, "error": "eval timeout"}

        def _cb(payload: dict) -> None:
            out.update(payload)
            done.set()

        self.eval_script(body, _cb)
        done.wait(timeout=max(1.0, float(timeout)))
        return out

    def cookies(self, url: str = "") -> Dict[str, Any]:
        """读取当前页（或指定 URL）的 Cookie 列表，同步返回。只能在工作线程调用。"""
        ev = threading.Event()
        self._q.put(("cookies", (str(url or ""), ev)))
        ev.wait(timeout=15.0)
        return self._last_cookies or {"ok": False, "error": "Cookie 读取超时"}

    def screenshot(self, path: str) -> Dict[str, Any]:
        """把当前页面截图为 PNG 落到指定路径，同步返回。只能在工作线程调用。"""
        ev = threading.Event()
        self._q.put(("screenshot", (str(path), ev)))
        ev.wait(timeout=35.0)
        return self._last_shot or {"ok": False, "error": "截图超时"}

    def set_uploads(self, files) -> None:
        """暂存待上传文件，下次文件选择框弹出时自动注入。"""
        self._q.put(("upload_set", [str(f) for f in (files or []) if str(f or "").strip()]))

    def downloads(self) -> list:
        """最近下载记录（路径 / URL / 文件名 / 时间）副本。"""
        return list(self._downloads)

    def resize(self, x: int, y: int, w: int, h: int) -> None:
        """把网页窗口挪到新位置。

        拖动窗口时 Configure 事件比 WebView2 线程处理 SetWindowPos 快得多，
        以前是一条条往队列里塞：人已经松手了，网页还在追几百个旧尺寸，看起来
        就是"网页窗口跟不上、拖出残影"。这里只保留最新一帧——尺寸变化本来
        就是"只关心最终值"的语义。
        """
        try:
            with self._q.mutex:
                kept = [it for it in self._q.queue if it[0] != "move"]
                if len(kept) != len(self._q.queue):
                    self._q.queue.clear()
                    self._q.queue.extend(kept)
        except Exception:
            pass
        self._q.put(("move", (int(x), int(y), int(w), int(h))))

    def hide(self) -> None:
        self._q.put(("hide", None))

    def show(self) -> None:
        self._q.put(("show", None))

    def reparent(self, tk_widget) -> None:
        """Tk 画布被销毁重建后（如 _back_home），把网页窗口重新挂到新画布下。"""
        self.tk_widget = tk_widget
        try:
            self._q.put(("reparent", int(tk_widget.winfo_id())))
        except Exception:
            pass

    def _idle_gate(self) -> None:
        """网页层被最小化或被别的窗口压住时，停掉 WebView2 的合成。

        页面里常驻的 backdrop-filter 模糊、滚动播报、曲线动画会让 Chromium
        一直满负荷合成，没人看也照吃 GPU。实测两道闸都不管用：
        Controller.IsVisible 在 pythonnet 绑定下取不到，子窗口 SW_HIDE 后 GPU
        一点不掉——Chromium 不看宿主可见性，只要页面在产帧就一直合成。
        所以真正生效的是往页面里注 _PAUSE_JS（挂起 CSS 动画 + 排队 rAF），
        回到前台注 _RESUME_JS 原样还原，不改页面样式与数据一行。
        要连续 2.5 秒判定"确实不在看"才停，避免切到微信回来看见一片空。
        """
        if not self._idle_render:
            return
        # 问 Win32 而不是只信标志位：hide/show 指令与 reparent 都改这个状态，
        # 软件切到工作台页时子窗口确实被藏掉，那时不该由闸门插手。
        try:
            shown = bool(_USER32.IsWindowVisible(self._child_hwnd))
        except Exception:
            shown = bool(self._visible)
        if not (shown or self._visible):
            self._occl_since = 0.0
            self._render_paused = False
            self._suspend_way = ""
            return
        now = time.time()
        if now - self._gate_chk < 0.5:
            return
        self._gate_chk = now
        try:
            root = _USER32.GetAncestor(self._child_hwnd, 2)      # GA_ROOT
            if not root:
                return
            fg = _USER32.GetForegroundWindow()
            fgr = _USER32.GetAncestor(fg, 2) if fg else 0
            iconic = bool(_USER32.IsIconic(root))
            cov = -1.0
            away = iconic
            if not away:
                if fgr and fgr != root:
                    # 只有真被压住大半才停：角落浮个小窗、副屏分屏这种
                    # 「还在看」的场景不该把画面冻住
                    cov = _covered(root, fgr)
                    away = cov > 0.55
            if _GATE_DEBUG:
                self._gate_tick = getattr(self, "_gate_tick", 0) + 1
                if self._gate_tick % 4 == 0:
                    _log("gate shown=%s vis=%s iconic=%s fg=%s cov=%.2f away=%s paused=%s"
                         % (shown, self._visible, iconic, fgr, cov, away,
                            self._render_paused))
            if away:
                # 一旦又看不见，就把"回前台计时"清零重来
                self._back_since = 0.0
                if self._render_paused:
                    return
                if not self._occl_since:
                    self._occl_since = now
                    return
                # 要连续 5 秒确实没人看才停：以前 2.5 秒，切到微信回个消息再切回来，
                # 动画已经全停了，恢复时整页重新起动画，看着就是一顿。
                if now - self._occl_since < 5.0:
                    return
                self._occl_since = 0.0
                try:
                    if self._ctrl:
                        self._ctrl.IsVisible = False
                except Exception:
                    pass
                self._render_paused = True
                self.js(_PAUSE_JS)        # 先挂页面动画，兜底用
                self._suspend_way = _suspend(self._core, has_ctrl=bool(self._ctrl))
                _log("网页层不在前台，暂停渲染：%s" % self._suspend_way)
            elif self._render_paused:
                # 回前台要坐实 0.6 秒才恢复：焦点在几个窗口之间来回跳的时候，
                # 一帧的"前台"就把动画全放出来、紧接着又暂停，画面一顿一顿的。
                if not self._back_since:
                    self._back_since = now
                    return
                if now - self._back_since < 0.6:
                    return
                self._back_since = 0.0
                self._occl_since = 0.0
                self._render_paused = False
                try:
                    if self._ctrl:
                        self._ctrl.IsVisible = True
                except Exception:
                    pass
                _resume(self._core, self._suspend_way)
                self.js(_RESUME_JS)
                self._suspend_way = ""
                self._last_hb = time.time()
                _log("网页层回到前台，恢复渲染")
            else:
                # 一直在前台：把两个计时都清掉，否则"离开过又回来"时残留的计时
                # 会让下一次离开立刻判定成"已经 5 秒没人看"，一动就冻住。
                self._occl_since = 0.0
                self._back_since = 0.0
        except Exception:
            _log("idle gate failed " + traceback.format_exc(limit=1))

    def _deliver_eval(self, obj: dict) -> None:
        """把求值回传结果按 req_id 配对给等待的回调（after 到 Tk 线程）。"""
        try:
            rid = int(obj.get("__eval", -1))
        except Exception:
            return
        cb = self._eval_pending.pop(rid, None)
        if cb is None:
            return
        ok = bool(obj.get("ok"))
        payload: dict = {"ok": ok, "result": None, "error": "" if ok else str(obj.get("err") or "eval 失败")}
        if ok:
            raw = obj.get("data")
            try:
                payload["result"] = json.loads(raw) if isinstance(raw, str) else raw
            except Exception:
                payload["result"] = raw
        try:
            self.tk_widget.after(0, lambda p=payload, f=cb: f(p))
        except Exception as exc:
            _log("eval deliver after failed " + repr(exc)[:120])

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        self._eval_pending.clear()
        self._q.put(("quit", None))
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=6.0)

    # ---------- STA 线程内部 ----------
    def _entry(self) -> None:
        hr = ctypes.windll.ole32.CoInitializeEx(None, 2)  # APARTMENTTHREADED
        _log(f"web STA CoInitializeEx={hr}")
        try:
            self._build()
        except Exception:
            self._error = traceback.format_exc()[-900:]
            _log("web build failed:\n" + self._error)
            self._ok = False
            self._ready.set()
            self._cb_ready()

    def _cb_ready(self) -> None:
        if self.ready_cb:
            try:
                self.tk_widget.after(0, lambda: self.ready_cb(self._ok, self._error))
            except Exception:
                pass

    def _build(self) -> None:
        """宿主线程主体：拉起 Chromium，然后交给消息泵常驻。

        原来是一个 398 行的函数，五件事挤在一起，出事时无法判断卡在哪一段。
        现在按真实顺序分五段，每一段都能单独读、单独计时：
            初始化 Chromium（_build 本身 + 下面的环境创建）
            挂事件（_wire_core_events）
            嵌进 Tk（_embed_child）
            等首帧（_navigate_first_paint）
            常驻消息泵（_pump_loop）
        拆分只搬代码不改逻辑：日志文案、等待时长、异常兜底都保持原样。
        """
        import clr  # noqa: F401
        clr.AddReference(str(_LIB / "Microsoft.Web.WebView2.Core.dll"))
        clr.AddReference(str(_LIB / "Microsoft.Web.WebView2.WinForms.dll"))
        from System.Drawing import Color as SDColor
        from System.Windows.Forms import (Application, Button, DockStyle, Form,
                                          FormBorderStyle, FormStartPosition,
                                          Panel, TextBox, FlatStyle, Cursors,
                                          BorderStyle)
        from Microsoft.Web.WebView2.Core import (
            CoreWebView2Environment, CoreWebView2EnvironmentOptions,
            CoreWebView2HostResourceAccessKind)
        from Microsoft.Web.WebView2.WinForms import WebView2

        Application.EnableVisualStyles()

        form = Form()
        form.Text = "xiaoying-web-host"
        form.FormBorderStyle = getattr(FormBorderStyle, "None")
        form.ShowInTaskbar = False
        form.StartPosition = FormStartPosition.Manual
        form.Left = -32000
        form.Top = -32000
        form.Width = 800
        form.Height = 600
        form.BackColor = SDColor.FromArgb(4, 8, 11)
        form.Show()
        Application.DoEvents()

        opts = CoreWebView2EnvironmentOptions()
        # 逐条列表再 join：以前用字符串硬拼，漏了空格会把两个开关粘成一个，
        # 结果那几条“别在后台冻结我”的参数一直没生效。
        _args = [
            "--ignore-gpu-blocklist",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--disable-background-timer-throttling",
            # 关键：不让 Chromium 用 Win32 遮挡判定决定"要不要出帧"。
            # 宿主是 reparent 到 Tk 子窗口里的，被微信/浏览器压住时它会把整页
            # 判成 occluded，合成直接停掉——窗口明明还看得见，页面却定在最后一帧，
            # 表现就是"打开就卡死、帧率 0"。关掉这项后前台后台都照常出帧，
            # 真正没人看时由 _idle_gate 自己挂页面动画。
            "--disable-features=CalculateNativeWinOcclusion",
            # 全界面帧率上限 120（本机面板 180Hz，实测能跑到 181 帧）
            "--limit-fps=%d" % _fps_cap(),
        ]
        # 排障口：显式开一个 CDP 端口，才能在外部注入实验脚本 / 读页面实时帧率。
        # 默认关闭，正常使用不受影响（不设 XIAOYING_CDP_PORT 就不加这个参数）。
        _cdp_port = str(self.cdp_port if self.cdp_port is not None
                        else (os.environ.get("XIAOYING_CDP_PORT") or "")).strip()
        if _cdp_port.isdigit() and 1024 < int(_cdp_port) < 65536:
            _args.append("--remote-debugging-port=" + _cdp_port)

        opts.AdditionalBrowserArguments = " ".join(_args)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        runtime = str(self.runtime) if (self.runtime and self.runtime.exists()) else None
        t_env = time.time()
        env_task = CoreWebView2Environment.CreateAsync(runtime, str(self.storage_dir), opts)
        _pump_task(env_task, 20000, Application.DoEvents, "CreateAsync")
        env = env_task.Result
        _log(f"env ready {time.time() - t_env:.2f}s")

        wv = WebView2()
        wv.Dock = DockStyle.Fill
        wv.BackColor = SDColor.FromArgb(4, 8, 11)
        # WebView2 默认拿白色当"页面还没画"的背景色，这也是开机闪白的一半原因。
        # 设成和大屏同色，即使页面还没上屏，看到的也是连续深底。
        try:
            wv.DefaultBackgroundColor = SDColor.FromArgb(4, 8, 11)
        except Exception:
            pass
        if self._with_toolbar:
            self._build_toolbar(form, Button, TextBox, Panel, FlatStyle, Cursors,
                                BorderStyle, SDColor, DockStyle)
        form.Controls.Add(wv)
        wv.BringToFront()
        t_core = time.time()
        task = wv.EnsureCoreWebView2Async(env)
        _pump_task(task, 25000, Application.DoEvents, "EnsureCoreWebView2Async")
        # pythonnet 下任务完成 ≠ 属性就绪，轮询等 CoreWebView2 挂上
        core = None
        for _ in range(300):
            try:
                core = wv.CoreWebView2
            except Exception:
                core = None
            if core is not None:
                break
            time.sleep(0.05)
            Application.DoEvents()
        if core is None:
            raise RuntimeError("CoreWebView2 初始化超时")
        # 空闲挂起要用它：_idle_gate 在另一个方法里，拿不到这里的局部变量
        self._core = core
        try:
            self._ctrl = wv.CoreWebView2Controller
            self._ctrl.IsVisible = True
        except Exception as exc:
            self._ctrl = None
            _log("controller 不可用: " + str(exc)[:120])
        _log(f"core ready {time.time() - t_core:.2f}s ctrl={self._ctrl is not None}")

        self._wire_core_events(core)
        self._embed_child(form, wv)
        self._navigate_first_paint(core, Application)
        self._pump_loop(core, form, Application)

    def _build_toolbar(self, form, Button, TextBox, Panel, FlatStyle, Cursors,
                       BorderStyle, SDColor, DockStyle):
        """顶部浏览器工具条：后退/前进/刷新/主页 + 地址栏 + 前往。

        仅 with_toolbar=True 的内嵌浏览器实例构建；主壳业务页不进这条路径。
        控件事件只往命令队列发指令，真正的 GoBack/GoForward/Reload 在泵循环执行。
        """
        from System.Drawing import Font, Rectangle
        from System.Windows.Forms import Keys

        bar = Panel()
        bar.Dock = DockStyle.Top
        bar.Height = 48
        bar.BackColor = SDColor.FromArgb(255, 255, 255)

        def navbtn(text):
            b = Button()
            b.Text = text
            b.Font = Font("Segoe UI Symbol", 12)
            b.FlatStyle = FlatStyle.Flat
            b.FlatAppearance.BorderSize = 0
            b.BackColor = SDColor.FromArgb(255, 255, 255)
            b.ForeColor = SDColor.FromArgb(29, 29, 31)
            b.Cursor = Cursors.Hand
            b.TabStop = False
            try:
                b.FlatAppearance.MouseOverBackColor = SDColor.FromArgb(242, 242, 245)
            except Exception as exc:
                _log("toolbar hover color failed " + repr(exc)[:100])
            return b

        back = navbtn("←")
        back.Click += lambda s, e: self.back()
        fwd = navbtn("→")
        fwd.Click += lambda s, e: self.forward()
        reload_b = navbtn("↻")
        reload_b.Click += lambda s, e: self.reload()
        home = navbtn("⌂")
        home.Click += lambda s, e: self.navigate(f"https://{self.vhost}/{self.entry}")

        addr = TextBox()
        addr.BorderStyle = BorderStyle.FixedSingle
        addr.Font = Font("Microsoft YaHei UI", 9)
        addr.BackColor = SDColor.FromArgb(255, 255, 255)
        addr.ForeColor = SDColor.FromArgb(29, 29, 31)

        go = Button()
        go.Text = "前往"
        go.Font = Font("Microsoft YaHei UI", 9)
        go.FlatStyle = FlatStyle.Flat
        go.FlatAppearance.BorderSize = 1
        go.FlatAppearance.BorderColor = SDColor.FromArgb(200, 200, 205)
        go.BackColor = SDColor.FromArgb(255, 255, 255)
        go.ForeColor = SDColor.FromArgb(29, 29, 31)
        go.Cursor = Cursors.Hand
        go.TabStop = False

        def go_addr(_s=None, _e=None):
            u = _normalize_url(addr.Text)
            if u:
                self.navigate(u)

        addr.KeyDown += lambda s, e: go_addr() if e.KeyCode == Keys.Enter else None
        go.Click += go_addr

        back.Bounds = Rectangle(8, 9, 32, 30)
        fwd.Bounds = Rectangle(44, 9, 32, 30)
        reload_b.Bounds = Rectangle(80, 9, 32, 30)
        home.Bounds = Rectangle(116, 9, 32, 30)
        go.Bounds = Rectangle(0, 9, 44, 30)

        def layout_bar(_s=None, _e=None):
            w = bar.ClientSize.Width
            addr.Width = max(120, w - 156 - 52)
            go.Left = w - 48

        bar.Controls.Add(back)
        bar.Controls.Add(fwd)
        bar.Controls.Add(reload_b)
        bar.Controls.Add(home)
        bar.Controls.Add(addr)
        bar.Controls.Add(go)
        # 先挂 Top 工具条，再让 WebView2 Fill 填满剩余区域（Dock 顺序敏感）
        form.Controls.Add(bar)
        bar.Resize += layout_bar
        layout_bar()

        self._addr_box = addr
        self._back_btn = back
        self._fwd_btn = fwd

    def _sync_toolbar(self) -> None:
        """导航后回写地址框、按历史栈置灰前后按钮。

        用户正在地址框输入时不覆盖文本，避免把刚打的字冲掉；
        主壳（with_toolbar=False）没有控件，直接返回。
        """
        if not self._with_toolbar:
            return
        core = getattr(self, "_core", None)
        if core is None:
            return
        try:
            if self._addr_box is not None and not self._addr_box.Focused:
                self._addr_box.Text = str(core.Source or "")
            if self._back_btn is not None:
                self._back_btn.Enabled = bool(core.CanGoBack)
            if self._fwd_btn is not None:
                self._fwd_btn.Enabled = bool(core.CanGoForward)
        except Exception as exc:
            _log("toolbar sync failed " + repr(exc)[:120])

    def _wire_core_events(self, core) -> None:
        """挂上网页消息 / 导航完成 / 进程崩溃自愈 / 虚拟域名映射。

        这几条是宿主的“神经系统”：消息走 on_message 回 Tk，导航完成才回灌待执行 JS，
        进程崩溃自动重载（90 秒内 3 次就停手，避免屏幕一直闪）。
        """
        from Microsoft.Web.WebView2.Core import CoreWebView2HostResourceAccessKind

        if self.on_message:
            def _on_msg(sender, args):
                # 对象消息（求值回传协议）：先按 JSON 解析，识别 __eval 直接走回传，
                # 不进下面的字符串路由，避免和 hb / 业务指令混在一起。
                obj = None
                try:
                    wmj = str(args.WebMessageAsJson)
                    if wmj and wmj not in ("null", "undefined"):
                        obj = json.loads(wmj)
                except Exception:
                    obj = None
                if isinstance(obj, dict) and "__eval" in obj:
                    self._deliver_eval(obj)
                    return
                if isinstance(obj, dict) and "__xy_shop" in obj:
                    # 店铺旁听探针回传：序列化后抛给 Tk 侧落库，不进字符串路由。
                    try:
                        payload = json.dumps(obj["__xy_shop"], ensure_ascii=False)
                        self.tk_widget.after(
                            0, lambda p=payload: self.on_message("probe:shop:" + p))
                    except Exception:
                        _log("shop probe bridge failed " + traceback.format_exc()[-200:])
                    return
                try:
                    text = args.TryGetWebMessageAsString()
                except Exception:
                    text = ""
                if not text:
                    # 个别 SDK 下字符串消息只能从 JSON 里取
                    try:
                        text = str(args.WebMessageAsJson).strip().strip('"')
                    except Exception:
                        return
                if _MSGLOG:
                    _log("msg " + text[:80])
                if text == "hb":
                    self._last_hb = time.time()
                    self._reload_n = 0
                    self._hb_giveup = False
                    return
                if text == "boot:painted":
                    # 首帧信号：要往上抛给 Tk 去揭幕，不能当普通日志吞掉
                    self._paint_ready = True
                    _log("web boot:painted")
                    try:
                        self.tk_widget.after(0, lambda: self.on_message("boot:painted"))
                    except Exception:
                        pass
                    return
                if text.startswith("err:") or text.startswith("boot:") or text.startswith("probe:"):
                    _log("web " + text[:400])
                    return
                try:
                    self.tk_widget.after(0, lambda t=text: self.on_message(t))
                except Exception:
                    pass
            core.WebMessageReceived += _on_msg
        try:
            def _on_nav_completed(sender, args):
                try:
                    self._nav_done = True
                    pending = self._pending_js
                    self._pending_js = []
                    for body in pending:
                        try:
                            core.ExecuteScriptAsync(body)
                        except Exception:
                            pass
                    # 第二实例浏览器视图：每个新文档注入店铺旁听探针；
                    # 探针只在 seller 域名生效，本地业务页不匹配会自失效。
                    if self._enable_probe:
                        try:
                            from . import probe_collector
                            core.ExecuteScriptAsync(probe_collector.PROBE_JS)
                        except Exception:
                            _log("probe inject failed " + traceback.format_exc()[-200:])
                    # 外部页面常驻心跳：避免导航到外部站点后无 hb 被误判假死重载。
                    try:
                        core.ExecuteScriptAsync(_HB_JS)
                    except Exception:
                        _log("hb inject failed " + traceback.format_exc()[-200:])
                    # 通知 Tk 侧：新文档已经加载，可以撤切页遮罩了
                    self._sync_toolbar()
                    if self.on_message is not None:
                        try:
                            self.tk_widget.after(0, lambda: self.on_message("nav:done"))
                        except Exception as exc:
                            _log("nav:done notify failed " + repr(exc)[:80])
                except Exception:
                    _log("nav completed flush failed " + traceback.format_exc()[-200:])
            core.NavigationCompleted += _on_nav_completed
        except Exception:
            _log("事件 NavigationCompleted 挂载失败 " + traceback.format_exc()[-300:])
        try:
            core.SourceChanged += lambda s, e: self._sync_toolbar()
            self._sync_toolbar()
        except Exception:
            _log("事件 SourceChanged 挂载失败 " + traceback.format_exc()[-300:])
        try:
            core.Settings.AreDefaultContextMenusEnabled = False
            core.Settings.IsStatusBarEnabled = False
            core.Settings.AreDevToolsEnabled = False
            core.Settings.IsZoomControlEnabled = False
            core.Settings.IsPinchZoomEnabled = False
            core.Settings.AreBrowserAcceleratorKeysEnabled = False
        except Exception:
            pass

        # 下载：落到 runtime/downloads，记录路径/URL/文件名，不弹系统另存为。
        try:
            def _on_download_starting(e):
                try:
                    dl_dir = _APP_DIR / "runtime" / "downloads"
                    dl_dir.mkdir(parents=True, exist_ok=True)
                    name = ""
                    try:
                        name = str(e.DownloadOperation.SuggestedFileName or "")
                    except Exception:
                        name = ""
                        _log("下载文件名取值失败 " + traceback.format_exc()[-160:])
                    if not name:
                        name = "download_%d" % int(time.time())
                    target = dl_dir / name
                    seq = 1
                    while target.exists():
                        target = dl_dir / ("%s_%d%s" % (target.stem, seq, target.suffix))
                        seq += 1
                    try:
                        e.ResultFilePath = str(target)
                        e.Handled = True
                    except Exception:
                        _log("下载路径设置失败 " + traceback.format_exc()[-200:])
                    url = ""
                    try:
                        url = str(e.DownloadOperation.Uri or "")
                    except Exception:
                        url = str(getattr(e, "Uri", "") or "")
                    rec = {"path": str(target), "url": url,
                           "name": target.name, "time": time.time()}
                    self._downloads.append(rec)
                    if len(self._downloads) > 50:
                        self._downloads.pop(0)
                except Exception:
                    _log("download event failed " + traceback.format_exc()[-200:])
            core.DownloadStarting += _on_download_starting
        except Exception:
            _log("DownloadStarting 挂载失败 " + traceback.format_exc()[-200:])

        # 文件选择框：有待注入文件则 SetFiles，否则放行系统默认对话框。
        try:
            def _on_file_chooser(e):
                try:
                    files = [str(f) for f in self._pending_uploads if f]
                    if files:
                        try:
                            e.SetFiles(files)
                        except Exception:
                            try:
                                e.SelectFilesAsync(files)
                            except Exception:
                                _log("上传注入失败 " + traceback.format_exc()[-200:])
                        self._pending_uploads.clear()
                except Exception:
                    _log("file chooser event failed " + traceback.format_exc()[-200:])
            if hasattr(core, "FileChooserOpened"):
                core.FileChooserOpened += _on_file_chooser
        except Exception:
            _log("FileChooserOpened 挂载失败 " + traceback.format_exc()[-200:])

        # 引擎进程被杀（内存压力、安全软件、驱动崩溃）时自愈：
        # 以前遇到这种只能重开软件，现在自己重载一次。
        try:
            def _on_process_failed(sender, args):
                now = time.time()
                # 供 Tk 侧轮询：崩溃次数 + 最近一次时间，用来弹黑幕兜底
                self.crash_n = getattr(self, 'crash_n', 0) + 1
                self.crash_at = now
                times = [t for t in getattr(self, "_pf_times", []) if now - t < 90]
                times.append(now)
                self._pf_times = times
                n = len(times)
                try:
                    kind = str(getattr(args, "ProcessFailedKind", "") or "")
                except Exception:
                    kind = ""
                try:
                    _log("webview 进程异常(%s) 第 %d 次，重载" % (kind, n))
                except Exception:
                    pass
                try:
                    sender.CoreWebView2.Reload()
                except Exception:
                    pass
                # 重载后浮层告知，避免用户看到"白一下自己好了"不知所措；
                # 90 秒内连续 3 次就说明不是偶发，直接提示重启而不是无限重载。
                msg = ("页面连续异常（{0} 次），已停止自动重载，请重启小莹".format(n)
                       if n >= 3 else "页面异常，已自动恢复")
                try:
                    self.js_when_ready(
                        "try{window.__xyToast&&window.__xyToast(%r,'warn')}catch(e){}" % msg)
                except Exception:
                    pass
            core.ProcessFailed += _on_process_failed
        except Exception:
            pass
        try:
            core.SetVirtualHostNameToFolderMapping(
                self.vhost, str(self.docs_dir),
                CoreWebView2HostResourceAccessKind.Allow)
        except Exception:
            _log("vhost map failed " + traceback.format_exc()[-300:])
        # 商品主图存在 runtime/selection/images（采集时落盘的本地文件）。
        # 页面跑在 xiaoying.web 这个虚拟域名下，直接塞 D:\... 路径浏览器不认，
        # 所以再挂一个域名指过去，主图列才有得显示。
        try:
            img_dir = Path(self.docs_dir).resolve().parent / "runtime" / "selection" / "images"
            if img_dir.is_dir():
                core.SetVirtualHostNameToFolderMapping(
                    "xiaoying.img", str(img_dir),
                    CoreWebView2HostResourceAccessKind.Allow)
        except Exception:
            _log("img vhost map failed " + traceback.format_exc()[-300:])

    def _embed_child(self, form, wv) -> None:
        """把 WinForm 窗口 SetParent 进 Tk 画布，并先消化排队中的挂父/尺寸命令。

        顺序很关键：先按最终尺寸挂好再导航，页面才不用在 800x600 上先长出来、
        再重排到 1916x1159（实测白等 1.3~1.6 秒）。
        """
        # 嵌入 Tk：嵌 Form（Dock=Fill 的 wv 会跟着 Form 布局走），不直接动 wv 的 HWND
        tk_hwnd = int(self.tk_widget.winfo_id())
        def _h(p):
            try:
                return int(p.ToInt64())
            except Exception:
                return int(p)
        self._form_hwnd = _h(form.Handle)
        try:
            self._wv_hwnd = _h(wv.Handle)
        except Exception:
            self._wv_hwnd = 0
        self._child_hwnd = self._form_hwnd
        self._wv = wv
        _log(f"hwnd tk={tk_hwnd} form={self._form_hwnd} wv={self._wv_hwnd}")
        _USER32.SetParent(self._child_hwnd, tk_hwnd)
        style = _USER32.GetWindowLongW(self._child_hwnd, _GWL_STYLE)
        _USER32.SetWindowLongW(self._child_hwnd, _GWL_STYLE,
                               (style & ~0x00C00000 & ~0x00800000) | _WS_CHILD | _WS_VISIBLE)

        # 先消化排队的挂父/尺寸命令，让页面直接在最终尺寸上出生。
        # 否则先按 800x600 加载、再 resize 到 1916x1159，页面里 26 张 ECharts
        # 会同步重排一遍，实测白等 1.3~1.6 秒——就是"打开先卡一下再出来"。
        _pre = []
        while True:
            try:
                _pre.append(self._q.get_nowait())
            except queue.Empty:
                break
        t_pre = time.time()
        for _k, _p in _pre:
            try:
                if _k == "reparent":
                    _USER32.SetParent(self._child_hwnd, int(_p))
                    _st = _USER32.GetWindowLongW(self._child_hwnd, _GWL_STYLE)
                    _USER32.SetWindowLongW(self._child_hwnd, _GWL_STYLE,
                                           (_st & ~0x00C00000 & ~0x00800000) | _WS_CHILD | _WS_VISIBLE)
                    self._visible = True
                    _raise_child(self._child_hwnd)
                elif _k == "move":
                    _x, _y, _w, _h = _p
                    _USER32.SetWindowPos(self._form_hwnd, 0, _x, _y, max(80, _w), max(60, _h), 0x0004)
                else:
                    self._q.put((_k, _p))
            except Exception:
                pass
        if _pre:
            _log(f"pre-navigate 消化 {len(_pre)} 条命令 {time.time() - t_pre:.2f}s")

    def _navigate_first_paint(self, core, Application) -> None:
        """导航到入口页，等首帧落屏，再对外宣告 ready。

        导航完成前整块是纯白，这里最多等 2 秒，期间露出的是 Tk 深底画布，
        比闪一下白屏好看得多。
        """
        core.Navigate(self.start_url or f"https://{self.vhost}/{self.entry}")
        # 等首帧：导航完成前整块是纯白，这里最多等 2 秒，期间露出 Tk 深底画布。
        t_nav = time.time()
        while not self._stopped and not self._nav_done and time.time() - t_nav < 2.0:
            Application.DoEvents()
            time.sleep(0.01)
        _log(f"first paint {time.time() - t_nav:.2f}s nav_done={self._nav_done}")
        self._paint_ready = True
        try:
            _force_repaint(self._child_hwnd)
            _wake_visible(getattr(self, "_wv", None))
        except Exception:
            pass
        self._ok = True
        self._ready.set()
        self._cb_ready()
        _log("web ready")

    def _pump_loop(self, core, form, Application) -> None:
        """常驻消息泵：取命令、执行、闲时做心跳自愈与空闲闸门。

        这是整个宿主最热的一段循环，改动前请先跑 scripts/smoke_web_host.py，
        它会让真实 WebView2 起来并等一次 ready。
        """
        # 消息泵
        deferred = []
        last_size = (0, 0)
        while not self._stopped:
            if deferred:
                kind, payload = deferred.pop(0)
            else:
                try:
                    kind, payload = self._q.get(timeout=0.016)
                except queue.Empty:
                    Application.DoEvents()
                    self._idle_gate()
                    # 可见却长时间没心跳 = 渲染层假死，重载自愈。
                    # 阈值默认 20s（XIAOYING_HB_RELOAD_SEC 可调）；窗口最小化时
                    # Chromium 本来就会放缓页面定时器，不能当成假死；
                    # 连续 3 次还治不好就彻底停手——不该让屏幕一直闪。
                    frozen = False
                    try:
                        root = _USER32.GetAncestor(self._child_hwnd, 2)   # GA_ROOT
                        frozen = bool(root) and bool(_USER32.IsIconic(root))
                    except Exception:
                        pass
                    if (self._visible and not self._hb_giveup and not frozen
                            and time.time() - self._last_hb > self._hb_limit):
                        self._last_hb = time.time()
                        self._reload_n += 1
                        if self._reload_n >= 3:
                            self._hb_giveup = True
                            _log("webview 连续 3 次重载仍无心跳，停止自动重载（页面仍可用）")
                        else:
                            _log("webview 渲染层无心跳，自动重载 第%d次" % self._reload_n)
                        try:
                            core.Reload()
                        except Exception:
                            _log("reload failed " + traceback.format_exc()[-200:])
                    continue
            try:
                if kind == "move":
                    x, y, w, h = payload
                    # 拖窗口时会连珠炮一样来一串 move，只认最新的一条，
                    # 否则网页永远追在窗口屁股后面，看着就是"卡"
                    while True:
                        try:
                            nk, np_ = self._q.get_nowait()
                        except queue.Empty:
                            break
                        if nk == "move":
                            x, y, w, h = np_
                        else:
                            deferred.append((nk, np_))
                            break
                    _USER32.SetWindowPos(self._form_hwnd, 0, x, y, max(80, w), max(60, h), 0x0004)
                    if (w, h) != last_size:
                        # 尺寸变了就必须让 Chromium 重建交换链并立刻出帧，
                        # 否则拖窗口时那块 DC 会停在旧画面上一两秒，看着像卡死
                        last_size = (w, h)
                        _force_repaint(self._child_hwnd)

                elif kind == "nav":
                    # 导航到新页后旧心跳计时作废，避免跨页残留时间戳在新页首跳前被误判假死
                    self._last_hb = time.time()
                    # 新页加载完成前，旧的待注入数据作废，等待 NavigationCompleted 重新收集
                    self._nav_done = False
                    self._pending_js = []
                    core.Navigate(payload)
                elif kind == "back":
                    try:
                        if bool(core.CanGoBack):
                            core.GoBack()
                    except Exception:
                        _log("back failed " + traceback.format_exc()[-200:])
                elif kind == "forward":
                    try:
                        if bool(core.CanGoForward):
                            core.GoForward()
                    except Exception:
                        _log("forward failed " + traceback.format_exc()[-200:])
                elif kind == "reload":
                    self._last_hb = time.time()
                    try:
                        core.Reload()
                    except Exception:
                        _log("reload failed " + traceback.format_exc()[-200:])
                elif kind == "js":
                    core.ExecuteScriptAsync(payload)
                elif kind == "eval":
                    rid, body = payload
                    script = _EVAL_JS.replace("__RID__", str(rid)).replace("__BODY__", body)
                    core.ExecuteScriptAsync(script)
                elif kind == "cookies":
                    url, ev = payload
                    out: Dict[str, Any] = {"ok": False, "error": "页面未就绪"}
                    try:
                        if core is not None:
                            target = url or str(core.Source or "")
                            task = core.CookieManager.GetCookiesAsync(target)
                            _pump_task(task, 15000, Application.DoEvents, "GetCookies")
                            lst = task.Result
                            items = []
                            for i in range(lst.Count):
                                c = lst[i]
                                items.append({"name": str(c.Name), "value": str(c.Value),
                                              "domain": str(c.Domain), "path": str(c.Path)})
                            out = {"ok": True, "url": target, "cookies": items}
                    except Exception as e:
                        out = {"ok": False, "error": repr(e)[:200]}
                    self._last_cookies = out
                    ev.set()
                elif kind == "screenshot":
                    path, ev = payload
                    out: Dict[str, Any] = {"ok": False, "error": "页面未就绪"}
                    try:
                        if core is not None:
                            from System.IO import MemoryStream
                            from Microsoft.Web.WebView2.Core import (
                                CoreWebView2CapturePreviewImageFormat)
                            ms = MemoryStream()
                            task = core.CapturePreviewAsync(
                                CoreWebView2CapturePreviewImageFormat.Png, ms)
                            _pump_task(task, 35000, Application.DoEvents, "CapturePreview")
                            data = bytes(ms.ToArray())
                            p = Path(path)
                            p.parent.mkdir(parents=True, exist_ok=True)
                            p.write_bytes(data)
                            out = {"ok": True, "path": str(p), "bytes": len(data)}
                    except Exception as e:
                        out = {"ok": False, "error": repr(e)[:200]}
                    self._last_shot = out
                    ev.set()
                elif kind == "upload_set":
                    self._pending_uploads = list(payload)
                elif kind == "js_deferred":
                    if self._nav_done:
                        core.ExecuteScriptAsync(payload)
                    else:
                        self._pending_js.append(payload)
                elif kind == "hide":
                    self._visible = False
                    _USER32.ShowWindow(self._child_hwnd, 0)
                    try:
                        if self._ctrl:
                            self._ctrl.IsVisible = False
                    except Exception:
                        pass
                elif kind == "show":
                    self._visible = True
                    self._render_paused = False
                    self._last_hb = time.time()
                    try:
                        if self._ctrl:
                            self._ctrl.IsVisible = True
                    except Exception:
                        pass
                    if not self._paint_ready:
                        # 页面还没画出第一帧，先记下"想显示"，等画好再露，避免闪白
                        self._want_show = True
                        continue
                    _USER32.ShowWindow(self._child_hwnd, 5)
                    # 画布重建后新 HWND 会压住网页窗口，显示时同时提到 z 序顶部
                    _USER32.SetWindowPos(self._child_hwnd, 0, 0, 0, 0, 0, 0x0013)  # HWND_TOP|NOMOVE|NOSIZE|NOACTIVATE
                    _force_repaint(self._child_hwnd)
                    # 关键时机：Tk 主窗口这时才真正上屏，Chromium 的可见性判定
                    # 要到这一刻才能从"隐藏"翻成"可见"，翻完它才会交第一帧。
                    # 早于此（构建阶段）翻没用——那时整条父链还没显示。
                    for _ in range(3):
                        _wake_visible(getattr(self, "_wv", None))
                        Application.DoEvents()
                        time.sleep(0.05)
                elif kind == "reparent":
                    _USER32.SetParent(self._child_hwnd, int(payload))
                    style = _USER32.GetWindowLongW(self._child_hwnd, _GWL_STYLE)
                    _vis = _WS_VISIBLE if self._paint_ready else 0
                    _USER32.SetWindowLongW(self._child_hwnd, _GWL_STYLE,
                                           (style & ~0x00C00000 & ~0x00800000) | _WS_CHILD | _vis)
                    if not self._paint_ready:
                        _USER32.ShowWindow(self._child_hwnd, 0)
                    else:
                        _raise_child(self._child_hwnd)
                        _wake_visible(getattr(self, "_wv", None))
                    _log(f"reparent -> {payload}")
                    # reparent 就是首次上屏：_visible 初值是 False，
                    # 而开机走的是 reparent 不是 show，闸门曾被永久拦死
                    self._visible = True
                elif kind == "quit":
                    break
            except Exception:
                _log("cmd failed " + traceback.format_exc()[-300:])
            Application.DoEvents()
        _log("web loop exit")
        try:
            form.Close()
            form.Dispose()
        except Exception:
            pass
