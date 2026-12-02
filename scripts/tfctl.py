#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tfctl.py —— Toonflow 桌面版本地 MCP 控制层（纯标准库，零依赖）

它解决三件每次重启都会变的事，全部自动发现，不再手改脚本：
  1. 端口   ← %LOCALAPPDATA%\\local.toonflow.desktop\\stable\\app\\Resources\\desktopRuntime.json
  2. 令牌   ← ...\\stable\\data\\settings.json  → settings.mcp.token
  3. connectionId（浏览器连接 ID，每次重启都变）← GET /api/mcp/status

用法示例：
    python tfctl.py status
    python tfctl.py tools
    python tfctl.py nodes   --canvas 第1章分镜.json
    python tfctl.py find    --canvas 第1章分镜.json --prefix 分镜
    python tfctl.py gen     --canvas 第1章分镜.json --label 分镜04 --timeout 200
    python tfctl.py cancel  --canvas 第1章分镜.json --label 分镜04
    python tfctl.py config  --canvas 第1章分镜.json --label 分镜04
    python tfctl.py set-model --canvas 第1章分镜.json --prefix 分镜 \
        --provider qianwen --model qianwen-image --size 2K --ratio 9:16
    python tfctl.py call findCanvasNodes --args '{"limit":100}' --canvas 第1章分镜.json

环境变量（都可选，覆盖自动发现）：
    TOONFLOW_HOME       stable 目录，默认 %LOCALAPPDATA%\\local.toonflow.desktop\\stable
    TOONFLOW_PORT       覆盖端口
    TOONFLOW_TOKEN      覆盖令牌
    TOONFLOW_DIRECTORY  项目目录（默认取连接的 state.directory）
    TOONFLOW_CANVAS     画布文件名（默认取连接的 state.canvasId）
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

# ---------------------------------------------------------------- 自动发现

def _home() -> Path:
    env = os.environ.get("TOONFLOW_HOME")
    if env:
        return Path(env)
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / "local.toonflow.desktop" / "stable"


HOME = _home()
RUNTIME = HOME / "app" / "Resources" / "desktopRuntime.json"
SETTINGS = HOME / "data" / "settings.json"


def read_settings() -> dict:
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except Exception:
        return {}


def port() -> int:
    if os.environ.get("TOONFLOW_PORT"):
        return int(os.environ["TOONFLOW_PORT"])
    try:
        return int(json.loads(RUNTIME.read_text(encoding="utf-8"))["port"])
    except Exception:
        mcp = (read_settings().get("settings") or {}).get("mcp") or {}
        return int(mcp.get("preferredPort") or 10588)


def token() -> str:
    if os.environ.get("TOONFLOW_TOKEN"):
        return os.environ["TOONFLOW_TOKEN"]
    mcp = (read_settings().get("settings") or {}).get("mcp") or {}
    return mcp.get("token") or ""


def base() -> str:
    return "http://127.0.0.1:%d" % port()


def _http(path: str, method="GET", payload=None, timeout=15):
    """访问应用自己的 HTTP API。必须带 x-toonflow-workspace 与 Origin，否则 403。"""
    url = base() + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("x-toonflow-workspace", "1")
    req.add_header("Origin", base())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
        return json.loads(body) if body.strip() else {}
    except urllib.error.HTTPError as e:
        return {"error": "HTTP %d" % e.code, "body": e.read().decode("utf-8", "replace")[:400]}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


def connections() -> list:
    d = _http("/api/mcp/status")
    return ((d.get("data") or {}).get("connections") or []) if "error" not in d else []


def app_alive() -> bool:
    return "error" not in _http("/api/mcp/status", timeout=5)


def pick_connection(directory=None) -> dict:
    """选一条浏览器连接；优先项目目录匹配的那条。"""
    conns = connections()
    if not conns:
        raise RuntimeError(
            "没有可用的浏览器连接。请在 Toonflow 窗口里打开目标项目＋画布，"
            "保持面板在前台，再重试（MCP 是「由页面反向注册」的）。"
        )
    if directory:
        for c in conns:
            if (c.get("state") or {}).get("directory") == directory:
                return c
    return conns[0]


