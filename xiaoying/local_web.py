"""给外部浏览器用的本地静态服务。

驾驶舱里的资源都按站点根引用（``/pages/pick.html``、``/js/xy-keys.js``），
用 ``file://`` 打开会解析成 ``file:///pages/...`` 直接 404；WebView2 走的是
自建的虚拟域名，普通浏览器也访问不到。所以这里把 ``docs/`` 用 127.0.0.1 的
随机端口挂起来，外部浏览器直接开 ``http://127.0.0.1:端口/...`` 就能看。

只监听回环地址，只读地往外发文件，不接收上传，不开目录写入。
"""
from __future__ import annotations

import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import swallow

_lock = threading.Lock()
_server: ThreadingHTTPServer | None = None
_port = 0


class _Handler(SimpleHTTPRequestHandler):
    """静默 + 不缓存：改完页面刷新就能看到新样子，日志不往 stdout 刷。"""

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):  # noqa: A003 - 覆盖基类签名
        pass


def ensure(docs) -> int:
    """起一次常驻静态服务（幂等）。返回端口；拿不到目录或起不来返回 0。"""
    global _server, _port
    with _lock:
        if _server is not None:
            return _port
        root = Path(docs)
        if not (root / "cockpit" / "cockpit.html").exists():
            return 0
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", 0),
                                      partial(_Handler, directory=str(root)))
        except Exception as exc:
            swallow.note("local_web.bind", exc)
            return 0
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, name="xy-local-web",
                         daemon=True).start()
        _server, _port = srv, int(srv.server_address[1])
        return _port


def port() -> int:
    return _port


def url(rel: str, docs=None) -> str:
    """把 docs 下的相对路径拼成外部浏览器可用的地址；不可用返回空串。"""
    if docs is not None:
        ensure(docs)
    p = port()
    if not p:
        return ""
    rel = str(rel or "").replace("\\", "/").lstrip("/")
    return "http://127.0.0.1:%d/%s" % (p, rel)


def stop() -> None:
    """测试与退出时收摊；正常使用中服务随进程退出即可。"""
    global _server, _port
    with _lock:
        srv, _server, _port = _server, None, 0
    if srv is not None:
        try:
            srv.shutdown()
        except Exception as exc:
            swallow.note("local_web.shutdown", exc)
        try:
            srv.server_close()
        except Exception as exc:
            swallow.note("local_web.close", exc)