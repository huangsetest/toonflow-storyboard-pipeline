# -*- coding: utf-8 -*-
"""即梦 AI 网页版生图驱动 —— 裸 CDP 版。

页面：https://jimeng.jianying.com/ai-tool/generate/?type=image
与 doubao_cdp_driver / hunyuan_driver 同一模式：直连夸克 --remote-debugging-port。

要点（2026-12-02 实测，见 browser-skill/references/jimeng-automation.md）：
- 提示词框是 tiptap：`div[contenteditable=true].ProseMirror`
  → Input.insertText 不可靠，必须用合成 ClipboardEvent('paste')
- 提交按钮：`button[data-testid="dreamina.generator.submit"]`
- 成图 URL 只认 `aigc_resize_mark`（= 2K 无压缩原图）；
  其它 `~tplv-...resize:` 是缩略模板，且 tplv 参与签名，改参数会 403
- 积分耗尽时点提交会弹 `CommerceMiniSubscribeModal`（开会员推销窗），任务不创建
"""
import json
import re
import time

import quark_cdp as cdp

JIMENG_URL = "https://jimeng.jianying.com/ai-tool/generate/?type=image"
LOAD_TIMEOUT = 45
POLL_TIMEOUT = 420
_QUOTA_HINTS = ("开通会员", "积分不足", "余额不足", "购买", "升级会员", "次数已用完")
_FAIL_HINTS = ("生成失败", "违规", "内容不合规", "审核未通过")


def _is_jimeng(t):
    u = t.get("url") or ""
    return t.get("type") == "page" and "jimeng.jianying.com" in u


def _wait_ready(tab, timeout=LOAD_TIMEOUT):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            d = json.loads(tab.eval(
                "JSON.stringify({e:!!document.querySelector('div[contenteditable=true]'),"
                "b:(document.body?document.body.innerText.slice(0,300):'')})"))
            if d.get("e"):
                return d
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.2)
    return {}


def _tab(log):
    """复用已登录即梦标签；没有就新建。"""
    for t in cdp.targets():
        if _is_jimeng(t):
            try:
                tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=15)
                if _wait_ready(tab, timeout=10).get("e"):
                    return tab, t["id"]
                tab.close()
            except Exception:  # noqa: BLE001
                continue
    t = cdp.new_tab(JIMENG_URL)
    log("  即梦：新建标签页 %s" % t["id"][:8])
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=25)
    if not _wait_ready(tab).get("e"):
        raise RuntimeError("即梦提示词框未出现（页面加载失败/未登录）")
    time.sleep(2)
    return tab, t["id"]


def _ensure_image_mode(tab):
    """确保处于「图片生成」模式（页面刷新会掉回视频模式，那样会撞会员墙）。"""
    ok = tab.eval(
        "(()=>{const b=document.body.innerText;"
        "if(/图片生成/.test(b)&&!/(Seedance|视频生成)/.test(b.slice(-400)))return 'ON';"
        "const chip=[...document.querySelectorAll('div,span,button')]"
        ".find(e=>/^图片生成$/.test((e.innerText||'').trim())&&e.offsetParent!==null);"
        "if(chip)return 'CHIP';return 'OFF'})()")
    if ok in ("ON", "CHIP"):
        return ok
    tab.send("Page.navigate", url=JIMENG_URL)
    time.sleep(8)
    return "NAV"


def _set_count(tab, n=1):
    """把「生成数量」设成 n（默认 1，否则一次 4 张很烧积分）。"""
    cur = tab.eval(
        "(()=>{const e=[...document.querySelectorAll('div,span')]"
        ".find(x=>/^\\d+张$/.test((x.innerText||'').trim())&&x.offsetParent!==null);"
        "return e?e.innerText.trim():'NA'})()")
    want = "%d张" % n
    if cur == want:
        return want
    if cur == "NA":
        return "NO_CHIP"
    tab.eval(
        "(()=>{const e=[...document.querySelectorAll('div,span')]"
        ".find(x=>/^\\d+张$/.test((x.innerText||'').trim())&&x.offsetParent!==null);"
        "if(e)e.click();return 'OPEN'})()")
    time.sleep(1.5)
    tab.eval(
        "(()=>{const it=[...document.querySelectorAll('div,span,li,button')]"
        ".filter(e=>e.children.length===0&&(e.innerText||'').trim()==='%d'&&e.offsetParent!==null);"
        "if(it.length)it[it.length-1].click();return 'PICK'})()" % n)
    time.sleep(1.2)
    now = tab.eval(
        "(()=>{const e=[...document.querySelectorAll('div,span')]"
        ".find(x=>/^\\d+张$/.test((x.innerText||'').trim())&&x.offsetParent!==null);"
        "return e?e.innerText.trim():'NA'})()")
    return now


def _set_ratio(tab, ratio):
    """把画面比例设成目标值（尽力而为，失败不阻断）。"""
    if not ratio:
        return "SKIP"
    try:
        r = tab.eval(
            "(()=>{const want='%s';"
            "const has=[...document.querySelectorAll('button,div[class*=ratio],span[class*=ratio]')]"
            ".find(e=>{const t=(e.innerText||'').replace(/\\s+/g,' ').trim();"
            "return t===want||t===want+' 2K'||t.startsWith(want+' ')});"
            "if(has&&has.offsetParent!==null){has.click();return 'ALREADY'}return 'NEED_PICK'})()" % ratio)
        if r == "ALREADY":
            return r
        # 打开比例面板后按文本挑一项
        tab.eval(
            "(()=>{const b=[...document.querySelectorAll('button,div[role=button]')]"
            ".find(e=>/比例|尺寸|画面比/.test((e.innerText||'').trim())&&e.offsetParent!==null);"
            "if(b){b.click();return 'OPEN'}return 'NONE'})()")
        time.sleep(1.2)
        picked = tab.eval(
            "(()=>{const want='%s';const it=[...document.querySelectorAll('div,li,span')]"
            ".filter(e=>e.children.length===0&&(e.innerText||'').trim()===want&&e.offsetParent!==null);"
            "if(!it.length)return 'NO_ITEM';it[0].click();return 'PICKED'})()" % ratio)
        return picked
    except Exception as e:  # noqa: BLE001
        return "ERR:%s" % e