# ---------------------------------------------------------------- MCP 客户端

class MCP:
    def __init__(self, directory=None, canvas=None, connection_id=None, timeout=1800):
        self.token = token()
        self.url = base() + "/mcp"
        self.timeout = timeout
        self._sid = None
        self.connection_id = connection_id
        self.directory = directory
        self.canvas = canvas

    # --- 传输 ---
    def _post(self, payload, timeout=None):
        data = json.dumps(payload).encode()
        req = urllib.request.Request(self.url, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json, text/event-stream")
        req.add_header("Authorization", "Bearer " + self.token)
        req.add_header("Origin", base())
        if self._sid:
            req.add_header("mcp-session-id", self._sid)
        with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
            sid = r.headers.get("mcp-session-id")
            if sid:
                self._sid = sid
            body = r.read().decode("utf-8", "replace")
        out = None
        for line in body.splitlines():
            if line.startswith("data: "):
                out = json.loads(line[6:])
        if out is None and body.strip():
            try:
                out = json.loads(body)
            except Exception:  # noqa: BLE001
                out = {"raw": body}
        return out

    def initialize(self):
        r = self._post({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "tfctl", "version": "1.0"}},
        })
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        return r

    def rpc(self, method, params=None, timeout=None):
        return self._post({"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": method,
                           "params": params or {}}, timeout=timeout)

    def tools(self):
        return self.rpc("tools/list")["result"]["tools"]

    # --- 业务 ---
    def target(self):
        if not self.connection_id:
            c = pick_connection(self.directory)
            self.connection_id = c["id"]
            st = c.get("state") or {}
            self.directory = self.directory or st.get("directory")
            self.canvas = self.canvas or st.get("canvasId")
        t = {"connectionId": self.connection_id}
        if self.directory:
            t["directory"] = self.directory
        if self.canvas:
            t["canvasId"] = self.canvas
        return t

    def call(self, name, args=None, timeout=None, raw=False):
        r = self.rpc("tools/call", {"name": name,
                                    "arguments": {"target": self.target(), "args": args or {}}},
                     timeout=timeout)
        if "error" in r:
            return {"error": r["error"]}
        res = r.get("result") or {}
        txt = "\n".join(c.get("text", "") for c in (res.get("content") or [])
                        if c.get("type") == "text")
        if raw:
            return {"_text": txt, "_structured": res.get("structuredContent")}
        try:
            return json.loads(txt)
        except Exception:  # noqa: BLE001
            return {"_text": txt, "_structured": res.get("structuredContent")}

    # --- 便捷方法 ---
    def nodes(self):
        """取全部节点。注意 findCanvasNodes 的 limit 上限是 100，超过会被参数校验直接拒绝。"""
        out, cursor = [], None
        while True:
            args = {"limit": 100}
            if cursor:
                args["cursor"] = cursor
            r = self.call("findCanvasNodes", args)
            if r.get("error"):
                raise RuntimeError("findCanvasNodes 失败: %s" % json.dumps(r, ensure_ascii=False)[:300])
            out.extend(r.get("nodes") or [])
            cursor = r.get("nextCursor")
            if not cursor:
                break
        return out

    def labels(self):
        return {n["label"]: n["id"] for n in self.nodes()}

    def node_id(self, prefix):
        """按标签前缀取节点 id（标签：'分镜04 十万月薪'）。"""
        for n in self.nodes():
            if n["label"] == prefix:
                return n["id"]
        for n in self.nodes():
            if n["label"].startswith(prefix):
                return n["id"]
        raise KeyError("找不到节点: %s" % prefix)

    def tool(self, node_id, name, args=None):
        return self.call("nodeTools", {"nodeId": node_id, "name": name, "args": args or {}})

    def set_prompt(self, node_id, text):
        out = self.tool(node_id, "node:setPrompt", {"prompt": text})
        if out.get("error"):
            out = self.tool(node_id, "node:setPrompt", {"value": text})
        return out

    def config(self, node_id):
        return self.tool(node_id, "node:getConfig")

    def status(self, node_id):
        r = self.tool(node_id, "node:getGenerationStatus")
        u = (((r.get("outputs") or {}).get("image") or {}).get("value") or {}).get("url")
        return r.get("status"), u, r.get("error")

    def wait(self, node_id, timeout=200, interval=6):
        """轮询到结束；超时则取消并返回（running, None, '超时取消'）。"""
        t0 = time.time()
        st, url, err = "running", None, None
        while time.time() - t0 < timeout:
            time.sleep(interval)
            st, url, err = self.status(node_id)
            if st in ("succeeded", "failed", "idle"):
                break
        if st == "running":
            self.tool(node_id, "node:cancelGeneration")
            err = "超时取消"
        return st, url, err

    def generate(self, node_id, timeout=200, interval=6):
        self.tool(node_id, "node:generateImage")
        return self.wait(node_id, timeout=timeout, interval=interval)


