# -*- coding: utf-8 -*-
"""RunningHub **国际站**「Runow」网页生图驱动 —— 裸 CDP 版。

页面：https://www.runninghub.ai/runow/home?mode=image
和 `runow_driver.py`（.cn 站）是同一套 qcv2 前端，只是账号/积分/CDN 独立。

2026-12-03 实测：
- 提示词 `div[contenteditable].qcv2-hero-mention-editor`，必须**真实鼠标点击**才聚焦，
  再 `Input.insertText`；清空用 Ctrl+A + Backspace。填好后 `.is-send` 才解除 disabled。
- 模型：`.qcv2-hero-chip.is-model` → `.qcv2-model-dropdown`（28 个，需 scrollIntoView）。
  单价只有选中后才显示在 `.qcv2-hero-fee-value`（形如 `13.6积分` / `免费` / `实时价格 —`）。
- 2026-12-03 全量价格扫描结果（见 `_rhai_prices.json`）：
    免费            GPT Image2.0-Low-Cost
    免费            Nano Banana2-Low-Cost      ← 默认用这个（免费里一致性最好）
    6.8积分         Nano Banana2-Lite-Low-Cost
    10.88积分       Seedream 5.0 Flash
    13.6积分        Seedream 5.5 / Seedream V4.7 / Grok Imagine--Official
    … 最贵 522.92  Kling 4.0 Long Image
- 比例/分辨率：`.qcv2-hero-chip.is-params` → `.qcv2-panel-params`，
  两组 `.qcv2-panel-param`：图片比例（8 档）、分辨率（1k/2k/4k/3k，**比 .cn 多 3k**）。
  用 `aria-pressed` 判断已选。
- ⚠️ **标签页必须在前台**，否则进度计时被节流卡死（同 .cn 站）。
"""
import json
import re
import time

import quark_cdp as cdp

HOME_URL = "https://www.runninghub.ai/runow/home?mode=image"

# 免费档（按 2026-12-03 全量扫描）
FREE_MODEL = "Nano Banana2-Low-Cost"
FREE_ALT = "GPT Image2.0-Low-Cost"
CHEAPEST_PAID = "Nano Banana2-Lite-Low-Cost"   # 6.8 积分

LOAD_TIMEOUT = 90
POLL_TIMEOUT = 600

EDITOR = ".qcv2-hero-mention-editor"
SEND = ".qcv2-composer-button.is-send"
MODEL_CHIP = ".qcv2-hero-chip.is-model"
PARAMS_CHIP = ".qcv2-hero-chip.is-params"
MODEL_PANEL = ".qcv2-model-dropdown"
PARAMS_PANEL = ".qcv2-panel-params"
MODE_MENU = ".qcv2-composer-mode-menu"
FEE = ".qcv2-hero-fee-value"

# .ai 站的结果图走香港节点：rh-hk-qc-files.xiaoyaoyou.com/qc/archive/...
# 只认 /qc/archive/ —— 首页推荐图和上传素材都是 /uploads/，必须排除，
# 否则一提交就会把推荐图误判成"出图了"（实测 7s 假成功）。
RESULT_MARK = "/qc/archive/"


def _is_rh(t):
    url = t.get("url") or ""
    return t.get("type") == "page" and "runninghub.ai" in url


def _js(tab, expr):
    return tab.eval(expr)


def _rect_js(tab, finder):
    r = _js(tab, "JSON.stringify((()=>{const e=%s;if(!e)return null;"
                 "const b=e.getBoundingClientRect();"
                 "if(b.width<2||b.height<2)return null;"
                 "return {x:b.x+b.width/2,y:b.y+b.height/2}})())" % finder)
    return json.loads(r) if r and r not in ("null", "") else None


