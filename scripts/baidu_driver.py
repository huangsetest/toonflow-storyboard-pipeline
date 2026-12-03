# -*- coding: utf-8 -*-
"""百度文心助手（wenxin.baidu.com）网页版生图驱动 —— 裸 CDP 版。

页面：https://wenxin.baidu.com/  （文心助手，会话式）
与 doubao_cdp_driver / jimeng_driver 同一模式：直连夸克 --remote-debugging-port。

页面结构（2026-12-03 实测）：
- 输入框：`#ci-editor[contenteditable=true]`，内部 `.ci-editor-content > .ci-text-node`
- 发送按钮：`#ci-submit-button-ai`（IMG），外层 `span.ci-submit-button`
- 图片生成模式：`.ci-prefix[data-function-type="photo_editing"]`（没选中就点「图片生成」工具）
- 成图：`https://gipsN.baidu.com/it/u=...&fm=3086&app=3086&f=JPEG&wm=1,baiduai3...`
  尺寸固定 864×N（带「百度AI」水印），加 w/h 参数不会变大。
"""
import json
import re
import time

import quark_cdp as cdp

WENXIN_URL = "https://wenxin.baidu.com/"
LOAD_TIMEOUT = 45
POLL_TIMEOUT = 420
_QUOTA_HINTS = ("次数已用完", "额度不足", "开通会员", "购买", "余额不足", "今日次数")
_FAIL_HINTS = ("生成失败", "无法生成", "不符合规范", "换个描述", "内容违规", "审核未通过")


def _is_baidu(t):
    u = t.get("url") or ""
    return t.get("type") == "page" and "wenxin.baidu.com" in u


def _wait_ready(tab, timeout=LOAD_TIMEOUT):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            d = json.loads(tab.eval(
                "JSON.stringify({e:!!document.querySelector('#ci-editor'),"
                "b:(document.body?document.body.innerText.slice(0,300):'')})"))
            if d.get("e"):
                return d
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.2)
    return {}


def _tab(log):
    for t in cdp.targets():
        if _is_baidu(t):
            try:
                tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=15)
                if _wait_ready(tab, timeout=10).get("e"):
                    return tab, t["id"]
                tab.close()
            except Exception:  # noqa: BLE001
                continue
    t = cdp.new_tab(WENXIN_URL)
    log("  百度：新建标签页 %s" % t["id"][:8])
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=25)
    if not _wait_ready(tab).get("e"):
        raise RuntimeError("百度输入框未出现（页面加载失败/未登录）")
    time.sleep(2)
    return tab, t["id"]


def _ensure_image_mode(tab):
    """确保输入区处于「图片生成」模式。"""
    ok = tab.eval(
        "(()=>{const p=document.querySelector('.ci-prefix[data-function-type=\"photo_editing\"]');"
        "if(p&&p.offsetParent!==null)return 'ON';return 'OFF'})()")
    if ok == "ON":
        return "ON"
    r = tab.eval(
        "(()=>{const it=[...document.querySelectorAll('div,span,button')]"
        ".filter(e=>e.children.length===0&&/^图片生成$/.test((e.innerText||'').trim())&&e.offsetParent!==null);"
        "if(!it.length)return 'NO_TOOL';it[0].click();return 'PICKED'})()")
    time.sleep(1.2)
    return r


def _fill(tab, prompt):
    r = tab.eval(
        "(()=>{const e=document.querySelector('#ci-editor');if(!e)return 'NO_ED';"
        "e.focus();const n=e.querySelector('.ci-text-node')||e;"
        "const r=document.createRange();r.selectNodeContents(n);"
        "const s=window.getSelection();s.removeAllRanges();s.addRange(r);"
        "document.execCommand('delete');return 'CLEARED'})()")
    if "NO_ED" in str(r):
        raise RuntimeError("百度输入框未找到")
    tab.send("Input.insertText", text=prompt)
    time.sleep(0.8)
    n = int(str(tab.eval(
        "(()=>{const e=document.querySelector('#ci-editor');"
        "return String((e.innerText||'').replace(/\\u200b/g,'').trim().length)})()") or "0"))
    if n < 4:
        raise RuntimeError("百度提示词填写失败（长度 %d）" % n)
    return n


def _submit(tab):
    return tab.eval(
        "(()=>{const b=document.querySelector('#ci-submit-button-ai')||"
        "document.querySelector('span.ci-submit-button');"
        "if(!b)return 'NO_BTN';"
        "for(const t of ['pointerdown','mousedown','pointerup','mouseup','click'])"
        "{b.dispatchEvent(new MouseEvent(t,{bubbles:true,cancelable:true,view:window}))}"
        "return 'CLICKED'})()")


def _results(tab):
    try:
        raw = tab.eval(
            "JSON.stringify([...document.querySelectorAll('img')]"
            ".map(i=>i.getAttribute('src')||'')"
            ".filter(s=>s.indexOf('app=3086')>=0&&s.indexOf('fm=3086')>=0))")
        return set(json.loads(raw or "[]"))
    except Exception:  # noqa: BLE001
        return set()


def _body(tab):
    try:
        return str(tab.eval("document.body.innerText.slice(-600)") or "")
    except Exception:  # noqa: BLE001
        return ""


def generate(prompt, ratio="9:16", timeout=POLL_TIMEOUT, log=print):
    """生图，返回图片 URL 列表（864px 带水印）。"""
    tab, tid = _tab(log)
    try:
        log("  百度：图片生成模式 %s" % _ensure_image_mode(tab))
        baseline = _results(tab)
        log("  百度：基线图 %d 张" % len(baseline))
        n = _fill(tab, prompt)
        log("  百度：提示词已填（%d 字）" % n)
        time.sleep(0.8)
        sent = _submit(tab)
        if sent != "CLICKED":
            raise RuntimeError("百度提交失败：%s" % sent)
        log("  百度：已提交")

        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(5)
            body = _body(tab)
            for h in _QUOTA_HINTS:
                if h in body:
                    raise RuntimeError("百度额度不足: %s" % body[-120:].replace("\n", "/"))
            for h in _FAIL_HINTS:
                if h in body:
                    raise RuntimeError("百度生成失败: %s" % body[-120:].replace("\n", "/"))
            new = _results(tab) - baseline
            if new:
                time.sleep(3)
                urls = sorted(_results(tab) - baseline)
                log("  百度：出图 %d 张（%.0fs）" % (len(urls), time.time() - t0))
                return urls
        raise RuntimeError("百度生成超时 %ds，页面尾部: %s" % (timeout, _body(tab)[-120:]))
    finally:
        try:
            tab.close()
        except Exception:  # noqa: BLE001
            pass


def ready():
    out = {"cdp": False, "tab": False, "logged_in": None}
    try:
        out["cdp"] = True
        t = cdp.find(_is_baidu)
        out["tab"] = bool(t)
        if t:
            tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=12)
            d = _wait_ready(tab, timeout=8)
            body = d.get("b") or ""
            out["logged_in"] = not re.search(r"登录|扫码", body)
            out["image_mode"] = _ensure_image_mode(tab)
            tab.close()
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(ready(), ensure_ascii=False))
    if len(sys.argv) > 1:
        print(json.dumps(generate(sys.argv[1]), ensure_ascii=False))
