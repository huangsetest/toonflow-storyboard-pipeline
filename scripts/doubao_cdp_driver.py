# -*- coding: utf-8 -*-
"""豆包网页版生图驱动 —— 裸 CDP 版（绕开 bsk 扩展的 shared page control 冲突）。

与 hunyuan_driver 同一模式：直连夸克 --remote-debugging-port，说 CDP 协议。
豆包输入框是 [contenteditable="true"]，用 Input.insertText 真实输入；
成品图 img.src 含 rc_gen_image，等 naturalWidth>200 的新图出现。
"""
import json
import re
import time
import urllib.request
import urllib.parse

import quark_cdp as cdp

DOUBAO_CHAT = "https://www.doubao.com/chat/"
LOAD_TIMEOUT = 45
POLL_TIMEOUT = 300
_ERR_HINTS = ("服务访问频繁", "系统繁忙", "生成失败", "内容不合规", "请稍后重试",
              "额度", "次数已用完", "风控", "违规")


def _is_doubao(t):
    u = t.get("url") or ""
    return t.get("type") == "page" and "doubao.com/chat" in u


def _wait_ready(tab, timeout=LOAD_TIMEOUT):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            d = json.loads(tab.eval(
                "JSON.stringify({e:!!document.querySelector('[contenteditable=\"true\"]'),"
                "b:(document.body?document.body.innerText.slice(0,400):'')})"))
            if d.get("e"):
                return d
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.2)
    return {}


def _probe(tab):
    """返回 (有输入框, 已登录)。"""
    d = _wait_ready(tab, timeout=10)
    body = d.get("b") or ""
    logged = not re.search(r"扫码登录|手机号登录|立即登录", body)
    return bool(d.get("e")), logged


def _tab(log):
    """复用已登录豆包标签；没有就新建。"""
    for t in cdp.targets():
        if _is_doubao(t):
            try:
                tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=15)
                ok, logged = _probe(tab)
                if ok and logged:
                    return tab, t["id"]
                tab.close()
            except Exception:  # noqa: BLE001
                continue
    t = cdp.new_tab(DOUBAO_CHAT)
    log("  豆包：新建标签页 %s" % t["id"][:8])
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=25)
    if not _probe(tab)[0]:
        raise RuntimeError("豆包输入框未出现（页面加载失败/未登录）")
    return tab, t["id"]


def _new_chat(tab, log):
    """开一个干净的新对话。

    ⚠️ 不能只点「新对话」按钮：实测点完 URL 仍是旧会话 id（.../chat/<数字>），
    历史消息和上一轮残留的输入框内容都还在，提示词会跟历史黏成一条超长消息，
    豆包直接不回复。必须**导航**到 /chat/ 首页拿全新会话。
    """
    try:
        tab.goto(DOUBAO_CHAT)
        time.sleep(1.5)
        # 等输入框出现（页面是 SPA，导航后需要一点时间挂载）
        for _ in range(20):
            try:
                if tab.eval("!!document.querySelector('[contenteditable=\"true\"]')"):
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1)
        else:
            raise RuntimeError("豆包输入框未出现（页面加载失败/未登录）")
        # 兜底再点一次「新对话」，确保落到空白会话
        try:
            tab.eval(
                "(()=>{const b=[...document.querySelectorAll('[data-testid],button,div[role=button]')]"
                ".find(e=>/^新对话/.test((e.innerText||'').trim().replace(/\\s+/g,' '))&&e.offsetParent!==null);"
                "if(b){b.click();return 'OK'}return 'NONE'})()")
            time.sleep(2)
        except Exception:  # noqa: BLE001
            pass
        log("  豆包：已开新对话")
    except Exception as e:  # noqa: BLE001
        raise RuntimeError("豆包新对话打开失败: %s" % e)


def _imgs(tab):
    try:
        return set(json.loads(tab.eval(
            "JSON.stringify([...document.querySelectorAll('img')]"
            ".filter(x=>(x.src||'').includes('rc_gen_image'))"
            ".map(x=>(x.currentSrc||x.src).split('?')[0]))")))
    except Exception:  # noqa: BLE001
        return set()


def _tail(tab):
    try:
        return tab.eval("(()=>document.body.innerText.slice(-400))()")
    except Exception:  # noqa: BLE001
        return ""