def _click_xy(tab, x, y):
    tab.send("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    time.sleep(0.15)
    tab.send("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1)
    time.sleep(0.05)
    tab.send("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", clickCount=1)


def _click(tab, finder, wait=1.0):
    r = _rect_js(tab, finder)
    if not r:
        return False
    _click_xy(tab, r["x"], r["y"])
    time.sleep(wait)
    return True


def _esc(tab):
    for typ in ("keyDown", "keyUp"):
        tab.send("Input.dispatchKeyEvent", type=typ, key="Escape", code="Escape",
                 windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
    time.sleep(0.5)


def _body(tab, n=800):
    try:
        return str(_js(tab, "document.body?document.body.innerText.slice(0,%d):''" % n) or "")
    except Exception:  # noqa: BLE001
        return ""


def _bring(tab):
    try:
        tab.send("Page.bringToFront")
        tab.send("Emulation.setFocusEmulationEnabled", enabled=True)
    except Exception:  # noqa: BLE001
        pass


def _wait_ready(tab, timeout=LOAD_TIMEOUT):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if _js(tab, "(()=>!!document.querySelector('%s'))()" % EDITOR):
            time.sleep(1.5)
            return True
        time.sleep(1.5)
    return False


def _tab(log):
    for t in cdp.targets():
        if _is_rh(t):
            try:
                tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=25)
                if _wait_ready(tab, timeout=25):
                    return tab, t["id"]
                tab.close()
            except Exception:  # noqa: BLE001
                continue
    t = cdp.new_tab(HOME_URL)
    log("  runow.ai：新建标签页 %s" % t["id"][:8])
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=40)
    if not _wait_ready(tab):
        raise RuntimeError("Runow(ai) 页面未就绪（加载失败）")
    return tab, t["id"]


# ---------------------------------------------------------------- 设置

def _ensure_page_mode(tab):
    cur = str(_js(tab, "(()=>{const e=document.querySelector('%s');"
                       "return e?(e.innerText||'').trim():''})()" % MODE_MENU) or "")
    if cur == "图片":
        return "ALREADY"
    if not _click(tab, "document.querySelector('%s')" % MODE_MENU, wait=1.5):
        return "NO_MENU"
    ok = _click(tab, r"""[...document.querySelectorAll('*')].find(e=>e.offsetParent!==null
        &&(e.innerText||'').trim()==='图片'&&e.children.length<=2
        &&e.closest('[class*=dropdown],[class*=menu],[class*=panel]'))""", wait=1.5)
    return "CLICKED" if ok else "NO_OPT"


def _model_now(tab):
    return str(_js(tab, "(()=>{const e=document.querySelector('%s');"
                       "return e?(e.innerText||'').replace(/\\n/g,' ').trim():''})()"
                 % MODEL_CHIP) or "")


def _fee(tab):
    return str(_js(tab, "(()=>{const e=document.querySelector('%s');"
                       "return e?e.innerText.trim():''})()" % FEE) or "")


def _fee_value(tab):
    """把 `13.6积分` / `免费` 解析成数值；免费=0，读不到=-1。"""
    txt = _fee(tab)
    if "免费" in txt:
        return 0.0
    m = re.search(r"([\d.]+)", txt)
    return float(m.group(1)) if m else -1.0


def _models(tab):
    raw = _js(tab, "JSON.stringify([...document.querySelectorAll('.qcv2-model-row')]"
                   ".map(e=>((e.querySelector('strong')||{}).innerText||'').trim()))")
    try:
        return [s for s in json.loads(raw or "[]") if s]
    except Exception:  # noqa: BLE001
        return []


def _ensure_model(tab, name=FREE_MODEL):
    cur = _model_now(tab)
    if name in cur:
        return "ALREADY:%s" % cur
    # 下拉可能是开着的（上一次操作留下），开着的状态下再点 chip 会把它关掉
    if not _js(tab, "(()=>!!document.querySelector('%s'))()" % MODEL_PANEL):
        if not _click(tab, "document.querySelector('%s')" % MODEL_CHIP, wait=1.8):
            return "NO_CHIP"
        if not _js(tab, "(()=>!!document.querySelector('%s'))()" % MODEL_PANEL):
            _click(tab, "document.querySelector('%s')" % MODEL_CHIP, wait=1.8)
    if not _js(tab, "(()=>!!document.querySelector('%s'))()" % MODEL_PANEL):
        return "NO_PANEL"
    found = _js(tab, r"""(()=>{const p=document.querySelector('%s');
      const rows=[...p.querySelectorAll('.qcv2-model-row')];
      const it=rows.find(e=>(((e.querySelector('strong')||{}).innerText)||'').trim()===%s);
      if(!it)return 'NO_ITEM';it.scrollIntoView({block:'center'});return 'OK'})()"""
                 % (MODEL_PANEL, json.dumps(name)))
    if found != "OK":
        return "NO_ITEM"
    time.sleep(0.7)
    if not _click(tab, r"""(()=>{const p=document.querySelector('%s');
      const rows=[...p.querySelectorAll('.qcv2-model-row')];
      return rows.find(e=>(((e.querySelector('strong')||{}).innerText)||'').trim()===%s)})()"""
                  % (MODEL_PANEL, json.dumps(name)), wait=1.8):
        return "CLICK_FAIL"
    cur = _model_now(tab)
    return "SET:%s" % cur if name in cur else "MISMATCH:%s" % cur


def _set_params(tab, ratio=None, res=None):
    """比例 9:16 等；分辨率 1k/2k/3k/4k（小写）。"""
    if not ratio and not res:
        return "SKIP"
    opened = False
    for _ in range(3):
        if not _click(tab, "document.querySelector('%s')" % PARAMS_CHIP, wait=1.8):
            return "NO_CHIP"
        if _js(tab, "(()=>!!document.querySelector('%s'))()" % PARAMS_PANEL):
            opened = True
            break
    if not opened:
        return "NO_PANEL"
    out = []
    for group, want in (("图片比例", ratio), ("分辨率", res)):
        if not want:
            continue
        ok = _js(tab, r"""(()=>{const p=document.querySelector('%s');
          const g=[...p.querySelectorAll('.qcv2-panel-param')].find(e=>(e.innerText||'').trim().indexOf(%s)===0);
          if(!g)return 'NO_GROUP';
          const btns=[...g.querySelectorAll('button')];
          const it=btns.find(b=>((b.innerText||'').trim()===%s)||((b.getAttribute('title')||'')===%s));
          if(!it)return 'NO_ITEM';
          if(it.getAttribute('aria-pressed')==='true')return 'ALREADY';
          it.click();return 'OK'})()"""
                 % (PARAMS_PANEL, json.dumps(group), json.dumps(want), json.dumps(want)))
        out.append("%s=%s" % (group, ok))
        time.sleep(0.6)
    _esc(tab)
    now = str(_js(tab, "(()=>{const e=document.querySelector('%s');"
                      "return e?(e.getAttribute('aria-label')||e.innerText||'').trim():''})()"
                 % PARAMS_CHIP) or "")
    return "%s -> %s" % (",".join(out), now)


def _set_count(tab, n=1):
    r = _rect_js(tab, "document.querySelector('.qcv2-generate-count')")
    if not r:
        return "SKIP"
    _click_xy(tab, r["x"], r["y"])
    time.sleep(1.2)
    ok = _js(tab, r"""(()=>{const want=%s;
      const it=[...document.querySelectorAll('*')].find(e=>e.offsetParent!==null
        &&(e.innerText||'').trim()===want&&e.children.length<=2);
      if(!it)return 'NO_ITEM';it.click();return 'OK'})()""" % json.dumps("%d张" % n))
    time.sleep(0.6)
    return str(ok)


def _fill(tab, prompt):
    if not _click(tab, "document.querySelector('%s')" % EDITOR, wait=0.6):
        raise RuntimeError("Runow(ai) 提示词框不存在")
    for typ in ("keyDown", "keyUp"):
        tab.send("Input.dispatchKeyEvent", type=typ, key="a", code="KeyA",
                 windowsVirtualKeyCode=65, nativeVirtualKeyCode=65, modifiers=2)
    for typ in ("keyDown", "keyUp"):
        tab.send("Input.dispatchKeyEvent", type=typ, key="Backspace", code="Backspace",
                 windowsVirtualKeyCode=8, nativeVirtualKeyCode=8)
    time.sleep(0.4)
    tab.send("Input.insertText", text=prompt)
    time.sleep(1.0)
    n = str(_js(tab, "(()=>{const e=document.querySelector('%s');"
                     "return e?String((e.innerText||'').length):'-1'})()" % EDITOR) or "-1")
    try:
        ln = int(n)
    except Exception:  # noqa: BLE001
        ln = -1
    if ln < 4:
        raise RuntimeError("Runow(ai) 提示词填写失败（长度 %s）" % n)
    return ln


# ---------------------------------------------------------------- 结果

def _results(tab):
    """只认 `/qc/archive/` 归档图（生成结果），去掉 query 取原图。"""
    raw = _js(tab, "JSON.stringify([...document.querySelectorAll('img')]"
                   ".map(i=>(i.getAttribute('src')||'')))")
    try:
        srcs = json.loads(raw or "[]")
    except Exception:  # noqa: BLE001
        return set()
    return {s.split("?")[0] for s in srcs if RESULT_MARK in s}


def generate(prompt, ratio="9:16", res="2K", n=1, model=FREE_MODEL,
             timeout=POLL_TIMEOUT, log=print):
    """生图，返回结果图 URL 列表（原图）。"""
    tab, tid = _tab(log)
    try:
        _bring(tab)
        log("  runow.ai：页面模式 %s" % _ensure_page_mode(tab))
        log("  runow.ai：模型 %s" % _ensure_model(tab, model))
        if res:
            log("  runow.ai：参数 %s" % _set_params(tab, ratio=ratio, res=str(res).lower()))
        if n and n > 1:
            log("  runow.ai：数量 %s" % _set_count(tab, n))
        log("  runow.ai：当前计费 %s" % _fee(tab))

        base = _results(tab)
        log("  runow.ai：基线结果图 %d 张" % len(base))

        ln = _fill(tab, prompt)
        log("  runow.ai：提示词已填（%d 字）" % ln)

        dis = str(_js(tab, "(()=>{const b=[...document.querySelectorAll('%s')]"
                           ".find(e=>e.offsetParent!==null);"
                           "return b?String(b.disabled):'NO'})()" % SEND) or "NO")
        if dis == "NO":
            raise RuntimeError("Runow(ai) 提交按钮不存在")
        if dis == "true":
            raise RuntimeError("Runow(ai) 提交按钮被禁用（提示词未生效）")

        if not _click(tab, r"""[...document.querySelectorAll('%s')].find(e=>e.offsetParent!==null)""" % SEND,
                      wait=0.5):
            raise RuntimeError("Runow(ai) 提交按钮点击失败")
        log("  runow.ai：已提交，等待出图…")

        t0 = time.time()
        stuck = 0
        last = ""
        while time.time() - t0 < timeout:
            time.sleep(5)
            new = _results(tab) - base
            if new:
                time.sleep(2)
                urls = sorted(_results(tab) - base)
                log("  runow.ai：出图 %d 张（%.0fs）" % (len(urls), time.time() - t0))
                return urls
            body = _body(tab, 600)
            if re.search(r"生成失败|违规|不符合|敏感|风控|失败|insufficient|failed", body, re.I):
                raise RuntimeError("Runow(ai) 生成失败：%s" % body.replace("\n", " / ")[:160])
            if body == last:
                stuck += 1
                if stuck >= 2:
                    _bring(tab)
                    stuck = 0
            else:
                last = body
                stuck = 0
        raise RuntimeError("Runow(ai) 生成超时 %ds（页面：%s）"
                           % (timeout, _body(tab, 200).replace("\n", " / ")[:120]))
    finally:
        try:
            tab.close()
        except Exception:  # noqa: BLE001
            pass


def ready():
    out = {"cdp": False, "tab": False, "logged_in": None,
           "model": None, "fee": None, "free_model": FREE_MODEL}
    try:
        out["cdp"] = True
        t = cdp.find(_is_rh)
        out["tab"] = bool(t)
        if t:
            tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=20)
            out["model"] = _model_now(tab)
            out["fee"] = _fee(tab)
            out["url"] = str(_js(tab, "location.href") or "")[:120]
            out["logged_in"] = bool(_js(tab, "(()=>!!document.querySelector('%s'))()" % EDITOR))
            tab.close()
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(ready(), ensure_ascii=False))
    if len(sys.argv) > 1:
        print(json.dumps(generate(sys.argv[1]), ensure_ascii=False, indent=2))