def _fill(tab, prompt):
    tab.eval("window.__jm_pt=%s;'SET'" % json.dumps(prompt, ensure_ascii=False))
    r = tab.eval(
        "(()=>{const ed=[...document.querySelectorAll('div[contenteditable=true]')]"
        ".find(e=>(e.className||'').includes('ProseMirror'))||document.querySelector('div[contenteditable=true]');"
        "if(!ed)return 'NO_ED';ed.focus();"
        "const dt=new DataTransfer();dt.setData('text/plain',window.__jm_pt);"
        "ed.dispatchEvent(new ClipboardEvent('paste',{bubbles:true,cancelable:true,clipboardData:dt}));"
        "return 'PASTED:'+((ed.innerText||'').trim().length)})()")
    n = 0
    m = re.search(r"PASTED:(\d+)", str(r))
    if m:
        n = int(m.group(1))
    if n < 4:
        # 兜底：先清空再 insertText
        tab.eval("(()=>{const ed=document.querySelector('div[contenteditable=true]');"
                 "if(ed){ed.focus();document.execCommand('selectAll');document.execCommand('delete');}"
                 "return 'CLEARED'})()")
        tab.send("Input.insertText", text=prompt)
        time.sleep(0.8)
        n = int(str(tab.eval("(()=>{const ed=document.querySelector('div[contenteditable=true]');"
                             "return String((ed.innerText||'').trim().length)})()") or "0"))
    if n < 4:
        raise RuntimeError("即梦提示词填写失败（长度 %d）" % n)
    return n


def _submit(tab):
    return tab.eval(
        "(()=>{const b=document.querySelector('button[data-testid=\"dreamina.generator.submit\"]');"
        "if(!b)return 'NO_BTN';"
        "if(b.disabled)return 'DISABLED';"
        "for(const t of ['pointerdown','mousedown','pointerup','mouseup','click'])"
        "{b.dispatchEvent(new MouseEvent(t,{bubbles:true,cancelable:true,view:window}))}"
        "return 'CLICKED'})()")


def _modal(tab):
    """返回弹窗文本（积分不足/会员推销），没有则空串。"""
    try:
        return str(tab.eval(
            "(()=>{const m=document.querySelector('[class*=CommerceMiniSubscribeModal],"
            "[class*=subscribe-modal],[class*=Modal][class*=subscribe]');"
            "return m?(m.innerText||'').slice(0,200):''})()") or "")
    except Exception:  # noqa: BLE001
        return ""


def _results(tab):
    """成图集合（只认 aigc_resize_mark 原图）。"""
    try:
        raw = tab.eval(
            "JSON.stringify([...document.querySelectorAll('img')]"
            ".map(i=>i.getAttribute('src')||'')"
            ".filter(s=>s.indexOf('aigc_resize_mark')>=0))")
        return set(json.loads(raw or "[]"))
    except Exception:  # noqa: BLE001
        return set()


def _body(tab):
    try:
        return str(tab.eval("document.body.innerText.slice(-500)") or "")
    except Exception:  # noqa: BLE001
        return ""


def generate(prompt, ratio="9:16", timeout=POLL_TIMEOUT, log=print):
    """生图，返回原图 URL 列表。"""
    tab, tid = _tab(log)
    try:
        log("  即梦：图片模式 %s" % _ensure_image_mode(tab))
        log("  即梦：生成数量 -> %s" % _set_count(tab, 1))
        log("  即梦：设比例 %s -> %s" % (ratio, _set_ratio(tab, ratio)))
        baseline = _results(tab)
        log("  即梦：基线图 %d 张" % len(baseline))
        n = _fill(tab, prompt)
        log("  即梦：提示词已填（%d 字）" % n)
        time.sleep(1)
        sent = _submit(tab)
        if sent != "CLICKED":
            raise RuntimeError("即梦提交失败：%s" % sent)
        log("  即梦：已提交")

        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(6)
            modal = _modal(tab)
            if modal and any(k in modal for k in _QUOTA_HINTS):
                raise RuntimeError("即梦额度不足: %s" % modal.replace("\n", "/")[:120])
            body = _body(tab)
            for h in _FAIL_HINTS:
                if h in body:
                    raise RuntimeError("即梦生成失败: %s" % body[-120:].replace("\n", "/"))
            new = _results(tab) - baseline
            if new:
                time.sleep(3)
                urls = sorted(_results(tab) - baseline)
                log("  即梦：出图 %d 张（%.0fs）" % (len(urls), time.time() - t0))
                return urls
        raise RuntimeError("即梦生成超时 %ds，页面尾部: %s" % (timeout, _body(tab)[-120:]))
    finally:
        try:
            tab.close()
        except Exception:  # noqa: BLE001
            pass


def ready():
    out = {"cdp": False, "tab": False, "logged_in": None}
    try:
        out["cdp"] = True
        t = cdp.find(_is_jimeng)
        out["tab"] = bool(t)
        if t:
            tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=12)
            d = _wait_ready(tab, timeout=8)
            body = d.get("b") or ""
            out["logged_in"] = not re.search(r"扫码登录|登录后|立即登录", body)
            tab.close()
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(ready(), ensure_ascii=False))
    if len(sys.argv) > 1:
        print(json.dumps(generate(sys.argv[1]), ensure_ascii=False))