def _upload_refs(tab, paths, log):
    """通过 CDP DOM.setFileInputFiles 把本地图片塞进豆包上传控件。"""
    tab.send("DOM.enable")
    doc = tab.send("DOM.getDocument", depth=1)
    node = tab.send("DOM.querySelector", nodeId=doc["root"]["nodeId"],
                    selector="input[type=file][accept*='png']")
    nid = node.get("nodeId")
    if not nid:
        raise RuntimeError("豆包上传控件未找到（input[type=file]）")
    tab.send("DOM.setFileInputFiles", files=[str(p) for p in paths], nodeId=nid)
    log("  豆包：已上传参考图 %d 张" % len(paths))
    # 等缩略图挂到输入区
    for _ in range(10):
        time.sleep(1)
        n = tab.eval(
            "(()=>{const a=[...document.querySelectorAll('img')]"
            ".filter(i=>{const s=i.src||'';return s.startsWith('blob:')&&i.naturalWidth>100});"
            "return String(a.length)})()")
        if n and n.isdigit() and int(n) >= len(paths):
            time.sleep(1)
            return True
    return True


def _fill_and_send(tab, prompt, log):
    ok = tab.eval(
        "(()=>{const e=document.querySelector('[contenteditable=\"true\"]');"
        "if(!e)return 'NO_EDITOR';e.focus();return 'OK'})()")
    if "OK" not in ok:
        raise RuntimeError("豆包输入框未找到")
    # ⚠️ 必须先清空：Input.insertText 是在光标处插入，编辑器里的残留会被一起发出去，
    # 导致多个请求的提示词黏成一条超长消息，豆包直接不回。
    tab.eval(
        "(()=>{const e=document.querySelector('[contenteditable=\"true\"]');"
        "if(!e)return 'NO';const s=window.getSelection();const r=document.createRange();"
        "r.selectNodeContents(e);s.removeAllRanges();s.addRange(r);"
        "document.execCommand('delete');e.innerHTML='';"
        "e.dispatchEvent(new InputEvent('input',{bubbles:true}));"
        "return (e.innerText||'').trim().length})()")
    time.sleep(0.3)
    tab.send("Input.insertText", text=prompt)
    time.sleep(0.8)
    sent = tab.eval(
        "(()=>{const b=[...document.querySelectorAll('button')]"
        ".find(x=>x.getAttribute('aria-label')==='发送');"
        "if(!b||b.disabled)return 'NO_SEND';"
        "for(const t of ['pointerdown','mousedown','pointerup','mouseup','click'])"
        "{b.dispatchEvent(new MouseEvent(t,{bubbles:true,cancelable:true,view:window}))}"
        "return 'SENT'})()")
    if "SENT" not in sent:
        # 兜底：回车
        tab.eval(
            "(()=>{const e=document.querySelector('[contenteditable=\"true\"]');"
            "e.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',code:'Enter',keyCode:13,which:13,bubbles:true,cancelable:true}));return 'E'})()")
    log("  豆包：已点发送")
    # 确认输入框清空
    for _ in range(5):
        time.sleep(1)
        n = tab.eval(
            "(()=>{const e=document.querySelector('[contenteditable=\"true\"]');"
            "return e?String((e.innerText||'').trim().length):'?'})()")
        if n in ("0", "1", "2"):
            return True
    raise RuntimeError("豆包消息发送失败（输入框未清空）")


def _check_error(body):
    for h in _ERR_HINTS:
        if h in body:
            return h
    return None


# ------------------------------------------------------------------ 对话（文本）

CHAT_POLL = 2          # 轮询间隔（秒）
CHAT_STABLE = 3        # 连续 N 次文本不变即认为生成结束


def _msgs(tab):
    """返回豆包对话里的消息列表（用户 + AI），按出现顺序。"""
    try:
        raw = tab.eval(
            "JSON.stringify([...document.querySelectorAll("
            "'[data-testid=\"message_text_content\"]')].map(n=>"
            "((n.innerText||n.textContent)||'').trim()))")
        return json.loads(raw or "[]")
    except Exception:  # noqa: BLE001
        return []


def _ai_msgs(tab):
    """只返回 AI 回复的消息文本。

    豆包页里用户气泡的祖先是 `flex justify-end`（右对齐），
    AI 气泡是 `flex w-full flex-col block`（左对齐整宽）。
    靠这个区分，否则用户那条超长提示词会被当成 AI 回复取走。
    """
    try:
        raw = tab.eval(
            "JSON.stringify([...document.querySelectorAll("
            "'[data-testid=\"message_text_content\"]')]"
            ".filter(n=>{let a=n.parentElement;"
            "for(let i=0;i<5&&a;i++){const c=String(a.className||'');"
            "if(/justify-end/.test(c))return false;"
            "if(/flex-col/.test(c))return true;a=a.parentElement;}return false;})"
            ".map(n=>((n.innerText||n.textContent)||'').trim()))")
        return json.loads(raw or "[]")
    except Exception:  # noqa: BLE001
        return []


