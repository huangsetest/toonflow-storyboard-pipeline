# -*- coding: utf-8 -*-
"""wan27ai.org（第三方 Wan 2.7 网页）生图驱动 —— 裸 CDP 版。

页面：https://wan27ai.org/wan-27-image#image-generator
与其它 driver 同一模式：直连夸克 --remote-debugging-port，复用已开的标签页。

2026-12-03 实测要点：
- 纯 shadcn/ui + React：提示词是 `textarea#image-prompt`，
  `Input.insertText` 能正常触发 React onChange（填完提交按钮立刻可用）。
- 模式切换：按钮文本 `Text to Image` / `Image to Image`。
- 分辨率：按钮文本 `1K` / `2K` / `4K`（JS .click() 即可，React onClick 正常）。
- 参考图：`input[type=file][accept="image/*"][multiple]`，最多 9 张 / 每张 ≤5MB，
  用 CDP `DOM.setFileInputFiles` 直接塞文件（这也是**唯一支持多参考图的通道**）。
- 免责声明勾选框 `[role=checkbox]`，默认已勾选（data-state=checked），提交前确保勾上。
- 提交：文本 `Generate Images` 的 button；**额度不足时不是禁用，而是弹 sonner toast**
  `Insufficient credits. Please top up to keep creating.`（`[data-sonner-toast]`）。
- ⚠️ 计费：1K = 20 / 2K = 30 / 4K = 40 credits，而匿名访客每日只给 **10 credits**
  → 免费额度连一张 1K 都不够，必须充值（$1 / 100 credits）才能出图。
  驱动会在提交前先比对 `Remaining N credits` 与 `Cost N credits`，不够直接报错，不空等。
- 结果图 URL 形态未实测（拿不到额度），用「基线差集 + 排除站内素材」的方式探测。
"""
import json
import re
import time

import quark_cdp as cdp

W27_URL = "https://wan27ai.org/wan-27-image#image-generator"
LOAD_TIMEOUT = 60
POLL_TIMEOUT = 420

PROMPT_SEL = "#image-prompt"
CHECKBOX = '[role=checkbox]'
RES_BTNS = ("1K", "2K", "4K")


def _is_w27(t):
    return t.get("type") == "page" and "wan27ai.org" in (t.get("url") or "")


def _js(tab, expr):
    return tab.eval(expr)


def _rect(tab, sel):
    r = _js(tab, "JSON.stringify((()=>{const e=document.querySelector(%s);if(!e)return null;"
                 "const b=e.getBoundingClientRect();return {x:b.x+b.width/2,y:b.y+b.height/2}})())"
                 % json.dumps(sel))
    return json.loads(r) if r and r not in ("null", "") else None


def _click_xy(tab, x, y):
    tab.send("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    time.sleep(0.15)
    tab.send("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1)
    tab.send("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", clickCount=1)


def _btn_rect(tab, text):
    r = _js(tab, r"""JSON.stringify((()=>{const b=[...document.querySelectorAll('button')]
      .find(e=>e.offsetParent!==null&&(e.innerText||'').trim()===%s);
      if(!b)return null;b.scrollIntoView({block:'center'});
      const q=b.getBoundingClientRect();return {x:q.x+q.width/2,y:q.y+q.height/2,dis:!!b.disabled};})())"""
              % json.dumps(text))
    return json.loads(r) if r and r not in ("null", "") else None


def _body(tab, n=600):
    try:
        return str(_js(tab, "document.body?document.body.innerText.slice(0,%d):''" % n) or "")
    except Exception:  # noqa: BLE001
        return ""


def _wait_ready(tab, timeout=LOAD_TIMEOUT):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if _js(tab, "(()=>!!document.querySelector('#image-prompt'))()"):
            return True
        time.sleep(1.5)
    return False


def _tab(log):
    """复用已开的 wan27ai 标签；没有就新建。"""
    for t in cdp.targets():
        if _is_w27(t):
            try:
                tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=20)
                if _wait_ready(tab, timeout=25):
                    return tab, t["id"]
                tab.close()
            except Exception:  # noqa: BLE001
                continue
    t = cdp.new_tab(W27_URL)
    log("  wan27ai：新建标签页 %s" % t["id"][:8])
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=30)
    if not _wait_ready(tab):
        raise RuntimeError("wan27ai 页面未就绪（加载失败）")
    time.sleep(2)
    return tab, t["id"]


