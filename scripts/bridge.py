#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
豆包生图桥接服务 (doubao-bridge)

把「bsk 驱动已登录 Chrome 里的豆包网页」包装成 OpenAI 兼容接口，
这样 Toonflow / 其它任何支持 /v1/images/generations 的客户端都能直接用。

接口:
  POST /v1/images/generations   {"model":"doubao-image","prompt":"...","n":1}
  GET  /v1/models
  GET  /files/<name>.png
  GET  /health

仅依赖 Python 标准库 + bsk CLI + 已登录豆包的 Chrome 扩展实例。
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

import baidu_driver
import hunyuan_driver
import jimeng_driver
import qwen_driver
import qw_upload
import wan_driver
import wan27_driver
import runow_driver
import rhai_driver

BSK = os.environ.get("DOUBAO_BSK_BIN", r"C:\Users\Administrator\.local\bin\bsk.exe")
INSTANCE = os.environ.get("DOUBAO_BSK_INSTANCE", "e599e111")
CHAT_URL = "https://www.doubao.com/chat/?from_login=1"
CHAT_NEW_URL = "https://www.doubao.com/chat/"
PORT = int(os.environ.get("DOUBAO_BRIDGE_PORT", "8095"))
BASE_DIR = Path(os.environ.get("DOUBAO_BRIDGE_DIR", r"C:\doubao-bridge"))
IMAGE_DIR = BASE_DIR / "images"
LOG_FILE = BASE_DIR / "bridge.log"

GEN_TIMEOUT = int(os.environ.get("DOUBAO_GEN_TIMEOUT", "240"))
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


def evaluate(sid, js):
    code, out = bsk(["evaluate", js, "--session", sid], timeout=60)
    clean = _clean(out)
    return clean.splitlines()[0].strip() if clean else ""


def evaluate(sid, js, first=True):
    code, out = bsk(["evaluate", js, "--session", sid], timeout=60)
    clean = _clean(out)
    if not clean:
        return ""
    return clean.splitlines()[0].strip() if first else clean


RATIO_RE = re.compile(r"[（(]\s*画面比例\s*([^）)]+)[）)]")


def clean_prompt(raw, limit=400):
    """Toonflow 会把节点上的参考文档全文拼进 prompt（可能上万字），
    豆包网页处理不了，会把它当写稿任务，导致根本不出图。
    这里只保留主描述，比例提示单独带到末尾。
    limit：不同引擎容忍度不同（豆包 400，千问/混元 1200）。"""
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
    return p or raw.strip()[:limit]


def download(url, referer=None):
    if not referer:
        if "qianwen" in url or "quark" in url:
            referer = "https://create.qianwen.com/"
        else:
            referer = "https://www.doubao.com/"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
    with urllib.request.urlopen(req, timeout=180) as r:
        data = r.read()
    if not data or len(data) < 20000:
        raise RuntimeError("下载到的图片无效（%d 字节）" % len(data))
    if data[:4] == b"RIFF":
        ext = ".webp"
    elif data[:8] == b"\x89PNG\r\n\x1a\n":
        ext = ".png"
    elif data[:2] == b"\xff\xd8":
        ext = ".jpg"
    else:
        ext = ".png"
    name = uuid.uuid4().hex + ext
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
    """豆包网页版生图 —— 裸 CDP 直连（bsk 0.6.0 在夸克上 fill/evaluate 全报
    shared page control or observation changed，只能绕开）。"""
    import doubao_cdp_driver
    prompt = clean_prompt(prompt)
    urls = []
    with GEN_LOCK:
        for i in range(max(1, min(n, 4))):
            srcs = doubao_cdp_driver.generate(prompt, timeout=int(os.environ.get("DOUBAO_GEN_TIMEOUT", "300")))
            src = srcs[0]
            name, size = download(src, "https://www.doubao.com/")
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


