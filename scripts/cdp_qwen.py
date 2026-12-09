#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""千问生图（CDP 直连版）—— 绕开 bsk 0.6 的 cooperation context 限制。

夸克实例（CDP 9333）里有千问登录态，但被第三方扩展 iframe 污染，bsk sync 必失败。
CDP Runtime.evaluate 不受该限制，直接复用页面 JS 即可。

接口（供 bridge.py 调用，签名对齐 qwen_driver.generate_qwen）：
    generate_qwen(prompt, ratio="9:16", timeout=200, refs=None, log=print) -> 图片直链
"""
import json
import re
import time
import urllib.request
from pathlib import Path

import websocket

CDP_PORT = 9333
QWEN_URL = "https://create.qianwen.com/r/ai-studio-pc/main/gen?tab=image"
_IMGS_JS = (
    "(()=>{const a=[...document.querySelectorAll('img')].filter(i=>i.naturalWidth>=400)"
    ".map(i=>(i.src||''));"
    "const b=[...document.querySelectorAll('*')].map(e=>getComputedStyle(e).backgroundImage)"
    ".filter(s=>s&&s.indexOf('url(')>=0).map(s=>s.slice(s.indexOf('(')+1,s.lastIndexOf(')')).replace(/[\"']/g,''));"
    "const all=[...a,...b].filter(s=>s&&s.length>40&&s.indexOf('data:')!==0"
    "&&(s.indexOf('yes-file.uc.cn')>=0||s.indexOf('aistudio')>=0||s.indexOf('quark-aistudio')>=0"
    "||s.indexOf('images.quark.cn')>=0));"
    "return JSON.stringify([...new Set(all)])})()"
)
_BUSY_JS = (
    "(()=>{const t=document.body.innerText||'';"
    "return /正在生成|AI加速绘图/.test(t)||/\\d{1,3}%/.test(t)?'BUSY':'IDLE'})()"
)
_ERR_HINTS = ["积分不足", "积分已用完", "余额不足", "额度不足", "额度已用完",
              "生成失败", "内容不合规", "违规", "请稍后再试"]
_ERR_SCAN_JS = (
    "(()=>{const t=document.body.innerText||'';"
    "const ks=" + json.dumps(_ERR_HINTS, ensure_ascii=False) + ";"
    "const hit=ks.filter(k=>t.indexOf(k)>=0);return hit.length?hit.join(','):'NONE'})()"
)
_SET_PROMPT_JS = None  # 动态生成
_CLICK_GEN_JS = (
    "(()=>{const sp=[...document.querySelectorAll('span')]"
    ".find(e=>(e.textContent||'').trim()==='立即生成'&&e.children.length===0);"
    "if(!sp)return 'NO_BTN';"
    "const o={bubbles:true,cancelable:true,view:window,composed:true};"
    "for(const t of ['pointerdown','mousedown','pointerup','mouseup','click'])"
    "{sp.dispatchEvent(t.indexOf('pointer')===0?new PointerEvent(t,o):new MouseEvent(t,o))}"
    "return 'CLICKED'})()"
)

_ws = None
_id = 0
_WS = {}  # role ('create'/'gallery') -> websocket


def _find_page(role):
    """锁定唯一工作页：优先 CDP_TARGET_ID 指定的，否则选有结果图的页。

    多开 bsk session 会不断新建千问页，导致结果分散、基线错乱。
    必须固定一个页面操作。
    """
    import os
    targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/list", timeout=10))
    pages = [t for t in targets if "create.qianwen.com" in (t.get("url") or "") and t.get("type") == "page"]
    if not pages:
        raise RuntimeError("CDP 里找不到千问页面，请先在夸克打开 create.qianwen.com 并登录")
    fixed = os.environ.get("CDP_TARGET_ID", "")
    if fixed:
        hit = [t for t in pages if t.get("id", "").startswith(fixed)]
        if hit:
            return hit[0], websocket.create_connection(hit[0]["webSocketDebuggerUrl"],
                                                        timeout=30, suppress_origin=True)
    # 无指定时：选 CDN 图最多的页（结果最全），其次第一个
    best, best_n = pages[0], -1
    for t in pages:
        try:
            ws = websocket.create_connection(t["webSocketDebuggerUrl"], timeout=10, suppress_origin=True)
            ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                "params": {"expression": (
                                    "[...document.querySelectorAll('img')]"
                                    ".filter(i=>(i.src||'').indexOf('aistudio-cdn')>=0).length"
                                ), "returnByValue": True}}))
            while True:
                m = json.loads(ws.recv())
                if m.get("id") == 1:
                    n = m.get("result", {}).get("result", {}).get("value") or 0
                    break
            ws.close()
            if n > best_n:
                best, best_n = t, n
        except Exception:  # noqa: BLE001
            pass
    pages = [best]  # 只操作最优页
    for t in pages:
        try:
            ws = websocket.create_connection(t["webSocketDebuggerUrl"], timeout=15, suppress_origin=True)
            ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                "params": {"expression": (
                                    "document.querySelectorAll('textarea').length>0?'CREATE':"
                                    "(document.body.innerText.indexOf('再次生成')>=0?'GALLERY':'OTHER')"
                                ), "returnByValue": True}}))
            role_found = None
            while True:
                m = json.loads(ws.recv())
                if m.get("id") == 1:
                    role_found = m.get("result", {}).get("result", {}).get("value")
                    break
            if role_found == role or (role == "create" and role_found == "CREATE") or (role == "gallery" and role_found == "GALLERY"):
                return t, ws
            ws.close()
        except Exception:  # noqa: BLE001
            pass
    # 兜底：返回第一个
    t = pages[0]
    return t, websocket.create_connection(t["webSocketDebuggerUrl"], timeout=30, suppress_origin=True)


def _connect(role="create"):
    global _ws
    if role in _WS and _WS[role]:
        try:
            _WS[role].send(json.dumps({"id": 999999, "method": "Runtime.evaluate",
                                       "params": {"expression": "1", "returnByValue": True}}))
            return _WS[role]
        except Exception:  # noqa: BLE001
            _WS[role] = None
    t, ws = _find_page(role)
    _WS[role] = ws
    if role == "create":
        _ws = ws
    return ws


def mouse_click(x, y):
    """CDP 真实鼠标点击（绕过前端事件拦截）。"""
    ws = _connect()
    for mid, typ in enumerate(("mousePressed", "mouseReleased"), start=9000):
        ws.send(json.dumps({"id": mid, "method": "Input.dispatchMouseEvent",
                            "params": {"type": typ, "x": x, "y": y, "button": "left", "clickCount": 1}}))
        deadline = time.time() + 10
        while time.time() < deadline:
            m = json.loads(ws.recv())
            if m.get("id") == mid:
                break


def ev(js, timeout=30, role="create"):
    global _id
    ws = _connect(role)
    _id += 1
    mid = _id
    ws.send(json.dumps({"id": mid, "method": "Runtime.evaluate",
                        "params": {"expression": js, "returnByValue": True, "awaitPromise": True}}))
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            m = json.loads(ws.recv())
        except Exception:  # noqa: BLE001
            _ws = None
            raise
        if m.get("id") == mid:
            if "exceptionDetails" in m.get("result", {}):
                return "ERR:" + str(m["result"]["exceptionDetails"].get("text", ""))[:100]
            return m.get("result", {}).get("result", {}).get("value")
    return None


def _set_prompt(text):
    payload = json.dumps(text, ensure_ascii=False)
    return (
        "(()=>{const t=document.querySelector('textarea');if(!t)return 'NO_TEXTAREA';"
        "const set=Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype,'value').set;"
        "set.call(t," + payload + ");"
        "t.dispatchEvent(new Event('input',{bubbles:true}));"
        "t.dispatchEvent(new Event('change',{bubbles:true}));"
        "return 'SET '+t.value.length})()"
    )


def upload_ref(path, max_side=768, min_side=240):
    """把本地图片 base64 分块注入页面，塞进 input[type=file] 并派发 change。

    ⚠️ 千问页面硬校验：渐变报红字「请选择分辨率范围为[240, 8000]的图片」，
    长边小于 240（比如 216×384 的缩略素材）会被**静默拒绝**，槽位不增加。
    所以这里两头都归一：长边压到 768 以内、短边不足 240 就放大到 240。
    透明 PNG 先把 alpha 合到白底，否则 convert('RGB') 会变成一片黑。
    """
    import base64
    import mimetypes
    raw = Path(path).read_bytes()
    mime = mimetypes.guess_type(path)[0] or "image/png"
    try:
        import io
        from PIL import Image
        im = Image.open(path)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
        w, h = im.size
        scale = min(1.0, max_side / max(w, h)) if max(w, h) else 1.0
        if min(w, h) * scale < min_side:
            scale = min_side / min(w, h)          # 太小 → 放大（千问要求 ≥240）
        if abs(scale - 1.0) > 1e-6:
            im = im.resize((max(1, int(round(w * scale))),
                            max(1, int(round(h * scale)))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85, optimize=True)
        raw = buf.getvalue()
        mime = "image/jpeg"
    except ImportError:
        pass
    b64 = base64.b64encode(raw).decode()
    ext = "jpg" if mime == "image/jpeg" else ("webp" if "webp" in mime else "png")
    ev("(()=>{window.__qb='';return 'INIT'})()")
    chunk = 24000
    for i in range(0, len(b64), chunk):
        r = ev('(()=>{window.__qb+="%s";return window.__qb.length})()' % b64[i:i + chunk])
        if not r or r == "INIT":
            raise RuntimeError("参考图分块注入失败: %s" % r)
    js = (
        "(()=>{const b=atob(window.__qb);const a=new Uint8Array(b.length);"
        "for(let i=0;i<b.length;i++)a[i]=b.charCodeAt(i);"
        "const f=new File([a],'ref." + ext + "',{type:'" + mime + "'});"
        "const dt=new DataTransfer();dt.items.add(f);"
        "const inp=document.querySelector('input[type=file]');"
        "if(!inp)return 'NO_INPUT';"
        "inp.files=dt.files;"
        "inp.dispatchEvent(new Event('change',{bubbles:true}));"
        "return 'OK '+f.size})()"
    )
    return ev(js)


# 参考图区（编辑器里的 imageSlotWrapper）当前挂了几张
_SLOT_JS = "[...document.querySelectorAll('[class*=imageSlotWrapper]')].length"


def _slot_count():
    try:
        return int(ev(_SLOT_JS) or 0)
    except Exception:  # noqa: BLE001
        return 0


def clear_refs(timeout=12):
    """清空参考图区。

    ⚠️ 千问页面**提交后不会自动清空**参考区，而且对同一张图**去重**
    （重复上传会弹「已存在相同的图片」）。
    上一单的残留会让这一单的图被挤到别的序号上 → ref 1/2/3 错位，
    表现就是「明明传了 3 张，成图只用了 2 张的人物」。
    所以每次生成前必须先清空。
    """
    t0 = time.time()
    while time.time() - t0 < timeout:
        if _slot_count() == 0:
            return 0
        ev("(()=>{const b=document.querySelector('[class*=mediaCardClose]');if(b)b.click();return 1})()")
        time.sleep(0.4)
    return _slot_count()


def _toast():
    """页面右上角的红字/提示（上传失败的原因都在这里）。"""
    try:
        return ev("(()=>{const t=[...document.querySelectorAll("
                  "'[class*=toast],[class*=Toast],[role=alert],[class*=message]')]"
                  ".map(x=>(x.innerText||'').trim()).filter(Boolean);"
                  "return t.join(' | ')||''})()") or ""
    except Exception:  # noqa: BLE001
        return ""


def upload_refs(paths, log=print, wait=12):
    """按顺序挂参考图，每张都**等页面真的出现槽位**才算成功（最多重试 1 次）。

    旧实现只 upload_ref 后 sleep(1.5) 就走人，页面异步落位时第三张会被吞掉，
    于是出现「只挂了 2 张」；而且从不校验，出图后也看不出少了哪张。
    """
    if not paths:
        return 0
    left = clear_refs()
    if left:
        log("  千问：清掉上次残留参考图 %d 张" % left)
    expect = len(paths)
    for i, p in enumerate(paths):
        ok = False
        for attempt in (1, 2):
            r = upload_ref(p)
            deadline = time.time() + wait
            while time.time() < deadline:
                time.sleep(0.5)
                if _slot_count() >= i + 1:
                    ok = True
                    break
            if ok:
                log("  千问：参考图 %d/%d 已挂上（%s）" % (i + 1, expect, Path(p).name))
                break
            log("  千问：参考图 %d/%d 没挂上（%s），%s%s"
                % (i + 1, expect, r, "重试一次" if attempt == 1 else "放弃",
                   ("，页面提示：" + _toast()) if _toast() else ""))
            time.sleep(1)
        if not ok:
            raise RuntimeError(
                "千问参考图只挂上 %d/%d 张，已中止以免出假图（页面提示：%s）"
                % (_slot_count(), expect, _toast() or "无"))
    got = _slot_count()
    if got < expect:
        raise RuntimeError("千问参考图只挂上 %d/%d 张，已中止以免出假图" % (got, expect))
    log("  千问：参考图 %d/%d 已在页面上就位" % (got, expect))
    return got


def _imgs(role="gallery"):
    raw = ev(_IMGS_JS, role=role) or "[]"
    try:
        return set(json.loads(raw))
    except Exception:  # noqa: BLE001
        m = re.search(r"\[[\s\S]*\]", raw)
        return set(json.loads(m.group(0))) if m else set()


def full_src(url, tries=8, log=print):
    """刚出图的 img.src 可能缺 auth_key 签名（下载 403）。
    按 13 位时间戳回页面匹配带签名的完整 src。"""
    m = re.search(r"(\d{13})", url)
    if not m:
        return url
    ts = m.group(1)
    if "auth_key" in url:
        return url
    for i in range(tries):
        raw = ev("JSON.stringify([...document.querySelectorAll('img[src*=aistudio-cdn]')]"
                 ".map(i=>i.getAttribute('src')))") or "[]"
        try:
            for u in json.loads(raw):
                if ts in (u or "") and "auth_key" in (u or ""):
                    log("  补全签名（第%d次尝试）" % (i + 1))
                    return u
        except Exception:  # noqa: BLE001
            pass
        time.sleep(3)
    return url


def generate_qwen(prompt, ratio="9:16", timeout=900, refs=None, log=print):
    log("  CDP千问：%s" % prompt[:50])
    # 页面已在创作页，不导航（保登录态）
    err = ev(_ERR_SCAN_JS)
    if err and "NONE" not in err and any(k in err for k in _ERR_HINTS):
        raise RuntimeError("千问额度不足/错误：%s" % err)

    if refs:
        upload_refs(refs, log=log)

    # 基线：从创作页记录当前图库（结果图直接显示在创作页）
    def _base(u):
        return u.split("?")[0]

    def _result_urls():
        """创作页结果区的 aistudio-cdn 生成图，按主 URL 去重（忽略 auth_key 变化）。
        返回 None 表示 JS 执行失败（不该据此判断'没有新图'）。"""
        # 只认 quark-aistudio-cdn-v2（<13位时间戳>-xxx.png），
        # qwen-aistudio-cdn 全是上传参考图的 ref.png 预览，不是生成结果！
        # 用 CSS 属性选择器：遍历所有 img 再读 .src 会因某些特殊 img 抛异常（ERR:Uncaught）
        js = ("JSON.stringify([...document.querySelectorAll('img[src*=quark-aistudio-cdn]')]"
              ".map(i=>i.getAttribute('src')))")
        raw = ev(js) or ""
        if raw.startswith("ERR:") or not raw:
            return None
        try:
            return set(_base(u) for u in json.loads(raw))
        except Exception:  # noqa: BLE001
            return None

    baseline = set()
    for _ in range(4):
        got = _result_urls()
        if got is not None:
            baseline = got
            if baseline:
                break
        time.sleep(1)
    log("  基线图 %d 张" % len(baseline))

    r = ev(_set_prompt(prompt))
    if "SET" not in (r or ""):
        raise RuntimeError("千问输入框写入失败: %s" % r)
    time.sleep(1)
    # JS 派发到 span 自身（父级 DIV / 真实鼠标均无效，已实测）
    clicked = ev(_CLICK_GEN_JS)
    if not clicked or "CLICKED" not in clicked:
        raise RuntimeError("千问生成按钮点击失败: %s" % clicked)
    log("  已点击立即生成，等待出图…")

    deadline = time.time() + timeout
    last_n = 0
    tick = 0
    while time.time() < deadline:
        time.sleep(3)
        tick += 1
        try:
            # 创作页结果区抓 aistudio-cdn 生成图
            cur = _result_urls()
            if cur is None:  # JS 执行失败，跳过本轮
                continue
            new = cur - baseline
            if new:
                # 生成图文件名含 13 位毫秒时间戳；refN_ 是参考图，优先排除
                def gen_ts(u):
                    m = re.search(r"(\d{13})", u)
                    return int(m.group(1)) if m else 0
                gen = [u for u in new if "ref" not in u.split("?")[0].split("/")[-1].lower()
                       and gen_ts(u) > 0]
                url = sorted(gen or new, key=gen_ts)[-1]
                log("  新图出现：%s" % url[:90])
                # 缩略图参数处理：
                # - quark-aistudio-cdn-v2：去掉 x-oss-process 拿 1520px 原图（auth_key 不绑签名）
                # - qwen-aistudio-cdn：把 resize,w_512 换成 format,png 保留签名
                # 先补全 auth_key 签名（刚出图时 src 可能不带），再处理缩略图参数
                url = full_src(url, log=log)
                if "quark-aistudio-cdn" in url and "?" in url:
                    base, query = url.split("?", 1)
                    parts = [p for p in query.split("&") if not p.startswith("x-oss-process")]
                    url = base + "?" + "&".join(parts) if parts else base
                elif "qwen-aistudio-cdn" in url and "resize,w_512" in url:
                    url = url.replace("resize,w_512", "format,png")
                return url
            last_n = len(cur)
        except Exception as e:  # noqa: BLE001
            if tick % 5 == 0:
                log("  结果区检查失败: %s" % str(e)[:80])
        if tick % 6 == 0:
            try:
                err = ev(_ERR_SCAN_JS)
                if err and "NONE" not in err:
                    raise RuntimeError("千问生图报错：%s" % err)
            except RuntimeError:
                raise
            except Exception:  # noqa: BLE001
                pass
    raise RuntimeError("千问生图超时（%ds），当前图库 %d 张" % (timeout, last_n))


if __name__ == "__main__":
    import sys
    def log(*a):
        print(*a)
    log("page title:", ev("document.title"))
    log("login:", "登录按钮" if ev("[...document.querySelectorAll('button')].filter(b=>b.innerText.trim()==='登录').length") else "OK")
    log("imgs:", len(_imgs()))