# ---------------------------------------------------------------- 额度

def _credits(tab):
    """返回 (剩余, 本次消耗)，读不到给 -1。

    额度文案在页面靠下的生成器面板里（body 前 1500 字读不到），
    所以直接按叶子节点文本匹配 `Remaining 10 credits` / `Cost 20 credits`。
    """
    try:
        raw = _js(tab, r"""JSON.stringify([...document.querySelectorAll('span,div,p')]
          .filter(e=>e.children.length===0)
          .map(e=>(e.textContent||'').replace(/\s+/g,' ').trim())
          .filter(s=>/^(Remaining|Cost)\s+[\d,]+\s+credits$/i.test(s)))""")
        items = json.loads(raw or "[]")
    except Exception:  # noqa: BLE001
        items = []
    left = cost = -1
    for s in items:
        m = re.match(r"(Remaining|Cost)\s+([\d,]+)\s+credits", s, re.I)
        if not m:
            continue
        val = int(m.group(2).replace(",", ""))
        if m.group(1).lower() == "remaining":
            left = val
        else:
            cost = val
    return left, cost


def _toast(tab):
    try:
        v = _js(tab, r"""JSON.stringify([...document.querySelectorAll('[data-sonner-toast]')]
          .filter(e=>e.offsetParent!==null).map(e=>(e.innerText||'').replace(/\s+/g,' ').trim()))""")
        return json.loads(v or "[]")
    except Exception:  # noqa: BLE001
        return []


# ---------------------------------------------------------------- 设置

def _set_mode(tab, image_to_image=False):
    want = "Image to Image" if image_to_image else "Text to Image"
    cur = _js(tab, r"""(()=>{const b=[...document.querySelectorAll('button')]
      .filter(e=>(e.innerText||'').trim()===%s)[0];
      if(!b)return 'NO';return (b.className.indexOf('bg-primary')>=0||b.getAttribute('data-state')==='active')
        ?'ON':'OFF'})()""" % json.dumps(want))
    if cur in ("ON",):
        return "ALREADY"
    r = _btn_rect(tab, want)
    if not r:
        return "NO_BTN"
    _click_xy(tab, r["x"], r["y"])
    time.sleep(1.2)
    return "CLICKED"


def _set_res(tab, res="2K"):
    if res not in RES_BTNS:
        res = "2K"
    r = _btn_rect(tab, res)
    if not r:
        return "NO_BTN"
    _click_xy(tab, r["x"], r["y"])
    time.sleep(0.8)
    return "SET:%s" % res


def _ensure_consent(tab):
    st = _js(tab, "(()=>{const e=document.querySelector(%s);"
                  "return e?(e.getAttribute('data-state')||e.getAttribute('aria-checked')||''):'NO'})()"
             % json.dumps(CHECKBOX))
    if st in ("checked", "true"):
        return "OK"
    r = _rect(tab, CHECKBOX)
    if r:
        _click_xy(tab, r["x"], r["y"])
        time.sleep(0.6)
    return "CLICKED"


def _upload_refs(tab, paths):
    """把参考图塞进 input[type=file]，支持多张（站点上限 9 张/5MB）。"""
    if not paths:
        return "SKIP"
    try:
        r = tab.send("Runtime.evaluate",
                     expression="document.querySelector('input[type=file][accept=\"image/*\"]')",
                     returnByValue=False)
        oid = (r.get("result") or {}).get("objectId")
        if not oid:
            return "NO_INPUT"
        tab.send("DOM.setFileInputFiles", files=list(paths), objectId=oid)
        time.sleep(2.5)
        return "OK:%d" % len(paths)
    except Exception as e:  # noqa: BLE001
        return "ERR:%s" % e


def _fill(tab, prompt):
    r = _rect(tab, PROMPT_SEL)
    if not r:
        raise RuntimeError("wan27ai 提示词框不存在")
    _click_xy(tab, r["x"], r["y"])
    time.sleep(0.3)
    # 清空（React 受控组件：全选 + 输入覆盖最稳）
    for typ, key, code, vk, mod in (("keyDown", "a", "KeyA", 65, 2),
                                    ("keyUp", "a", "KeyA", 65, 2)):
        tab.send("Input.dispatchKeyEvent", type=typ, key=key, code=code,
                 windowsVirtualKeyCode=vk, nativeVirtualKeyCode=vk, modifiers=mod)
    tab.send("Input.insertText", text=prompt)
    time.sleep(0.8)
    n = int(str(_js(tab, "(()=>{const e=document.querySelector(%s);"
                        "return e?String((e.value||'').length):'-1'})()" % json.dumps(PROMPT_SEL)) or "-1"))
    if n < 4:
        raise RuntimeError("wan27ai 提示词填写失败（长度 %d）" % n)
    return n