def chat(prompt, timeout=180, log=print, on_delta=None):
    """豆包网页版对话 —— 裸 CDP 直连。

    bsk 0.6.0 在夸克上对 doubao.com/chat 取 snapshot 会报
    "Chrome blocked CDP access to another extension's content in this tab"，
    拿不到输入框，所以对话也必须走裸 CDP（和生图同一条路）。

    on_delta(delta) 用于流式增量推送。
    """
    tab, tid = _tab(log)
    try:
        _new_chat(tab, log)
        # 基线用「AI 回复条数」，不用总消息数：
        # 总数会把用户气泡也算进去，而新对话按钮有时没真正清空历史。
        baseline = len(_ai_msgs(tab))
        log("  豆包：基线 AI 回复 %d 条" % baseline)

        _fill_and_send(tab, prompt, log)
        log("  豆包：已发送，等待回复…")

        t0 = time.time()
        last = ""
        stable = 0
        while time.time() - t0 < timeout:
            time.sleep(CHAT_POLL)
            ai = _ai_msgs(tab)
            if len(ai) <= baseline:
                # 还没出新回复，顺便看一眼是不是报错
                err = _check_error(_tail(tab))
                if err:
                    raise RuntimeError("豆包返回错误: %s" % err)
                continue
            text = ai[-1].strip()
            if not text:
                continue
            if text != last:
                if on_delta and text.startswith(last) and len(text) > len(last):
                    on_delta(text[len(last):])
                last = text
                stable = 0
            else:
                stable += 1
                if stable >= CHAT_STABLE:
                    log("  豆包：回复完成 %d 字" % len(last))
                    return last
        if last:
            log("  豆包：超时返回已有 %d 字" % len(last))
            return last
        raise RuntimeError("豆包回复超时（%d 秒无内容）" % timeout)
    finally:
        try:
            tab.close()
        except Exception:  # noqa: BLE001
            pass


def generate(prompt, timeout=POLL_TIMEOUT, log=print, refs=None):
    """生图，返回原图 URL 列表。refs 为本地参考图路径列表（按顺序对应提示词里的「第N张图」）。"""
    tab, tid = _tab(log)
    try:
        _new_chat(tab, log)
        baseline = _imgs(tab)
        log("  豆包：基线图 %d 张" % len(baseline))
        if refs:
            _upload_refs(tab, refs, log)
        _fill_and_send(tab, prompt, log)

        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(3)
            cur = _imgs(tab)
            body = _tail(tab)
            err = _check_error(body)
            if err:
                raise RuntimeError("豆包返回错误: %s | %s" % (err, body[-120:].replace("\n", "/")))
            new = cur - baseline
            if new:
                time.sleep(2)  # 等大图加载完
                urls = []
                raw = json.loads(tab.eval(
                    "JSON.stringify([...document.querySelectorAll('img')]"
                    ".filter(x=>(x.src||'').includes('rc_gen_image')&&(x.naturalWidth||0)>200)"
                    ".map(x=>x.currentSrc||x.src))"))
                for u in raw:
                    if u.split("?")[0] in new:
                        urls.append(u)
                if urls:
                    log("  豆包：出图 %d 张（%.0fs）" % (len(urls), time.time() - t0))
                    return urls
        raise RuntimeError("豆包生成超时 %ds，页面尾部: %s" % (timeout, _tail(tab)[-150:].replace("\n", "/")))
    finally:
        try:
            tab.close()
        except Exception:  # noqa: BLE001
            pass


def ready():
    out = {"cdp": False, "tab": False, "logged_in": None}
    try:
        out["cdp"] = True
        t = cdp.find(_is_doubao)
        out["tab"] = bool(t)
        if t:
            tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=12)
            ok, logged = _probe(tab)
            out["logged_in"] = logged if ok else None
            tab.close()
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(ready(), ensure_ascii=False))
    if len(sys.argv) > 1:
        p = sys.argv[1]
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 1
        for i in range(n):
            urls = generate(p)
            print("URLS", json.dumps(urls, ensure_ascii=False))
