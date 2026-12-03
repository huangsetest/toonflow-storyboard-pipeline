# -*- coding: utf-8 -*-
"""RunningHub「Runow」网页生图驱动 —— 裸 CDP 版。

页面：https://www.runninghub.cn/runow/home?mode=image
与其它 driver 同一模式：直连夸克 --remote-debugging-port，复用已开的标签页。

2026-12-03 实测要点：
- 这是 RunningHub 新版「Runow」编辑器（React + 自研 qcv2-* 类名），
  提示词是 `div[contenteditable].qcv2-hero-mention-editor`，
  必须**真实鼠标点击**才聚焦，然后 `Input.insertText` 写入。
- 模型选择：`.qcv2-hero-chip.is-model`（button，带 data-qcv2-panel-trigger）
  → 弹出 `.qcv2-model-dropdown`，条目是 DIV，需 scrollIntoView 后真实点击。
  **免费模型 = `全能图片2.0-低价版`**（2K 9:16 出 1536×2752，计费 `free:true`）。
- 比例/分辨率：`.qcv2-hero-chip.is-params` → `.qcv2-panel-params`，
  两组 `.qcv2-panel-param`（图片比例 / 分辨率），条目按 innerText 点。
- 数量：首页有 `.qcv2-generate-count`；项目页合并进 params 芯片的 aria-label。
- 提交：`.qcv2-composer-button.is-send`（34×34 圆形箭头），提示词为空时 `disabled`。
  提交后 URL 变为 `/runow/<projectId>?view=chat`，作品区出现生成中卡片。
- ⚠️ **标签页必须在最前**：页面在后台会被 Chrome 节流，进度计时会卡死
  （`1 个生成中` 一直不消失）。所以每次先 `Page.bringToFront` +
  `Emulation.setFocusEmulationEnabled`。
- 结果图：`https://rh-qc-files.xiaoyaoyou.com/qc/archive/<YYYYMM>/<uid>/<pid>/<nodeId>/<uuid>.jpg`
  **去掉 `?imageMogr2/...` 才是原图**（4.8MB / 1536×2752）；
  带 query 的是 1440 宽 webp（290KB）。原图**左上角有很淡的「AI生成」水印**。
- 模型下拉**不做筛选**时列表很长（30+ 个），其中官方版要积分，只有个别「低价版/免费」是 0 分。
"""
import json
import re
import time

import quark_cdp as cdp

HOME_URL = "https://www.runninghub.cn/runow/home?mode=image"
FREE_MODEL = "全能图片2.0-低价版"

LOAD_TIMEOUT = 90
POLL_TIMEOUT = 600

EDITOR = ".qcv2-hero-mention-editor"
SEND = ".qcv2-composer-button.is-send"
MODEL_CHIP = ".qcv2-hero-chip.is-model"
PARAMS_CHIP = ".qcv2-hero-chip.is-params"
MODEL_PANEL = ".qcv2-model-dropdown"
PARAMS_PANEL = ".qcv2-panel-params"
MODE_MENU = ".qcv2-composer-mode-menu"

RESULT_MARK = "/qc/archive/"


def _is_rh(t):
    return t.get("type") == "page" and "runninghub.cn" in (t.get("url") or "")


def _js(tab, expr):
    return tab.eval(expr)


def _rect_js(tab, finder):
    """finder 是一段 JS 表达式，返回元素；这里转成中心点坐标。"""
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


def _body(tab, n=800):
    try:
        return str(_js(tab, "document.body?document.body.innerText.slice(0,%d):''" % n) or "")
    except Exception:  # noqa: BLE001
        return ""


def _bring(tab):
    """把标签页拉到最前并解除后台节流（否则进度计时会卡死）。"""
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
    """复用已开的 Runow 标签；没有就新建一个首页。"""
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
    log("  runow：新建标签页 %s" % t["id"][:8])
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=40)
    if not _wait_ready(tab):
        raise RuntimeError("Runow 页面未就绪（加载失败）")
    return tab, t["id"]


# ---------------------------------------------------------------- 设置

def _ensure_page_mode(tab):
    """确保创作区在「图片」模式（项目页的创作区会记住上次是视频）。"""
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


def _ensure_model(tab, name=FREE_MODEL):
    cur = _model_now(tab)
    if name in cur:
        return "ALREADY:%s" % cur
    if not _click(tab, "document.querySelector('%s')" % MODEL_CHIP, wait=1.8):
        return "NO_CHIP"
    if not _js(tab, "(()=>!!document.querySelector('%s'))()" % MODEL_PANEL):
        return "NO_PANEL"
    # 滚到目标条目再点（列表 30+ 项，虚拟滚动风险低）
    found = _js(tab, r"""(()=>{const p=document.querySelector('%s');
      const it=[...p.querySelectorAll('*')].find(e=>(e.innerText||'').trim()===%s&&e.children.length<=3);
      if(!it)return 'NO_ITEM';it.scrollIntoView({block:'center'});return 'OK'})()"""
                 % (MODEL_PANEL, json.dumps(name)))
    if found != "OK":
        return "NO_ITEM"
    time.sleep(0.8)
    if not _click(tab, r"""(()=>{const p=document.querySelector('%s');
      return [...p.querySelectorAll('*')].find(e=>(e.innerText||'').trim()===%s&&e.children.length<=3)})()"""
                  % (MODEL_PANEL, json.dumps(name)), wait=1.8):
        return "CLICK_FAIL"
    cur = _model_now(tab)
    return "SET:%s" % cur if name in cur else "MISMATCH:%s" % cur


