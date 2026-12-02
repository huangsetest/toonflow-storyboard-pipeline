#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
网页生图桥接服务 (image-bridge)

把「bsk 驱动已登录 Chrome 里的豆包 / 千问创作页」包装成 OpenAI 兼容接口，
这样 Toonflow / 其它任何支持 /v1/images/generations 的客户端都能直接用。
同一个服务两个通道，靠 model 名分流：
  model 含 qianwen / qwen → 千问（支持多参考图，人物一致性最好）
  其它                    → 豆包（不支持参考图，额度独立）

接口:
  POST /v1/images/generations   {"model":"qianwen-image","prompt":"...","n":1,"images":[dataURI|http|path]}
  POST /v1/chat/completions     {"model":"doubao-web","messages":[...],"stream":true}
  GET  /v1/models
  GET  /files/<name>.png
  GET  /health

仅依赖 Python 标准库（参考图上传另需 Pillow）+ bsk CLI + 已登录的 Chrome 扩展实例。
"""

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
import base64
import uuid
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import qwen_driver
import qw_upload

BSK = os.environ.get("BSK_BIN", "bsk")
INSTANCE = os.environ.get("BSK_INSTANCE", "")  # bsk browsers 里的实例 ID，如 e599e111
CHAT_URL = "https://www.doubao.com/chat/?from_login=1"
CHAT_NEW_URL = "https://www.doubao.com/chat/"
PORT = int(os.environ.get("BRIDGE_PORT", "8095"))
BASE_DIR = Path(os.environ.get("BRIDGE_DIR") or Path(__file__).resolve().parent)
IMAGE_DIR = BASE_DIR / "images"
LOG_FILE = BASE_DIR / "bridge.log"

GEN_TIMEOUT = int(os.environ.get("BRIDGE_GEN_TIMEOUT", "240"))
PROMPT_LIMIT = int(os.environ.get("BRIDGE_PROMPT_LIMIT", "400"))
QWEN_PROMPT_LIMIT = int(os.environ.get("BRIDGE_QWEN_PROMPT_LIMIT", "1200"))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36")

# 同一时刻只允许一个浏览器任务，避免多个 tab 抢同一个豆包会话
GEN_LOCK = threading.Lock()

PICK_IMG_JS = (
    "(()=>{const i=[...document.querySelectorAll('img')]"
    ".filter(x=>x.naturalWidth>800&&(x.src||'').indexOf('rc_gen_image')>=0)"
    ".map(x=>x.src);return JSON.stringify(i.slice(0,8))})()"
)
# 送提示词之前先记录页面上已有的成品图，之后只认新出现的
BASELINE_JS = (
    "(()=>{const i=[...document.querySelectorAll('img')]"
    ".filter(x=>(x.src||'').indexOf('rc_gen_image')>=0).map(x=>x.src.slice(0,120));"
    "return JSON.stringify(i)})()"
)
PAGE_TEXT_JS = "(()=>document.body.innerText.slice(0,3000))()"

# 坐标点击会被页面上浮的「Agent 正在控制」提示挡住，改用 JS 派发事件点发送
SEND_JS = (
    "(()=>{const b=[...document.querySelectorAll('button')]"
    ".find(x=>x.getAttribute('aria-label')==='发送');"
    "if(!b)return 'NO_SEND';"
    "for(const t of ['pointerdown','mousedown','pointerup','mouseup','click'])"
    "{b.dispatchEvent(new MouseEvent(t,{bubbles:true,cancelable:true,view:window}))}"
    "return 'SENT'})()"
)
# 兜底：在编辑器里派发 Enter
ENTER_JS = (
    "(()=>{const e=document.querySelector('[contenteditable=\"true\"]');"
    "if(!e)return 'NO_EDITOR';e.focus();"
    "e.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',code:'Enter',keyCode:13,which:13,bubbles:true,cancelable:true}));"
    "return 'ENTER'})()"
)
# 输入框是否已清空（清空 = 已提交）
BOX_EMPTY_JS = (
    "(()=>{const e=document.querySelector('[contenteditable=\"true\"]');"
    "return e?String((e.innerText||'').trim().length):'-1'})()"
)

ERR_HINTS = [
    "当前服务访问频繁",
    "系统繁忙",
    "生成失败",
    "内容不合规",
    "请稍后重试",
]

# ---- 聊天 ----
# 豆包对话消息容器的 data-testid，最后一条即 AI 回复
MSG_JS = (
    "(()=>{const n=[...document.querySelectorAll('[data-testid=\"message_text_content\"]')];"
    "return JSON.stringify({count:n.length,"
    "last:(n.length?((n[n.length-1].innerText||n[n.length-1].textContent)||''):'').trim()})})()"
)
MAX_CHAT_CHARS = int(os.environ.get("DOUBAO_MAX_CHAT_CHARS", "5000"))
SYSTEM_BUDGET = int(os.environ.get("DOUBAO_SYSTEM_BUDGET", "2200"))
CHAT_TIMEOUT = int(os.environ.get("DOUBAO_CHAT_TIMEOUT", "180"))


def log(msg):
    """写日志。stdout 可能已失效（pythonw / 管道断开 / GBK 编码），
    任何输出异常都不能影响请求处理。"""
    line = time.strftime("[%Y-%m-%d %H:%M:%S] ") + str(msg)
    try:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
    except Exception:  # noqa: BLE001
        pass
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


def bsk(args, timeout=120):
    """执行一条 bsk 命令，返回 (returncode, 输出)。"""
    env = os.environ.copy()
    env["BSK_AUTO_START"] = "0"
    try:
        p = subprocess.run(
            [BSK] + args,
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, env=env,
        )
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return -9, "bsk command timeout: " + " ".join(args)
    except Exception as e:  # noqa: BLE001
        return -1, "bsk command failed: %s" % e


def daemon_ready():
    code, out = bsk(["status", "--json"], timeout=20)
    return code == 0 and '"daemon_version"' in out


def ensure_daemon():
    if daemon_ready():
        return True
    log("daemon 未就绪，尝试启动…")
    env = os.environ.copy()
    env["BSK_AUTO_START"] = "0"
    subprocess.Popen(
        [BSK, "daemon", "start", "--foreground"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(20):
        time.sleep(1)
        if daemon_ready():
            log("daemon 已就绪")
            return True
    log("daemon 启动失败")
    return False


def start_session():
    if not INSTANCE:
        raise RuntimeError(
            "未设置 BSK_INSTANCE。先跑 `bsk browsers` 找到已登录豆包/千问的 Chrome 实例 ID，"
            "再 `set BSK_INSTANCE=<id>` 启动本服务。")
    code, out = bsk(["session", "start", "--browser", INSTANCE, "--json"], timeout=60)
    m = re.search(r'"session_id"\s*:\s*"([^"]+)"', out)
    if code != 0 or not m:
        raise RuntimeError("创建浏览器会话失败: %s" % out.strip()[:300])
    return m.group(1)


def stop_session(sid):
    bsk(["session", "stop", sid], timeout=60)


def snapshot(sid):
    code, out = bsk(["snapshot", "--session", sid], timeout=90)
    return out


def find_textbox(snap):
    m = re.search(r'(@e\d+)\s+textbox\s+"', snap)
    if m:
        return m.group(1)
    m = re.search(r'(@e\d+)\s+button\s+"发消息', snap)
    return m.group(1) if m else None


def find_send_button(snap):
    m = re.search(r'(@e\d+)\s+button\s+"(?:发送|发 送)"', snap)
    return m.group(1) if m else None


def _clean(out):
    """剥掉 bsk 的升级提示等噪声行。"""
    keep = [l for l in out.splitlines() if l.strip() and not l.startswith("A new bsk version")]
    return "\n".join(keep).strip()


def evaluate(sid, js, first=True):
    """执行页面 JS。bsk 会在 stderr 打升级提示，必须剥掉，否则状态判断全错。"""
    code, out = bsk(["evaluate", js, "--session", sid], timeout=60)
    clean = _clean(out)
    if not clean:
        return ""
    return clean.splitlines()[0].strip() if first else clean


RATIO_RE = re.compile(r"[（(]\s*画面比例\s*([^）)]+)[）)]")


def clean_prompt(raw, limit=None):
    """Toonflow 会把节点上的参考文档全文拼进 prompt（可能上万字），
    豆包网页处理不了，会把它当写稿任务，导致根本不出图。
    这里只保留主描述，比例提示单独带到末尾。

    limit：正文截断长度。豆包网页超过 ~400 字容易跑题（默认 400）；
    千问可以吃更长的提示（默认 1200），把【参考图使用规则】+【镜头】都保留下来。
    """
    limit = limit or PROMPT_LIMIT
    p = raw or ""
    ratio = ""
    m = RATIO_RE.search(p)
    if m:
        ratio = m.group(1).strip()
    # 去掉「参考 N：」以及后面的整段参考资料
    p = re.sub(r"\n\s*参考\s*\d+\s*[:：][\s\S]*$", "", p)
    p = RATIO_RE.sub("", p)
    p = re.sub(r"[─━—_=]{3,}", " ", p)
    p = re.sub(r"\s*\n\s*", " ", p).strip()
    if len(p) > limit:
        p = p[:limit].rstrip("，,、 ")
    if ratio:
        p = "%s（画面比例 %s）" % (p, ratio)
    return p or (raw or "").strip()[:limit]


def download(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://www.doubao.com/"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
    if not data or len(data) < 20000:
        raise RuntimeError("下载到的图片无效（%d 字节）" % len(data))
    name = uuid.uuid4().hex + ".png"
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    (IMAGE_DIR / name).write_bytes(data)
    return name, len(data)


def generate_one(prompt):
    """驱动浏览器生成一张图，返回图片 URL。"""
    if not ensure_daemon():
        raise RuntimeError("bsk daemon 不可用，无法驱动浏览器")

    prompt = clean_prompt(prompt)
    sid = start_session()
    log("session=%s prompt=%s" % (sid, prompt[:60]))
    try:
        bsk(["navigate", CHAT_URL, "--session", sid], timeout=90)
        time.sleep(2)

        box = None
        snap = ""
        for _ in range(20):
            snap = snapshot(sid)
            if "登录" in snap and "发消息" not in snap:
                raise RuntimeError("豆包未登录（该浏览器实例登录态失效），请先在 Chrome 里登录 doubao.com")
            box = find_textbox(snap)
            if box:
                break
            time.sleep(1)
        if not box:
            raise RuntimeError("找不到豆包输入框，页面可能未加载完成")

        code, out = bsk(["fill", box, "--value", prompt, "--session", sid], timeout=90)
        if code != 0:
            raise RuntimeError("输入提示词失败: %s" % out.strip()[:200])

        time.sleep(1)
        snap = snapshot(sid)
        btn = find_send_button(snap)

        # 记录页面已有的成品图，避免把上一轮的旧图当成这次结果
        baseline = set()
        try:
            m0 = re.search(r"\[[\s\S]*\]", evaluate(sid, BASELINE_JS, first=False))
            if m0:
                baseline = {str(x)[:120] for x in json.loads(m0.group(0))}
        except Exception:  # noqa: BLE001
            baseline = set()
        log("基线图 %d 张" % len(baseline))

        sent = False
        # 首选 JS 派发点击（坐标点击会被「Agent 正在控制」浮层挡住）
        r1 = evaluate(sid, SEND_JS)
        time.sleep(3)
        left = evaluate(sid, BOX_EMPTY_JS)
        if "SENT" in r1 and left.strip() in ("0", "1", "2"):
            sent = True
        if not sent and btn:
            bsk(["click", btn, "--session", sid], timeout=60)
            time.sleep(3)
            left = evaluate(sid, BOX_EMPTY_JS)
            sent = left.strip() in ("0", "1", "2")
        if not sent:
            evaluate(sid, ENTER_JS)
            time.sleep(3)
            left = evaluate(sid, BOX_EMPTY_JS)
            sent = left.strip() in ("0", "1", "2")
        if not sent:
            raise RuntimeError("消息发送失败（发送按钮点击无效，输入框仍有内容）")
        log("已发送，等待生图…")

        deadline = time.time() + GEN_TIMEOUT
        last_err = ""
        tick = 0
        while time.time() < deadline:
            time.sleep(3)
            tick += 1
            raw = evaluate(sid, PICK_IMG_JS, first=False)
            try:
                m0 = re.search(r"\[[\s\S]*\]", raw)
                cands = json.loads(m0.group(0)) if m0 else []
            except Exception:  # noqa: BLE001
                cands = []
            for src in cands:
                if not isinstance(src, str):
                    continue
                if str(src)[:120] in baseline:
                    continue
                m = re.search(r'https://[^\s"\']+rc_gen_image[^\s"\']+', src)
                if m:
                    return m.group(0)
            if tick % 4 == 0:  # 每 12 秒看一次页面是否报错
                text = evaluate(sid, PAGE_TEXT_JS)
                for hint in ERR_HINTS:
                    if hint in text:
                        last_err = hint
                        break
                if last_err:
                    break
        raise RuntimeError("生成超时或失败%s" % ("（%s）" % last_err if last_err else ""))
    finally:
        stop_session(sid)


def generate(prompt, n=1):
    urls = []
    with GEN_LOCK:
        for i in range(max(1, min(n, 4))):
            src = generate_one(prompt)
            name, size = download(src)
            log("saved %s (%d bytes)" % (name, size))
            urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
            if i + 1 < n:
                time.sleep(2)
    return urls



# ---------------------------------------------------------------- 千问

_qwen_sid = None
QWEN_LOGIN_HINT = "立即登录"


def qwen_session():
    """复用同一个千问标签页，避免每次重新导航丢设置。"""
    global _qwen_sid
    if not ensure_daemon():
        raise RuntimeError("bsk daemon 不可用，无法驱动浏览器")
    if _qwen_sid:
        try:
            if "ok" in evaluate(_qwen_sid, "(()=>'ok')()"):
                return _qwen_sid
        except Exception:  # noqa: BLE001
            pass
        log("千问会话失效，重建…")
        _qwen_sid = None
    sid = start_session()
    bsk(["navigate", qwen_driver.QWEN_URL, "--session", sid], timeout=120)
    time.sleep(4)
    txt = evaluate(sid, "(()=>document.body.innerText.slice(0,800))()") or ""
    if QWEN_LOGIN_HINT in txt and "图片生成" not in txt:
        stop_session(sid)
        raise RuntimeError("千问未登录，请先在 Chrome 里登录 create.qianwen.com")
    _qwen_sid = sid
    return sid


def _materialize_refs(images):
    """把参考图（data URI / http 地址）落到本地临时文件，供浏览器上传。"""
    out = []
    tmp = Path(tempfile.gettempdir()) / "qwen_refs"
    tmp.mkdir(parents=True, exist_ok=True)
    for i, item in enumerate((images or [])[:3]):
        try:
            if isinstance(item, dict):
                raw = item.get("data") or item.get("url") or ""
                mime = item.get("mime") or "image/png"
            else:
                raw, mime = str(item), "image/png"
            if not raw:
                continue
            if raw.startswith("data:"):
                head, b64 = raw.split(",", 1)
                if ";" in head:
                    mime = head[5:].split(";")[0] or mime
                data = base64.b64decode(b64)
            elif raw.startswith("http://") or raw.startswith("https://"):
                req = urllib.request.Request(raw, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=60) as r:
                    data = r.read()
            else:
                fp = Path(raw)
                if not fp.exists():
                    continue
                data = fp.read_bytes()
            ext = "png" if "png" in mime else ("webp" if "webp" in mime else "jpg")
            fp = tmp / ("ref%d_%s.%s" % (i, uuid.uuid4().hex[:8], ext))
            fp.write_bytes(data)
            out.append(str(fp))
        except Exception as e:  # noqa: BLE001
            log("  参考图准备失败(%d): %s" % (i, e))
    return out


def generate_qwen_images(prompt, n=1, images=None):
    prompt = clean_prompt(prompt, QWEN_PROMPT_LIMIT)
    m = RATIO_RE.search(prompt)
    ratio = (m.group(1).strip() if m else "9:16")
    if ratio not in ("1:1", "4:3", "3:4", "16:9", "9:16", "2:3", "3:2"):
        ratio = "9:16"
    refs = _materialize_refs(images)
    if refs:
        log("  参考图 %d 张" % len(refs))
    urls = []
    with GEN_LOCK:
        for i in range(max(1, min(n, 4))):
            src = qwen_driver.generate_qwen(bsk, qwen_session(), evaluate, log, prompt,
                                            ratio=ratio, refs=refs)
            name, size = download(src)
            log("千问 saved %s (%d bytes)" % (name, size))
            urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
            if i + 1 < n:
                time.sleep(2)
    return urls


# ---------------------------------------------------------------- 聊天

def _msg_text(message):
    """OpenAI 消息的 content 可能是字符串，也可能是 [{type:text,text:...}]。"""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, dict) and part.get("type") in ("text", "input_text"):
                out.append(part.get("text") or "")
        return "".join(out)
    return ""


def _shrink(text, limit):
    """超长文本保留头尾，中间省略，避免豆包输入框吃掉整段后跑题。"""
    if len(text) <= limit:
        return text
    head = int(limit * 0.72)
    tail = limit - head - 40
    return text[:head] + "\n\n……（中间内容过长，已省略）……\n\n" + text[-tail:]


def _shrink_system(text):
    """Toonflow 的 system 里大半是工具与节点说明，豆包网页版用不上，
    太长反而会让它卡住不回复。保留角色设定（头）和当前任务要求（尾）。"""
    text = text.strip()
    if len(text) <= SYSTEM_BUDGET:
        return text
    head = int(SYSTEM_BUDGET * 0.68)
    tail = SYSTEM_BUDGET - head - 24
    return text[:head] + "\n……（中间说明已省略）……\n" + text[-tail:]


def build_chat_prompt(messages):
    """豆包网页一次只能发一条消息，这里把 OpenAI 多轮消息拼成单条提示。"""
    system_parts, turns = [], []
    for m in messages:
        if not isinstance(m, dict):
            continue
        text = _msg_text(m).strip()
        if not text:
            continue
        role = m.get("role")
        if role == "system":
            system_parts.append(text)
        elif role == "assistant":
            turns.append("助手：" + text)
        elif role == "user":
            turns.append("用户：" + text)

    system_text = _shrink_system("\n\n".join(system_parts))
    if len(turns) <= 1:
        prompt = "\n\n".join(["【背景设定】\n" + system_text, turns[0]]) if system_text and turns else (system_text or (turns[0] if turns else ""))
    else:
        body = "\n\n".join(turns[:-1])
        prompt = "\n\n".join(
            p for p in [
                ("【背景设定】\n" + system_text) if system_text else "",
                "【对话历史】\n" + body,
                turns[-1],
            ] if p
        )
    return _shrink(prompt.strip(), MAX_CHAT_CHARS)


def generate_chat(prompt, on_delta=None):
    """驱动豆包网页对话，返回完整回复文本。on_delta 用于流式增量推送。"""
    if not ensure_daemon():
        raise RuntimeError("bsk daemon 不可用，无法驱动浏览器")

    sid = start_session()
    log("chat session=%s prompt=%s" % (sid, prompt[:60]))
    try:
        bsk(["navigate", CHAT_NEW_URL, "--session", sid], timeout=90)
        time.sleep(2)

        box = None
        for _ in range(20):
            snap = snapshot(sid)
            if "登录" in snap and "发消息" not in snap:
                raise RuntimeError("豆包未登录（该浏览器实例登录态失效），请先在 Chrome 里登录 doubao.com")
            box = find_textbox(snap)
            if box:
                break
            time.sleep(1)
        if not box:
            raise RuntimeError("找不到豆包输入框，页面可能未加载完成")

        code, out = bsk(["fill", box, "--value", prompt, "--session", sid], timeout=120)
        if code != 0:
            raise RuntimeError("输入提示词失败: %s" % out.strip()[:200])

        time.sleep(1)
        r1 = evaluate(sid, SEND_JS)
        time.sleep(3)
        left = evaluate(sid, BOX_EMPTY_JS)
        if not ("SENT" in r1 and left.strip() in ("0", "1", "2")):
            snap = snapshot(sid)
            btn = find_send_button(snap)
            if btn:
                bsk(["click", btn, "--session", sid], timeout=60)
                time.sleep(3)
                left = evaluate(sid, BOX_EMPTY_JS)
            if left.strip() not in ("0", "1", "2"):
                raise RuntimeError("消息发送失败（发送按钮点击无效，输入框仍有内容）")
        log("chat 已发送，等待回复…")

        deadline = time.time() + CHAT_TIMEOUT
        last_text = ""
        stable = 0
        while time.time() < deadline:
            time.sleep(2)
            raw = evaluate(sid, MSG_JS, first=False)
            try:
                m = re.search(r"\{[\s\S]*\}", raw)
                payload = json.loads(m.group(0)) if m else {}
            except Exception:  # noqa: BLE001
                payload = {}
            count = int(payload.get("count") or 0)
            text = (payload.get("last") or "").strip()
            if count < 2 or not text:
                continue
            if text != last_text:
                if on_delta and text.startswith(last_text) and len(text) > len(last_text):
                    on_delta(text[len(last_text):])
                last_text = text
                stable = 0
            else:
                stable += 1
                if stable >= 2:  # 连续 4 秒无变化，认为生成结束
                    log("chat 完成 %d 字" % len(last_text))
                    return last_text
        if last_text:
            log("chat 超时返回已有 %d 字" % len(last_text))
            return last_text
        raise RuntimeError("豆包回复超时（%d 秒无内容）" % CHAT_TIMEOUT)
    finally:
        stop_session(sid)



class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 静音默认日志
        pass

    def _send(self, code, payload, ctype="application/json; charset=utf-8"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path in ("/health", "/"):
            return self._send(200, {"ok": True, "instance": INSTANCE, "daemon": daemon_ready()})
        if self.path == "/v1/models":
            return self._send(200, {
                "object": "list",
                "data": [
                    {"id": "doubao-image", "object": "model", "owned_by": "doubao-web"},
                    {"id": "qianwen-image", "object": "model", "owned_by": "qianwen-web"},
                    {"id": "doubao-web", "object": "model", "owned_by": "doubao-web"},
                ],
            })
        if self.path.startswith("/files/"):
            name = os.path.basename(self.path[len("/files/"):])
            path = IMAGE_DIR / name
            if not path.is_file():
                return self._send(404, {"error": "not found"})
            return self._send(200, path.read_bytes(), "image/png")
        return self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if self.path in ("/v1/chat/completions", "/chat/completions"):
            return self._handle_chat()
        if self.path not in ("/v1/images/generations", "/images/generations"):
            return self._send(404, {"error": "not found"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception as e:  # noqa: BLE001
            return self._send(400, {"error": {"message": "invalid json: %s" % e}})

        prompt = (body.get("prompt") or "").strip()
        if not prompt:
            return self._send(400, {"error": {"message": "prompt 不能为空"}})

        model = (body.get("model") or "doubao-image").strip().lower()
        use_qwen = "qianwen" in model or "qwen" in model
        try:
            if use_qwen:
                urls = generate_qwen_images(prompt, int(body.get("n") or 1), body.get("images"))
            else:
                urls = generate(prompt, int(body.get("n") or 1))
        except Exception as e:  # noqa: BLE001
            log("生成失败: %s" % e)
            return self._send(502, {"error": {"message": str(e)}})

        return self._send(200, {
            "created": int(time.time()),
            "model": "qianwen-image" if use_qwen else "doubao-image",
            "data": [{"url": u, "revised_prompt": prompt} for u in urls],
        })

    def _handle_chat(self):  # noqa: C901
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception as e:  # noqa: BLE001
            return self._send(400, {"error": {"message": "invalid json: %s" % e}})

        messages = body.get("messages") or []
        if not messages:
            return self._send(400, {"error": {"message": "messages 不能为空"}})
        prompt = build_chat_prompt(messages)
        if not prompt:
            return self._send(400, {"error": {"message": "prompt 为空"}})

        model = body.get("model") or "doubao-web"
        stream = bool(body.get("stream"))
        cid = "chatcmpl-" + uuid.uuid4().hex[:24]
        created = int(time.time())

        if not stream:
            try:
                with GEN_LOCK:
                    text = generate_chat(prompt)
            except Exception as e:  # noqa: BLE001
                log("chat 失败: %s" % e)
                return self._send(502, {"error": {"message": str(e)}})
            return self._send(200, {
                "id": cid, "object": "chat.completion", "created": created, "model": model,
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            })

        # 流式：SSE 无 Content-Length，靠关闭连接界定结束
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
        except Exception:  # noqa: BLE001
            return

        def emit(delta=None, finish=False):
            chunk = {
                "id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                "choices": [{
                    "index": 0,
                    "delta": {"content": delta} if delta else ({} if finish else {"role": "assistant"}),
                    "finish_reason": "stop" if finish else None,
                }],
            }
            try:
                self.wfile.write(b"data: " + json.dumps(chunk, ensure_ascii=False).encode("utf-8") + b"\n\n")
                self.wfile.flush()
            except Exception:  # noqa: BLE001
                pass

        emit()
        try:
            with GEN_LOCK:
                generate_chat(prompt, on_delta=lambda d: emit(d))
        except Exception as e:  # noqa: BLE001
            log("chat 失败: %s" % e)
            emit("（豆包网页出错：%s）" % e, finish=True)
        else:
            emit(finish=True)
        try:
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except Exception:  # noqa: BLE001
            pass


def main():
    try:  # pythonw / 管道环境下 stdout 可能不可用，中文还可能撞 GBK 编码
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    log("image-bridge 启动 http://127.0.0.1:%d  实例=%s" % (PORT, INSTANCE))
    if ensure_daemon():
        code, out = bsk(["browsers"], timeout=30)
        log("浏览器: %s" % " | ".join(l.strip() for l in out.splitlines()[1:] if l.strip())[:300])
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.serve_forever()


if __name__ == "__main__":
    main()
