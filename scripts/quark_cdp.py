"""Minimal CDP client for Quark (Chromium 144) — 自动发现可用的调试端口。

夸克的调试端口来自启动参数 `--remote-debugging-port=<n>`（见 启动夸克-调试模式.cmd），
默认试 9336，其次 9335/9334/9333，也可用环境变量 CDP_PORT 指定（支持逗号分隔多个）。

特点：
- 断线/超时自动重连重试一次（渲染进程偶尔会短暂卡住）
- 不发送 Origin 头（Chrome 144 默认拒绝带 Origin 的 WS）
"""
import json
import os
import time
import urllib.parse
import urllib.request

import websocket

_DEFAULT_PORTS = (9336, 9335, 9334, 9333)
_env = os.environ.get("CDP_PORT", "").strip()
PORTS = tuple(int(x) for x in _env.replace(" ", "").split(",") if x) or _DEFAULT_PORTS

_resolved = None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http(port, path, timeout=12):
    # 必须绕开系统代理：本机开了 15722/10808，直连 127.0.0.1 会被转到代理上而失败
    with _OPENER.open(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def port():
    """返回当前可用端口；全部不可用则抛错（附排查提示）。"""
    global _resolved
    if _resolved:
        try:
            _http(_resolved, "/json/version", timeout=3)
            return _resolved
        except Exception:  # noqa: BLE001
            _resolved = None
    for p in PORTS:
        try:
            _http(p, "/json/version", timeout=2)
            _resolved = p
            return p
        except Exception:  # noqa: BLE001
            continue
    raise RuntimeError(
        "夸克调试端口未开（试过 %s）。先用「启动夸克-调试模式.cmd」启动夸克。"
        % ",".join(str(p) for p in PORTS))


# 兼容旧代码里 `cdp.PORT` 的写法
def __getattr__(name):
    if name == "PORT":
        return port()
    raise AttributeError(name)


def version():
    return _http(port(), "/json/version")


def targets():
    return _http(port(), "/json/list")


def find(pred):
    for t in targets():
        if pred(t):
            return t
    return None


def ws_base():
    return "ws://127.0.0.1:%d/devtools/page/" % port()


class Tab:
    def __init__(self, ws_url, timeout=30):
        self.ws_url = ws_url
        self.timeout = timeout
        self._id = 0
        self.ws = None
        self._connect()

    # ---------------------------------------------------------------- 连接

    def _connect(self):
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:
                pass
        self.ws = websocket.create_connection(
            self.ws_url, timeout=self.timeout, max_size=64 * 1024 * 1024,
            suppress_origin=True)

    # ---------------------------------------------------------------- 收发

    def send(self, method, _retry=True, **params):
        self._id += 1
        mid = self._id
        payload = json.dumps({"id": mid, "method": method, "params": params})
        try:
            self.ws.send(payload)
            deadline = time.time() + self.timeout
            while time.time() < deadline:
                msg = json.loads(self.ws.recv())
                if msg.get("id") == mid:
                    if "error" in msg:
                        raise RuntimeError(f"{method}: {msg['error']}")
                    return msg.get("result", {})
            raise TimeoutError(f"{method} recv timeout")
        except (websocket.WebSocketTimeoutException, TimeoutError, OSError,
                websocket.WebSocketConnectionClosedException):
            if not _retry:
                raise
            self._connect()
            return self.send(method, _retry=False, **params)

    def eval(self, expr, await_promise=False, _retry=True):
        try:
            return self._eval_once(expr, await_promise)
        except (RuntimeError, websocket.WebSocketTimeoutException, TimeoutError,
                OSError, websocket.WebSocketConnectionClosedException):
            if not _retry:
                raise
            self._connect()
            return self.eval(expr, await_promise, _retry=False)

    def _eval_once(self, expr, await_promise=False):
        r = self.send("Runtime.evaluate", expression=expr, returnByValue=True,
                      awaitPromise=await_promise, userGesture=True)
        if r.get("exceptionDetails"):
            raise RuntimeError(str(r["exceptionDetails"])[:300])
        return r.get("result", {}).get("value")

    # ---------------------------------------------------------------- 便捷

    def goto(self, url):
        self.send("Page.navigate", url=url)
        return self

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def attach(target):
    return Tab(target["webSocketDebuggerUrl"])


def new_tab(url="about:blank"):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port()}/json/new?" + urllib.parse.quote(url, safe=""),
        method="PUT")
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8", "replace"))