# ---------------------------------------------------------------- 结果

# 站内素材/徽章都排除，只留疑似生成结果
RESULT_JS = r"""JSON.stringify([...document.querySelectorAll('img')]
  .map(i=>({s:(i.getAttribute('src')||''),w:i.naturalWidth||0,h:i.naturalHeight||0}))
  .filter(o=>o.s.indexOf('http')===0&&o.s.indexOf('/imgs/')<0&&o.s.indexOf('googleusercontent')<0
    &&o.s.indexOf('badge')<0&&o.s.indexOf('logo')<0&&o.s.indexOf('svg')<0&&o.w>=256)
  .map(o=>o.s))"""


def _results(tab):
    try:
        return set(json.loads(_js(tab, RESULT_JS) or "[]"))
    except Exception:  # noqa: BLE001
        return set()


def generate(prompt, ratio=None, res="2K", refs=None, timeout=POLL_TIMEOUT, log=print):
    """生图，返回结果图 URL 列表。

    ratio 本站在页面上没有比例选项（由提示词控制），保留形参只为接口一致。
    refs：本地图片路径列表（≤9），非空则自动切到 Image to Image。
    """
    tab, tid = _tab(log)
    try:
        left, cost = _credits(tab)
        log("  wan27ai：剩余 %s credits，本次需 %s" % (left, cost))
        if left >= 0 and cost > 0 and left < cost:
            raise RuntimeError("wan27ai 额度不足（剩 %d / 需 %d）；该站匿名每日仅 10 credits，"
                               "1K 就要 20，需充值后才能用" % (left, cost))

        log("  wan27ai：模式 %s" % _set_mode(tab, bool(refs)))
        if refs:
            log("  wan27ai：参考图 %s" % _upload_refs(tab, refs[:9]))
        log("  wan27ai：分辨率 %s" % _set_res(tab, res))
        log("  wan27ai：免责勾选 %s" % _ensure_consent(tab))

        base = _results(tab)
        log("  wan27ai：基线图 %d 张" % len(base))
        n = _fill(tab, prompt)
        log("  wan27ai：提示词已填（%d 字）" % n)
        time.sleep(0.8)

        r = _btn_rect(tab, "Generate Images")
        if not r:
            raise RuntimeError("wan27ai 提交按钮不存在")
        if r.get("dis"):
            raise RuntimeError("wan27ai 提交按钮被禁用（提示词或免责勾选未就绪）")
        _click_xy(tab, r["x"], r["y"])
        log("  wan27ai：已提交，等待出图…")

        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(4)
            toasts = _toast(tab)
            for tst in toasts:
                low = tst.lower()
                if "insufficient" in low or "credit" in low and ("top up" in low or "not enough" in low):
                    raise RuntimeError("wan27ai 额度不足：%s" % tst)
                if "fail" in low or "error" in low:
                    raise RuntimeError("wan27ai 生成失败：%s" % tst)
            new = _results(tab) - base
            if new:
                time.sleep(2)
                urls = sorted(_results(tab) - base)
                log("  wan27ai：出图 %d 张（%.0fs）" % (len(urls), time.time() - t0))
                return urls
        raise RuntimeError("wan27ai 生成超时 %ds（页面：%s）"
                           % (timeout, _body(tab, 200).replace("\n", " / ")[:120]))
    finally:
        try:
            tab.close()
        except Exception:  # noqa: BLE001
            pass


def ready():
    out = {"cdp": False, "tab": False, "logged_in": None, "credits": None, "cost": None}
    try:
        out["cdp"] = True
        t = cdp.find(_is_w27)
        out["tab"] = bool(t)
        if t:
            tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=15)
            left, cost = _credits(tab)
            out["credits"], out["cost"] = left, cost
            out["logged_in"] = True  # 站点不要求登录
            tab.close()
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(ready(), ensure_ascii=False))
    if len(sys.argv) > 1:
        print(json.dumps(generate(sys.argv[1]), ensure_ascii=False, indent=2))
