"""业务页 WebView2 宿主：在独立 STA 线程里建 WinForm，把控件窗口 SetParent 进 Tk 画布。

- Tk 主线程照旧跑，完全不碰 WinForms（避 STA/MTA 冲突）
- 控件创建后用 SetParent 嵌进 Tk 的 HWND，SetWindowPos 跟随 Tk 画布位置/尺寸
- 通信：host 线程从队列取命令（导航/JS/尺寸/隐藏），结果经 ready_cb 转回 Tk 线程
- 加载 https://xiaoying.cockpit/pages/*.html（虚拟域名映射本地 docs 目录，零外网依赖）
"""
import ctypes
from ctypes import wintypes
import os
import queue
import sys
import threading
import time
import traceback
from pathlib import Path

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
# 仍可用 XIAOYING_COCKPIT_LOG 指到别处；_log() 自带 1MB 轮转，不会长大。
_LOG_PATH = Path(os.environ.get("XIAOYING_COCKPIT_LOG") or
                  (_APP_DIR / "runtime" / "logs" / "cockpit.log"))


_LOG_MAX = 1 << 20  # 1MB，超了滚一次，避免长期运行把日志滚成几百 MB


# 调试开关：XIAOYING_COCKPIT_MSGLOG=1 时把网页发来的每条消息记一行
_MSGLOG = os.environ.get("XIAOYING_COCKPIT_MSGLOG") == "1"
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


def _png_from_rgb(rows, w: int, h: int) -> bytes:
    """把逐行 RGB 字节打成 PNG（8bit RGB）。不引第三方库，用 zlib 手写。"""
    import struct
    import zlib
    raw = b"".join(b"\x00" + r for r in rows)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(raw, 3)) + _chunk(b"IEND", b""))


def grab_window_png(hwnd: int):
    """抓一个窗口当前画面，返回 PNG 字节；抓不到返回 None。

    切页遮罩用。整文档导航时 WebView2 会把画布清成底色，屏幕上就是"黑一下"，
    这是控件行为、改页面无解；只能导航前抓一张贴回去盖住这几帧。
    用 PrintWindow + PW_RENDERFULLCONTENT(2)，被遮挡、不在前台也能拿到内容，
    普通 BitBlt 在这种场景会得到一张空图。
    """
    if not hwnd:
        return None
    _u = ctypes.WinDLL("user32", use_last_error=True)
    _g = ctypes.WinDLL("gdi32", use_last_error=True)

    class _RECT(ctypes.Structure):
        _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                    ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

    class _BIH(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                    ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                    ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    class _BI(ctypes.Structure):
        _fields_ = [("bmiHeader", _BIH), ("bmiColors", wintypes.DWORD * 3)]

    _u.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    _u.GetClientRect.restype = wintypes.BOOL
    _u.GetDC.argtypes = [wintypes.HWND]
    _u.GetDC.restype = wintypes.HDC
    _u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _u.ReleaseDC.restype = ctypes.c_int
    _u.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    _u.PrintWindow.restype = wintypes.BOOL
    _g.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _g.CreateCompatibleDC.restype = wintypes.HDC
    _g.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    _g.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    _g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _g.SelectObject.restype = wintypes.HGDIOBJ
    _g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _g.DeleteObject.restype = wintypes.BOOL
    _g.DeleteDC.argtypes = [wintypes.HDC]
    _g.DeleteDC.restype = wintypes.BOOL
    _g.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                          ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int,
                          wintypes.DWORD]
    _g.BitBlt.restype = wintypes.BOOL
    _g.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT,
                             wintypes.UINT, ctypes.c_void_p, ctypes.POINTER(_BI),
                             wintypes.UINT]
    _g.GetDIBits.restype = ctypes.c_int

    rc = _RECT()
    try:
        if not _u.GetClientRect(hwnd, ctypes.byref(rc)):
            return None
    except Exception:
        return None
    w, h = rc.right - rc.left, rc.bottom - rc.top
    if w <= 8 or h <= 8:
        return None

    hdc = _u.GetDC(hwnd)
    if not hdc:
        return None
    mdc = None
    bmp = None
    old = None
    try:
        mdc = _g.CreateCompatibleDC(hdc)
        bmp = _g.CreateCompatibleBitmap(hdc, w, h)
        if not mdc or not bmp:
            return None
        old = _g.SelectObject(mdc, bmp)
        if not _u.PrintWindow(hwnd, mdc, 2):
            _g.BitBlt(mdc, 0, 0, w, h, hdc, 0, 0, 0x00CC0020)
        bi = _BI()
        bi.bmiHeader.biSize = ctypes.sizeof(_BIH)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h        # 负数＝自上而下，省一次翻转
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0
        buf = ctypes.create_string_buffer(w * h * 4)
        if not _g.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0):
            return None
        data = buf.raw
        # 全黑/近乎全黑的画面不当遮罩用：DirectComposition 层在窗口不可见时
        # PrintWindow 会返回整张黑图，拿它盖上去等于把"闪一下"换成"停一张黑图"。
        sample = data[::997]
        if not sample or (sum(sample) / len(sample)) < 4:
            return None
    except Exception:
        return None
    finally:
        try:
            if mdc and old:
                _g.SelectObject(mdc, old)
            if bmp:
                _g.DeleteObject(bmp)
            if mdc:
                _g.DeleteDC(mdc)
        except Exception as exc:                  # 清理失败不影响已抓到的像素
            _log("grab cleanup: " + repr(exc)[:80])
        try:
            _u.ReleaseDC(hwnd, hdc)
        except Exception as exc:
            _log("grab releasedc: " + repr(exc)[:80])

    rows = []
    stride = w * 4
    for y in range(h):
        line = data[y * stride:(y + 1) * stride]
        px = bytearray(w * 3)
        px[0::3] = line[2::4]
        px[1::3] = line[1::4]
        px[2::3] = line[0::4]
        rows.append(bytes(px))
    return _png_from_rgb(rows, w, h)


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