def _materialize_refs(images, limit=3):
    """把参考图（data URI / http 地址）落到本地临时文件，供浏览器上传。"""
    out = []
    tmp = Path(tempfile.gettempdir()) / "qwen_refs"
    tmp.mkdir(parents=True, exist_ok=True)
    for i, item in enumerate((images or [])[:limit]):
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
    prompt = clean_prompt(prompt)
    m = RATIO_RE.search(prompt)
    ratio = (m.group(1).strip() if m else "9:16")
    if ratio not in ("1:1", "4:3", "3:4", "16:9", "9:16", "2:3", "3:2"):
        ratio = "9:16"
    refs = _materialize_refs(images)
    if refs:
        log("  参考图 %d 张" % len(refs))
    urls = []
    driver = os.environ.get("QWEN_DRIVER", "cdp").lower()
    cdp = None
    if driver == "cdp":
        # CDP 直连：绕开 bsk 在夸克上的 context/observation 冲突
        try:
            sys.path.insert(0, r"C:\Users\Administrator\WorkBuddy\toonflow-storyboard-pipeline\scripts")
            import cdp_qwen as cdp
            log("  千问走 CDP 直连")
        except Exception as e:  # noqa: BLE001
            log("  CDP 不可用(%s)，回退 bsk" % e)
            cdp = None
            driver = "bsk"
    with GEN_LOCK:
        for i in range(max(1, min(n, 4))):
            if driver == "cdp" and cdp is not None:
                src = cdp.generate_qwen(prompt, ratio=ratio, refs=refs, log=log,
                                        timeout=int(os.environ.get("QWEN_TIMEOUT", "900")))
            else:
                src = qwen_driver.generate_qwen(bsk, qwen_session(), evaluate, log, prompt,
                                                ratio=ratio, refs=refs)
            if not src:
                log("千问未取到图片 URL，跳过本次")
                continue
            name, size = download(src)
            log("千问 saved %s (%d bytes)" % (name, size))
            urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
            if i + 1 < n:
                time.sleep(2)
    return urls


# ---------------------------------------------------------------- 混元（元宝）

def hunyuan_ready():
    """探测混元通道：夸克 CDP 端口 + 元宝登录态。"""
    try:
        return hunyuan_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_hunyuan_images(prompt, n=1, images=None):
    """元宝网页版：文生图。参考图暂不上传（元宝不支持参考图入参），需要一致性走千问。"""
    prompt = clean_prompt(prompt, limit=1200)
    if images:
        log("  混元：不支持参考图，本次忽略 %d 张" % len(images))
    urls = []
    with GEN_LOCK:
        left = max(1, min(int(n or 1), 4))
        while left > 0:
            batch = hunyuan_driver.generate(
                log=log, prompt=prompt, n=left,
                timeout=int(os.environ.get("HUNYUAN_GEN_TIMEOUT", "240")))
            for src in batch:
                name, size = download(src, "https://yuanbao.tencent.com/")
                log("混元 saved %s (%d bytes)" % (name, size))
                urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
                left -= 1
                if left <= 0:
                    break
            if not batch:
                break
    return urls


# ---------------------------------------------------------------- 即梦 / 百度

def jimeng_ready():
    try:
        return jimeng_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_jimeng_images(prompt, n=1, images=None):
    """即梦网页版：图片生成。不支持参考图入参（走 drop 上传另做），需要一致性走千问。"""
    prompt = clean_prompt(prompt, limit=1200)
    if images:
        log("  即梦：暂不支持参考图，本次忽略 %d 张" % len(images))
    urls = []
    with GEN_LOCK:
        left = max(1, min(int(n or 1), 4))
        while left > 0:
            batch = jimeng_driver.generate(
                prompt,
                ratio=os.environ.get("JIMENG_RATIO", "9:16"),
                timeout=int(os.environ.get("JIMENG_GEN_TIMEOUT", "420")),
                log=log)
            for src in batch:
                name, size = download(src, "https://jimeng.jianying.com/")
                log("即梦 saved %s (%d bytes)" % (name, size))
                urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
                left -= 1
                if left <= 0:
                    break
            if not batch:
                break
    return urls