# ---------------------------------------------------------------- CLI

def _cli():  # pragma: no cover
    import argparse

    ap = argparse.ArgumentParser(description="Toonflow MCP 控制层")
    ap.add_argument("cmd")
    ap.add_argument("pos", nargs="?")
    ap.add_argument("--canvas", default=os.environ.get("TOONFLOW_CANVAS"))
    ap.add_argument("--dir", dest="directory", default=os.environ.get("TOONFLOW_DIRECTORY"))
    ap.add_argument("--label")
    ap.add_argument("--prefix")
    ap.add_argument("--args", default="{}")
    ap.add_argument("--timeout", type=int, default=200)
    ap.add_argument("--provider")
    ap.add_argument("--model")
    ap.add_argument("--size", default="2K")
    ap.add_argument("--ratio", default="9:16")
    a = ap.parse_args()

    if a.cmd == "status":
        print(json.dumps({"port": port(), "alive": app_alive(),
                          "token": bool(token()), "connections": [
                              {"id": c["id"], **(c.get("state") or {})} for c in connections()]},
                         ensure_ascii=False, indent=1))
        return

    m = MCP(directory=a.directory, canvas=a.canvas)
    m.initialize()

    if a.cmd == "tools":
        for t in m.tools():
            print("%-22s %s" % (t["name"], (t.get("description") or "").split("\n")[0][:100]))
        return
    if a.cmd == "nodes":
        for n in m.nodes():
            print("%-28s %-32s %s" % (n["label"][:28], n.get("type", ""), n["id"]))
        print("total:", len(m.nodes()))
        return
    if a.cmd == "find":
        for n in m.nodes():
            if not a.prefix or n["label"].startswith(a.prefix):
                print("%-28s %s" % (n["label"][:28], n["id"]))
        return
    if a.cmd == "call":
        print(json.dumps(m.call(a.pos, json.loads(a.args)), ensure_ascii=False, indent=1)[:6000])
        return
    if a.cmd == "config":
        print(json.dumps(m.config(m.node_id(a.label)), ensure_ascii=False, indent=1)[:4000])
        return
    if a.cmd == "gen":
        st, url, err = m.generate(m.node_id(a.label), timeout=a.timeout)
        print(json.dumps({"label": a.label, "status": st, "url": url, "error": err},
                         ensure_ascii=False, indent=1))
        return
    if a.cmd == "cancel":
        print(json.dumps(m.tool(m.node_id(a.label), "node:cancelGeneration"), ensure_ascii=False))
        return
    if a.cmd == "set-model":
        cfg = {"providerId": a.provider, "modelId": a.model, "size": a.size, "ratio": a.ratio}
        hit = 0
        for n in m.nodes():
            if a.prefix and not n["label"].startswith(a.prefix):
                continue
            out = m.tool(n["id"], "node:setConfig", cfg)
            hit += 1
            print("%-28s %s" % (n["label"][:28], json.dumps(out, ensure_ascii=False)[:80]))
        print("updated:", hit)
        return
    print("未知命令:", a.cmd, file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    _cli()