class CockpitHost:
    """用法：
        host = CockpitHost(tk_widget, docs_dir, storage_dir)
        host.start()
        ok, err = host.wait_ready()
        host.navigate(url) / host.js(script) / host.resize(x, y, w, h)
        host.hide() / host.show() / host.stop()
    """

    def __init__(self, tk_widget, docs_dir: Path, storage_dir: Path,
                 webview2_runtime: Path | None = None, ready_cb=None,
                 on_message=None, vhost: str = "xiaoying.cockpit",
                 entry: str = "cockpit.html", start_url: str | None = None,
                 cdp_port=None):
        self.tk_widget = tk_widget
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


    # ---------- 线程安全 API ----------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._entry, name="cockpit-webview", daemon=True)
        self._thread.start()

    def wait_ready(self, timeout: float = 45.0) -> tuple[bool, str]:
        self._ready.wait(timeout)
        return self._ok, self._error

    def navigate(self, url: str) -> None:
        self._q.put(("nav", url))

    def js(self, body: str) -> None:
        self._q.put(("js", body))

    def js_when_ready(self, body: str) -> None:
        """导航完成后再执行的 JS：页面未就绪时先排队，就绪回调里 flush。"""
        self._q.put(("js_deferred", body))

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

    def snapshot_png(self):
        """抓网页层此刻的画面（PNG 字节），抓不到返回 None。

        只给切页遮罩用：驾驶舱 ↔ 选品/商品库/利润测算 是整文档导航，WebView2
        会把画布清成底色几帧，屏幕上就是"黑一下"。导航前抓一张盖在画布上，
        新页画好再撤，用户看到的是"上一屏停住→下一屏出现"。
        """
        hwnd = getattr(self, "_child_hwnd", None)
        if not hwnd:
            return None
        try:
            return grab_window_png(int(hwnd))
        except Exception:
            return None


    def _idle_gate(self) -> None:
        """驾驶舱被最小化或被别的窗口压住时，停掉 WebView2 的合成。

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
                _log("驾驶舱不在前台，暂停渲染：%s" % self._suspend_way)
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
                _log("驾驶舱回到前台，恢复渲染")
            else:
                # 一直在前台：把两个计时都清掉，否则"离开过又回来"时残留的计时
                # 会让下一次离开立刻判定成"已经 5 秒没人看"，一动就冻住。
                self._occl_since = 0.0
                self._back_since = 0.0
        except Exception:
            _log("idle gate failed " + traceback.format_exc(limit=1))

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        self._q.put(("quit", None))
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=6.0)

    # ---------- STA 线程内部 ----------
    def _entry(self) -> None:
        hr = ctypes.windll.ole32.CoInitializeEx(None, 2)  # APARTMENTTHREADED
        _log(f"cockpit STA CoInitializeEx={hr}")
        try:
            self._build()
        except Exception:
            self._error = traceback.format_exc()[-900:]
            _log("cockpit build failed:\n" + self._error)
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
        from System.Windows.Forms import (Application, DockStyle, Form,
                                          FormBorderStyle, FormStartPosition)
        from Microsoft.Web.WebView2.Core import (
            CoreWebView2Environment, CoreWebView2EnvironmentOptions,
            CoreWebView2HostResourceAccessKind)
        from Microsoft.Web.WebView2.WinForms import WebView2

        Application.EnableVisualStyles()

        form = Form()
        form.Text = "xiaoying-cockpit-host"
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

    def _wire_core_events(self, core) -> None:
        """挂上网页消息 / 导航完成 / 进程崩溃自愈 / 虚拟域名映射。

        这几条是宿主的“神经系统”：消息走 on_message 回 Tk，导航完成才回灌待执行 JS，
        进程崩溃自动重载（90 秒内 3 次就停手，避免屏幕一直闪）。
        """
        from Microsoft.Web.WebView2.Core import CoreWebView2HostResourceAccessKind

        if self.on_message:
            def _on_msg(sender, args):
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
                    # 通知 Tk 侧：新文档已经加载，可以撤切页遮罩了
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
            core.Settings.AreDefaultContextMenusEnabled = False
            core.Settings.IsStatusBarEnabled = False
            core.Settings.AreDevToolsEnabled = False
            core.Settings.IsZoomControlEnabled = False
            core.Settings.IsPinchZoomEnabled = False
            core.Settings.AreBrowserAcceleratorKeysEnabled = False
        except Exception:
            pass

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
        _log("cockpit ready")

    def _pump_loop(self, core, form, Application) -> None:
        """常驻消息泵：取命令、执行、闲时做心跳自愈与空闲闸门。

        这是整个宿主最热的一段循环，改动前请先跑 scripts/smoke_cockpit_host.py，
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
                elif kind == "js":
                    core.ExecuteScriptAsync(payload)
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
        _log("cockpit loop exit")
        try:
            form.Close()
            form.Dispose()
        except Exception:
            pass