def baidu_ready():
    try:
        return baidu_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_baidu_images(prompt, n=1, images=None):
    """百度文心助手：图片生成（864px 带「百度AI」水印）。"""
    prompt = clean_prompt(prompt, limit=1200)
    if images:
        log("  百度：暂不支持参考图，本次忽略 %d 张" % len(images))
    urls = []
    with GEN_LOCK:
        left = max(1, min(int(n or 1), 4))
        while left > 0:
            batch = baidu_driver.generate(
                prompt,
                ratio=os.environ.get("BAIDU_RATIO", "9:16"),
                timeout=int(os.environ.get("BAIDU_GEN_TIMEOUT", "420")),
                log=log)
            for src in batch:
                name, size = download(src, "https://wenxin.baidu.com/")
                log("百度 saved %s (%d bytes)" % (name, size))
                urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
                left -= 1
                if left <= 0:
                    break
            if not batch:
                break
    return urls


# ---------------------------------------------------------------- 万相（create.wan.video）

def wan_ready():
    try:
        return wan_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_wan_images(prompt, n=1, images=None):
    """通义万相网页版：文生图。一次提交固定出 4 张（2 积分），按 n 截取。

    参考图暂不上传（走的是纯文生图 tab），需要人物一致性请用千问。
    """
    prompt = clean_prompt(prompt, limit=1200)
    if images:
        log("  万相：暂不支持参考图，本次忽略 %d 张" % len(images))
    m = RATIO_RE.search(prompt)
    ratio = (m.group(1).strip() if m else os.environ.get("WAN_RATIO", "9:16"))
    if ratio not in ("1:1", "16:9", "9:16", "4:3", "3:4"):
        ratio = "9:16"
    model = os.environ.get("WAN_MODEL", "wan2.7-pro")
    res = os.environ.get("WAN_RES", "2K")
    urls = []
    with GEN_LOCK:
        batch = wan_driver.generate(
            prompt, ratio=ratio, res=res, model=model,
            timeout=int(os.environ.get("WAN_GEN_TIMEOUT", "600")), log=log)
        for src in batch:
            name, size = download(src, "https://create.wan.video/")
            log("万相 saved %s (%d bytes)" % (name, size))
            urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
            if len(urls) >= max(1, min(int(n or 1), 4)):
                break
    return urls


# ---------------------------------------------------------------- wan27ai.org（第三方，需充值）

def wan27_ready():
    try:
        return wan27_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_wan27_images(prompt, n=1, images=None):
    """wan27ai.org 第三方 Wan 2.7：文生图 / 图生图（最多 9 张参考图）。

    ⚠️ 计费：1K=20 / 2K=30 / 4K=40 credits，匿名访客每天只给 10 个 →
    免费额度连一张都出不了，必须充值（$1/100 credits）。额度不够会立刻报错。
    """
    prompt = clean_prompt(prompt, limit=1900)
    refs = _materialize_refs(images, limit=9)
    if refs:
        log("  wan27ai：参考图 %d 张" % len(refs))
    res = os.environ.get("WAN27_RES", "2K")
    urls = []
    with GEN_LOCK:
        left = max(1, min(int(n or 1), 4))
        while left > 0:
            batch = wan27_driver.generate(
                prompt, res=res, refs=refs or None,
                timeout=int(os.environ.get("WAN27_GEN_TIMEOUT", "420")), log=log)
            for src in batch:
                name, size = download(src, "https://wan27ai.org/")
                log("wan27ai saved %s (%d bytes)" % (name, size))
                urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
                left -= 1
                if left <= 0:
                    break
            if not batch:
                break
    return urls


# ---------------------------------------------------------------- RunningHub Runow（免费）