def _set_params(tab, ratio=None, res=None):
    """比例 9:16 等；分辨率 1k/2k/4k（小写，面板里就是小写）。"""
    if not ratio and not res:
        return "SKIP"
    # 面板偶尔第一次点不开（焦点还在编辑器上），重试 3 次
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
    # 收起面板
    for typ in ("keyDown", "keyUp"):
        tab.send("Input.dispatchKeyEvent", type=typ, key="Escape", code="Escape",
                 windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
    time.sleep(0.6)
    now = str(_js(tab, "(()=>{const e=document.querySelector('%s');"
                      "return e?(e.getAttribute('aria-label')||e.innerText||'').trim():''})()"
                 % PARAMS_CHIP) or "")
    return "%s -> %s" % (",".join(out), now)


def _set_count(tab, n=1):
    """首页有独立数量芯片；项目页合并进 params，点不到就跳过（默认 1 张）。"""
    sel = "document.querySelector('.qcv2-generate-count')"
    r = _rect_js(tab, sel)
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
        raise RuntimeError("Runow 提示词框不存在")
    # 清空：Ctrl+A + Backspace（React/Slate 受控，改 innerHTML 不同步）
    for typ, key, code, vk, mod in (("keyDown", "a", "KeyA", 65, 2),
                                    ("keyUp", "a", "KeyA", 65, 2)):
        tab.send("Input.dispatchKeyEvent", type=typ, key=key, code=code,
                 windowsVirtualKeyCode=vk, nativeVirtualKeyCode=vk, modifiers=mod)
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
        raise RuntimeError("Runow 提示词填写失败（长度 %s）" % n)
    return ln


# ---------------------------------------------------------------- 结果

def _results(tab):
    """只认 /qc/archive/ 归档图（生成结果），去掉 imageMogr2 取原图。"""
    try:
        raw = _js(tab, r"""JSON.stringify([...document.querySelectorAll('img')]
          .map(i=>(i.getAttribute('src')||''))
          .filter(s=>s.indexOf('%s')>=0))""" % RESULT_MARK)
        urls = set()
        for s in json.loads(raw or "[]"):
            urls.add(s.split("?")[0])
        return urls
    except Exception:  # noqa: BLE001
        return set()


def _cost(tab):
    try:
        v = _js(tab, r"""(()=>{const e=[...document.querySelectorAll('*')]
          .filter(x=>x.children.length===0&&/^(免费|[\d,]+积分)$/.test((x.innerText||'').trim()));
          return JSON.stringify([...new Set(e.map(x=>(x.innerText||'').trim()))])})()""")
        return json.loads(v or "[]")
    except Exception:  # noqa: BLE001
        return []


def generate(prompt, ratio="9:16", res="2K", n=1, model=FREE_MODEL,
             timeout=POLL_TIMEOUT, log=print):
    """生图，返回结果图 URL 列表（原图，无水印参数）。

    ratio: 1:1 / 16:9 / 9:16 / 4:3 / 3:4 / 3:2 / 2:3 / 21:9 ...
    res:   1K / 2K / 4K
    model: 默认免费模型「全能图片2.0-低价版」；其它官方版按积分计费
    """
    tab, tid = _tab(log)
    try:
        _bring(tab)
        log("  runow：页面模式 %s" % _ensure_page_mode(tab))
        log("  runow：模型 %s" % _ensure_model(tab, model))
        if res:
            log("  runow：参数 %s" % _set_params(tab, ratio=ratio, res=str(res).lower()))
        if n and n > 1:
            log("  runow：数量 %s" % _set_count(tab, n))
        log("  runow：当前计费 %s" % "/".join(_cost(tab)))

        base = _results(tab)
        log("  runow：基线结果图 %d 张" % len(base))

        ln = _fill(tab, prompt)
        log("  runow：提示词已填（%d 字）" % ln)

        dis = str(_js(tab, "(()=>{const b=[...document.querySelectorAll('%s')]"
                           ".find(e=>e.offsetParent!==null);"
                           "return b?String(b.disabled):'NO'})()" % SEND) or "NO")
        if dis == "NO":
            raise RuntimeError("Runow 提交按钮不存在")
        if dis == "true":
            raise RuntimeError("Runow 提交按钮被禁用（提示词未生效）")

        if not _click(tab, r"""[...document.querySelectorAll('%s')].find(e=>e.offsetParent!==null)""" % SEND,
                      wait=0.5):
            raise RuntimeError("Runow 提交按钮点击失败")
        log("  runow：已提交，等待出图…")

        t0 = time.time()
        stuck = 0
        last = ""
        while time.time() - t0 < timeout:
            time.sleep(5)
            new = _results(tab) - base
            if new:
                time.sleep(2)
                urls = sorted(_results(tab) - base)
                log("  runow：出图 %d 张（%.0fs）" % (len(urls), time.time() - t0))
                return urls
            body = _body(tab, 600)
            if re.search(r"生成失败|违规|不符合|敏感|风控|失败", body):
                raise RuntimeError("Runow 生成失败：%s" % body.replace("\n", " / ")[:160])
            # 后台节流自愈：连续两轮文本没变化就再拉一次前台
            if body == last:
                stuck += 1
                if stuck >= 2:
                    _bring(tab)
                    stuck = 0
            else:
                last = body
                stuck = 0
        raise RuntimeError("Runow 生成超时 %ds（页面：%s）"
                           % (timeout, _body(tab, 200).replace("\n", " / ")[:120]))
    finally:
        try:
            tab.close()
        except Exception:  # noqa: BLE001
            pass


def ready():
    out = {"cdp": False, "tab": False, "logged_in": None, "model": None, "cost": None}
    try:
        out["cdp"] = True
        t = cdp.find(_is_rh)
        out["tab"] = bool(t)
        if t:
            tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=20)
            out["model"] = _model_now(tab)
            out["cost"] = _cost(tab)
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