def runow_ready():
    try:
        return runow_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_runow_images(prompt, n=1, images=None):
    """RunningHub「Runow」网页版：文生图 / 参考图生图（最多 6 张）。

    默认走模型「全能图片2.0-低价版」。⚠️ 该模型只在**新额度没用完时免费**：
    实测前 3~4 张计费 `free:true`，用完后 1K/2K 每张 19 积分、4K 30 积分，
    所以**不进 auto 链路**，只有节点里显式选它才调用。
    参考图上传后站点按「图片 1/图片 2…」编号，提示词写 {{ref 1}} 可精确引用。
    """
    prompt = clean_prompt(prompt, limit=1200)
    refs = _materialize_refs(images, limit=6)
    if refs:
        log("  runow：参考图 %d 张" % len(refs))
    m = RATIO_RE.search(prompt)
    ratio = (m.group(1).strip() if m else os.environ.get("RUNOW_RATIO", "9:16"))
    if ratio not in ("1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9"):
        ratio = "9:16"
    model = os.environ.get("RUNOW_MODEL", runow_driver.FREE_MODEL)
    res = os.environ.get("RUNOW_RES", "2K")
    urls = []
    with GEN_LOCK:
        left = max(1, min(int(n or 1), 4))
        while left > 0:
            batch = runow_driver.generate(
                prompt, ratio=ratio, res=res, model=model, refs=refs or None,
                timeout=int(os.environ.get("RUNOW_GEN_TIMEOUT", "600")), log=log)
            for src in batch:
                name, size = download(src, "https://www.runninghub.cn/")
                log("runow saved %s (%d bytes)" % (name, size))
                urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
                left -= 1
                if left <= 0:
                    break
            if not batch:
                break
    return urls


# ---------------------------------------------------------------- RunningHub 国际站 Runow

def rhai_ready():
    try:
        return rhai_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_rhai_images(prompt, n=1, images=None):
    """RunningHub 国际站（runninghub.ai）「Runow」文生图 / 参考图生图。

    默认模型 `Nano Banana2-Low-Cost`（2026-12-03 全量扫描里与
    `GPT Image2.0-Low-Cost` 并列最便宜的「免费」档；次便宜是
    `Nano Banana2-Lite-Low-Cost` 6.8 积分）。
    一次提交 1 张，按 n 循环；参考图最多 6 张。
    """
    prompt = clean_prompt(prompt, limit=1200)
    refs = _materialize_refs(images, limit=6)
    if refs:
        log("  runow.ai：参考图 %d 张" % len(refs))
    m = RATIO_RE.search(prompt)
    ratio = (m.group(1).strip() if m else os.environ.get("RHAI_RATIO", "9:16"))
    if ratio not in ("1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9"):
        ratio = "9:16"
    model = os.environ.get("RHAI_MODEL", rhai_driver.FREE_MODEL)
    res = os.environ.get("RHAI_RES", "2K")
    urls = []
    with GEN_LOCK:
        left = max(1, min(int(n or 1), 4))
        while left > 0:
            batch = rhai_driver.generate(
                prompt, ratio=ratio, res=res, model=model, refs=refs or None,
                timeout=int(os.environ.get("RHAI_GEN_TIMEOUT", "600")), log=log)
            for src in batch:
                name, size = download(src, "https://www.runninghub.ai/")
                log("runow.ai saved %s (%d bytes)" % (name, size))
                urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
                left -= 1
                if left <= 0:
                    break
            if not batch:
                break
    return urls


# ---------------------------------------------------------------- 引擎调度 / 降级

# 全部可选通道（供 /v1/models、/v1/engines、model 关键字路由使用）
ENGINES = ("doubao", "qianwen", "wan", "runow", "rhai", "hunyuan", "jimeng", "baidu", "wan27")
# 自动降级顺序：wan27ai 是第三方付费站、两个 runow 会按积分计费，
# 三者都不进默认链路，只有显式指定 model 时才用（避免静默扣费）
AUTO_ORDER = ("doubao", "qianwen", "wan", "hunyuan", "jimeng", "baidu")
ENGINE_LABEL = {"doubao": "豆包", "qianwen": "千问", "wan": "通义万相",
                "runow": "RunningHub", "rhai": "RunningHub国际站",
                "hunyuan": "混元", "jimeng": "即梦",
                "baidu": "百度文心", "wan27": "wan27ai"}

# 额度/风控类失败：允许一次「合规重试」，再不行直接换引擎
QUOTA_HINTS = ("额度", "积分", "次数", "上限", "会员", "充值", "购买", "余额",
               "不足", "用完", "免费")
RISK_HINTS = ("风控", "风险", "违规", "不合规", "敏感", "频繁", "拒绝", "无法生成")


def _classify_error(msg):
    text = msg or ""
    if any(k in text for k in QUOTA_HINTS):
        return "quota"
    if any(k in text for k in RISK_HINTS):
        return "risk"
    return "other"


def _compliant(prompt):
    """合规化重试用的提示词：去掉容易触发风控的表述，保留画面主体。"""
    p = prompt
    # 【参考图使用规则】整段对生图引擎没有额外价值，还会拉长触发限制
    p = re.sub(r"【参考图使用规则】[\s\S]*?(?=【|$)", "", p)
    p = re.sub(r"参考图只用于[^\n]*", "", p)
    # 敏感词做中性替换
    for bad, good in (("血", "红色"), ("尸", "古物"), ("墓", "古迹"), ("杀", "制服"),
                      ("监狱", "高大建筑"), ("断腿", "腿部固定")):
        p = p.replace(bad, good)
    p = re.sub(r"\s*\n\s*", "\n", p).strip()
    return p[:1200]


def _run_engine(engine, prompt, n, images):
    if engine == "doubao":
        return generate(prompt, n)
    if engine == "qianwen":
        return generate_qwen_images(prompt, n, images)
    if engine == "wan":
        return generate_wan_images(prompt, n, images)
    if engine == "runow":
        return generate_runow_images(prompt, n, images)
    if engine == "rhai":
        return generate_rhai_images(prompt, n, images)
    if engine == "hunyuan":
        return generate_hunyuan_images(prompt, n, images)
    if engine == "jimeng":
        return generate_jimeng_images(prompt, n, images)
    if engine == "baidu":
        return generate_baidu_images(prompt, n, images)
    if engine == "wan27":
        return generate_wan27_images(prompt, n, images)
    raise RuntimeError("未知引擎: %s" % engine)


def generate_with_fallback(prompt, n=1, images=None, prefer=None, allow_fallback=True):
    """按优先级逐个引擎尝试；额度/风控失败先合规重试一次，再换下一个引擎。

    返回 (urls, engine, attempts)
    """
    order = [e for e in AUTO_ORDER]
    if prefer in ENGINES:
        if prefer in order:
            order.remove(prefer)
        order.insert(0, prefer)
    if not allow_fallback:
        order = order[:1]

    failures = []
    for engine in order:
        for attempt in (1, 2):
            use_prompt = prompt if attempt == 1 else _compliant(prompt)
            t0 = time.time()
            log("→ 引擎 %s 第 %d 次（%.0fs 起）" % (ENGINE_LABEL[engine], attempt, t0 % 10000))
            try:
                urls = _run_engine(engine, use_prompt, n, images)
                log("✓ %s 成功，用时 %.0fs" % (ENGINE_LABEL[engine], time.time() - t0))
                return urls, engine, attempt
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                kind = _classify_error(msg)
                log("✗ %s 失败[%s]: %s" % (ENGINE_LABEL[engine], kind, msg[:160]))
                failures.append("%s: %s" % (ENGINE_LABEL[engine], msg[:80]))
                # 额度/风控 → 允许一次合规重试；其它错误直接换引擎
                if kind in ("quota", "risk") and attempt == 1:
                    continue
                break
    raise RuntimeError("所有引擎都失败 → " + " | ".join(failures))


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
    """驱动豆包网页对话，返回完整回复文本。on_delta 用于流式增量推送。

    走裸 CDP（和生图同一条路）：bsk 0.6.0 在夸克上对 doubao.com/chat 取 snapshot
    会报 "Chrome blocked CDP access to another extension's content in this tab"，
    拿不到输入框 → 「找不到豆包输入框」。裸 CDP 直连夸克的 9333 调试端口没问题。
    """
    import doubao_cdp_driver
    log("chat prompt(%d字)=%s" % (len(prompt), prompt[:300].replace("\n", " ⏎ ")))
    # 注意：调用方（_handle_chat）已经持有 GEN_LOCK，这里绝不能再拿一次，
    # 否则非重入的 threading.Lock 会自死锁。
    return doubao_cdp_driver.chat(
        prompt,
        timeout=int(os.environ.get("DOUBAO_CHAT_TIMEOUT", "180")),
        log=log,
        on_delta=on_delta,
    )


def _generate_chat_bsk(prompt, on_delta=None):
    """旧版 bsk 驱动（保留作参考，当前 bsk 对豆包页取不到 snapshot）。"""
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
                    {"id": "auto-image", "object": "model", "owned_by": "auto",
                     "description": "按优先级 豆包→千问→万相→混元→即梦→百度 自动降级"},
                    {"id": "doubao-image", "object": "model", "owned_by": "doubao-web"},
                    {"id": "qianwen-image", "object": "model", "owned_by": "qianwen-web"},
                    {"id": "wan-image", "object": "model", "owned_by": "wan-web"},
                    {"id": "runow-image", "object": "model", "owned_by": "runninghub.cn",
                     "description": "RunningHub Runow 全能图片2.0-低价版（免费，2K 无水印原图仅左上角淡标）"},
                    {"id": "rhai-image", "object": "model", "owned_by": "runninghub.ai",
                     "description": "RunningHub 国际站 Nano Banana2-Low-Cost（免费档，2K 9:16 出 1440×2580）"},
                    {"id": "hunyuan-image", "object": "model", "owned_by": "yuanbao-web"},
                    {"id": "jimeng-image", "object": "model", "owned_by": "jimeng-web"},
                    {"id": "baidu-image", "object": "model", "owned_by": "wenxin-web"},
                    {"id": "wan27-image", "object": "model", "owned_by": "wan27ai",
                     "description": "第三方 wan27ai.org（支持 9 张参考图，但有偿，免费额度不足）"},
                    {"id": "doubao-web", "object": "model", "owned_by": "doubao-web"},
                ],
            })
        if self.path == "/v1/engines":
            st = {"order": list(AUTO_ORDER), "wan": wan_ready(), "runow": runow_ready(),
                  "rhai": rhai_ready(),
                  "hunyuan": hunyuan_ready(),
                  "jimeng": jimeng_ready(), "baidu": baidu_ready(), "wan27": wan27_ready()}
            try:
                st["daemon"] = daemon_ready()
            except Exception:  # noqa: BLE001
                st["daemon"] = False
            return self._send(200, st)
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

        model = (body.get("model") or "auto").strip().lower()
        if "hunyuan" in model or "yuanbao" in model:
            prefer = "hunyuan"
        elif "qianwen" in model or "qwen" in model:
            prefer = "qianwen"
        elif "wan27" in model or "wan-27ai" in model:
            prefer = "wan27"
        elif "rhai" in model or "runninghub.ai" in model or "runninghub-ai" in model:
            prefer = "rhai"
        elif "runow" in model or "runninghub" in model or "rh-image" in model:
            prefer = "runow"
        elif "wan" in model or "wanx" in model or "wanxiang" in model:
            prefer = "wan"
        elif "jimeng" in model or "dreamina" in model:
            prefer = "jimeng"
        elif "baidu" in model or "wenxin" in model or "yiyan" in model:
            prefer = "baidu"
        elif "doubao" in model:
            prefer = "doubao"
        else:
            prefer = None            # auto：完全按 豆包→千问→混元→即梦→百度 优先级
        allow_fb = body.get("fallback")
        if allow_fb is None:
            allow_fb = os.environ.get("BRIDGE_FALLBACK", "1") not in ("0", "false", "no")
        try:
            urls, engine, attempt = generate_with_fallback(
                prompt, int(body.get("n") or 1), body.get("images"),
                prefer=prefer, allow_fallback=bool(allow_fb))
        except Exception as e:  # noqa: BLE001
            log("生成失败: %s" % e)
            return self._send(502, {"error": {"message": str(e)}})

        return self._send(200, {
            "created": int(time.time()),
            "model": "%s-image" % engine,
            "engine": engine,
            "engine_label": ENGINE_LABEL.get(engine, engine),
            "attempt": attempt,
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
    log("doubao-bridge 启动 http://127.0.0.1:%d  实例=%s" % (PORT, INSTANCE))
    if ensure_daemon():
        code, out = bsk(["browsers"], timeout=30)
        log("浏览器: %s" % " | ".join(l.strip() for l in out.splitlines()[1:] if l.strip())[:300])
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.serve_forever()


if __name__ == "__main__":
    main()
