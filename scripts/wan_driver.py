# -*- coding: utf-8 -*-
"""通义万相（create.wan.video）网页版生图驱动 —— 裸 CDP 版。

页面：https://create.wan.video/generate/image/generate?model=wan2.7-pro
与 jimeng_driver / baidu_driver 同一模式：直连夸克 --remote-debugging-port。

2026-12-03 实测要点：
- 输入框是 Slate 编辑器，且 **初始不存在**：
  必须对占位区 `[class^=BottomAreaCenter-]` 派发**真实鼠标事件**（JS .click() 无效），
  之后才会挂出 `div[contenteditable=true]`。
- 提示词用 `Input.insertText` 写入（Slate 能识别，比合成 paste 可靠）。
- 设置面板：点 `[class^=Title-]`（显示「2K 1:1」的胶囊）
  → `[data-test-id="creation-form-box-Setting"]`
  → 分辨率 `.ant-segmented-item` 文本 1K/2K/4K；比例 1:1/16:9/9:16/4:3/3:4/Free
- 模型下拉：`[data-test-id="creation-form-button-model"]` → `.ant-popover` 里点名字
- 提交：`[data-test-id="creation-form-button-submit"]`（真实鼠标点击）；
  积分不足时该 div 带 `disabled` 属性，点了没反应，必须提前判断。
- 一次提交固定出 4 张，扣 2 积分（Wan2.7 Pro）。结果图：
  `https://cdn.wanxai.com/wanx/<taskId>/text_to_image/<hash>_<i>.png?x-oss-process=...`
  **去掉 query 就是原图**（9:16 2K 约 1440×2560，1K 为 720×1280，无水印）。
- 积分：右上 `[class^=CreditWrapper-]`；0 分可点「Check in」领 6 分（1 天有效）。
"""
import json
import re
import time

import quark_cdp as cdp

WAN_URL = "https://create.wan.video/generate/image/generate?model=wan2.7-pro"
LOAD_TIMEOUT = 60
POLL_TIMEOUT = 480

SUBMIT = '[data-test-id="creation-form-button-submit"]'
MODEL_CHIP = '[data-test-id="creation-form-button-model"]'
SETTING_BOX = '[data-test-id="creation-form-box-Setting"]'

MODEL_LABELS = {
    "wan2.7-pro": "Wan2.7 Pro",
    "wan2.7": "Wan2.7",
    "wan2.6": "Wan 2.6",
    "wan2.5": "Wan2.5 Preview",
    "wan2.2-flash": "Wan2.2 Flash",
    "wan2.1-plus": "Wan2.1 Plus",
}

_QUOTA_HINTS = ("积分不足", "credits are not enough", "Insufficient credits",
                "Not enough credits", "余额不足", "充值", "Subscribe")
_FAIL_HINTS = ("Generation failed", "生成失败", "内容不合规", "违规", "failed")

# 结果图：只要 cdn.wanxai.com 下的成品（text_to_image / image_edit）
_RESULT_Q = ("q=document.querySelectorAll('img'),"
             "s=(x.getAttribute('src')||''),"
             "u=s.split('?')[0]")


def _is_wan(t):
    return t.get("type") == "page" and "create.wan.video" in (t.get("url") or "")


def _js(tab, expr):
    return tab.eval(expr)


def _rect(tab, sel):
    r = _js(tab, "JSON.stringify((()=>{const e=document.querySelector(%s);if(!e)return null;"
                 "const b=e.getBoundingClientRect();return {x:b.x+b.width/2,y:b.y+b.height/2}})())"
                 % json.dumps(sel))
    return json.loads(r) if r and r not in ("null", "") else None


def _click_xy(tab, x, y):
    """真实鼠标点击（Slate / antd 都只认真实事件）。"""
    tab.send("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    time.sleep(0.15)
    tab.send("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y,
             button="left", clickCount=1)
    tab.send("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y,
             button="left", clickCount=1)


def _click(tab, sel):
    r = _rect(tab, sel)
    if not r:
        return "NO_EL"
    _click_xy(tab, r["x"], r["y"])
    return "OK"


def _esc(tab):
    for typ in ("keyDown", "keyUp"):
        tab.send("Input.dispatchKeyEvent", type=typ, key="Escape", code="Escape",
                 windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
    time.sleep(0.5)


# ---------------------------------------------------------------- 页面准备

def _body(tab, n=400):
    try:
        return str(_js(tab, "document.body?document.body.innerText.slice(0,%d):''" % n) or "")
    except Exception:  # noqa: BLE001
        return ""


def _dismiss_notice(tab):
    """关掉公告 / 新手引导弹窗。"""
    hit = _js(tab, r"""(()=>{const bs=[...document.querySelectorAll('button')];
      const b=bs.find(e=>/^(Understood|Got it|I agree|Accept|知道了|我知道了|同意)$/i
        .test((e.innerText||'').trim()));
      if(!b)return 'NONE';b.click();return 'CLOSED'})()""")
    if hit == "CLOSED":
        time.sleep(1)
    return hit


def _composer_ready(tab):
    return bool(_js(tab, "(()=>!!document.querySelector('div[contenteditable=true]'))()"))


def _open_composer(tab):
    """Slate 编辑器要真实点击占位区才会挂载。"""
    if _composer_ready(tab):
        return True
    for sel in ('[class^="BottomAreaCenter-"]', '[class^="PlainText-"]',
                '[class*="Wanbox"]'):
        r = _rect(tab, sel)
        if r:
            _click_xy(tab, r["x"], r["y"])
            time.sleep(1.8)
            if _composer_ready(tab):
                return True
    return _composer_ready(tab)


def _wait_ready(tab, timeout=LOAD_TIMEOUT):
    t0 = time.time()
    while time.time() - t0 < timeout:
        _dismiss_notice(tab)
        if _js(tab, "(()=>!!document.querySelector('[data-test-id=\"creation-form-button-model\"]'))()"):
            _open_composer(tab)
            return True
        time.sleep(1.5)
    return False


def _tab(log):
    """复用已登录万相标签页；没有就新建。"""
    for t in cdp.targets():
        if _is_wan(t):
            try:
                tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=20)
                if _wait_ready(tab, timeout=25):
                    return tab, t["id"]
                tab.close()
            except Exception:  # noqa: BLE001
                continue
    t = cdp.new_tab(WAN_URL)
    log("  万相：新建标签页 %s" % t["id"][:8])
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=30)
    if not _wait_ready(tab):
        raise RuntimeError("万相页面未就绪（加载失败/未登录）")
    return tab, t["id"]


# ---------------------------------------------------------------- 积分

def _credits(tab):
    txt = _js(tab, "(()=>{const a=document.querySelector('[class^=CreditWrapper-]');"
                   "return a?(a.innerText||'').trim():''})()")
    m = re.search(r"\d+", str(txt or ""))
    return int(m.group(0)) if m else -1


def _submit_disabled(tab):
    return bool(_js(tab, "(()=>{const b=document.querySelector(%s);"
                         "return !!(b&&b.hasAttribute('disabled'))})()" % json.dumps(SUBMIT)))


def _cost(tab):
    v = _js(tab, "(()=>{const b=document.querySelector(%s);"
                 "return b?(b.innerText||'').trim():''})()" % json.dumps(SUBMIT))
    m = re.search(r"\d+", str(v or ""))
    return int(m.group(0)) if m else 0


def _try_checkin(tab, log):
    """积分 0 时点右上「Check in」领当日 6 分（只在提交按钮禁用时尝试一次）。"""
    try:
        r = _rect(tab, '[class^="CreditWrapper-"]')
        if not r:
            return "NO_CREDIT_EL"
        tab.send("Input.dispatchMouseEvent", type="mouseMoved", x=r["x"], y=r["y"])
        time.sleep(1.5)
        res = _js(tab, r"""(()=>{const p=[...document.querySelectorAll('.ant-popover')]
          .find(e=>e.offsetParent!==null&&/Check in|Earn Daily/i.test(e.innerText||''));
          if(!p)return 'NO_POP';const b=p.querySelector('button');
          if(!b)return 'NO_BTN';b.click();return 'CLICKED'})()""")
        log("  万相：签到 %s" % res)
        time.sleep(3)
        _esc(tab)
        return res
    except Exception as e:  # noqa: BLE001
        return "ERR:%s" % e


# ---------------------------------------------------------------- 设置

def _model_now(tab):
    return str(_js(tab, "(()=>{const e=document.querySelector(%s);"
                        "return e?(e.innerText||'').trim():''})()" % json.dumps(MODEL_CHIP)) or "")


def _ensure_model(tab, label, log):
    if not label:
        return "SKIP"
    cur = _model_now(tab)
    if cur == label:
        return "ALREADY"
    if _click(tab, MODEL_CHIP) != "OK":
        return "NO_CHIP"
    time.sleep(1.3)
    r = _js(tab, r"""JSON.stringify((()=>{const p=[...document.querySelectorAll('.ant-popover')]
      .find(e=>e.offsetParent!==null&&/^Models/.test((e.innerText||'').trim()));
      if(!p)return null;
      const it=[...p.querySelectorAll('*')].filter(e=>e.children.length===0
        &&(e.innerText||'').trim()===%s);
      if(!it.length)return 'NO_ITEM';
      it[0].scrollIntoView({block:'center'});
      const b=it[0].getBoundingClientRect();
      return {x:b.x+b.width/2,y:b.y+b.height/2};})())""" % json.dumps(label))
    if not r or r in ("null", '"NO_ITEM"'):
        _esc(tab)
        return "NO_ITEM"
    d = json.loads(r)
    _click_xy(tab, d["x"], d["y"])
    time.sleep(1.8)
    got = _model_now(tab)
    log("  万相：模型 %s -> %s" % (label, got))
    return "OK" if got == label else "MISMATCH:%s" % got


_SET_CHIP_JS = r"""JSON.stringify((()=>{
  const scope=document.querySelector('[class*="WanboxWrapper"]')||document.body;
  const can=[...scope.querySelectorAll('[class^="Title-"]')]
    .filter(e=>e.offsetParent!==null&&/^\s*(\d+K|Free)\s+\S+\s*$/.test((e.innerText||'').trim()));
  if(!can.length)return null;
  const b=can[0].getBoundingClientRect();
  return {x:b.x+b.width/2,y:b.y+b.height/2,t:(can[0].innerText||'').replace(/\s+/g,' ').trim()};})())"""


def _set_options(tab, ratio=None, res=None, log=print):
    """设置分辨率与画面比例；失败不阻断（用页面当前值）。"""
    got = _js(tab, _SET_CHIP_JS)
    if not got or got == "null":
        return {"err": "NO_CHIP"}
    d = json.loads(got)
    _click_xy(tab, d["x"], d["y"])
    time.sleep(1.3)
    out = _js(tab, r"""JSON.stringify((()=>{
      const p=document.querySelector('[data-test-id="creation-form-box-Setting"]');
      if(!p)return {err:'NO_BOX'};
      const pick=(txt)=>{const it=[...p.querySelectorAll('.ant-segmented-item')]
        .find(e=>(e.innerText||'').trim()===txt);
        if(!it)return 'NO:'+txt;
        const inp=it.querySelector('input');
        if(inp&&inp.checked)return 'OK:'+txt;
        it.click();return 'SET:'+txt;};
      const out={};
      if(%s)out.res=pick(%s);
      if(%s)out.ratio=pick(%s);
      return out;})())"""
               % ("true" if res else "false", json.dumps(res),
                  "true" if ratio else "false", json.dumps(ratio)))
    _esc(tab)
    log("  万相：设置 %s" % out)
    return json.loads(out) if out else {}


# ---------------------------------------------------------------- 输入 / 提交

def _fill(tab, prompt):
    if not _composer_ready(tab) and not _open_composer(tab):
        raise RuntimeError("万相提示词框未出现")
    _js(tab, "(()=>{const e=document.querySelector('div[contenteditable=true]');"
             "if(e)e.focus();return 'F'})()")
    # 全选 + 退格清空（Slate 不认设置 innerText）
    for typ, key, code, vk, mod in (("keyDown", "a", "KeyA", 65, 2),
                                    ("keyUp", "a", "KeyA", 65, 2),
                                    ("keyDown", "Backspace", "Backspace", 8, 0),
                                    ("keyUp", "Backspace", "Backspace", 8, 0)):
        tab.send("Input.dispatchKeyEvent", type=typ, key=key, code=code,
                 windowsVirtualKeyCode=vk, nativeVirtualKeyCode=vk, modifiers=mod)
    time.sleep(0.4)
    tab.send("Input.insertText", text=prompt)
    time.sleep(1)
    n = int(str(_js(tab, "(()=>{const e=document.querySelector('div[contenteditable=true]');"
                        "return e?String((e.innerText||'').trim().length):'-1'})()") or "-1"))
    if n < 4:
        raise RuntimeError("万相提示词填写失败（长度 %d）" % n)
    return n


RESULT_JS = r"""JSON.stringify([...document.querySelectorAll('img')]
  .map(i=>(i.getAttribute('src')||'').split('?')[0])
  .filter(s=>s.indexOf('cdn.wanxai.com')>=0&&/\.(png|jpg|jpeg|webp)$/i.test(s)))"""


def _results(tab):
    try:
        return set(json.loads(_js(tab, RESULT_JS) or "[]"))
    except Exception:  # noqa: BLE001
        return set()


def generate(prompt, ratio="9:16", res="2K", model="wan2.7-pro",
             timeout=POLL_TIMEOUT, log=print):
    """生图，返回原图 URL 列表（不带缩略参数，无水印）。"""
    label = MODEL_LABELS.get(model, "Wan2.7 Pro")
    tab, tid = _tab(log)
    try:
        log("  万相：积分 %d，本次消耗 %d" % (_credits(tab), _cost(tab)))
        _ensure_model(tab, label, log)
        _set_options(tab, ratio=ratio, res=res, log=log)
        _open_composer(tab)

        base = _results(tab)
        log("  万相：基线图 %d 张" % len(base))
        n = _fill(tab, prompt)
        log("  万相：提示词已填（%d 字）" % n)
        time.sleep(1)

        if _submit_disabled(tab):
            _try_checkin(tab, log)
            time.sleep(2)
            if _submit_disabled(tab):
                raise RuntimeError("万相积分不足（当前 %d），提交按钮不可用；"
                                   "请到 create.wan.video 签到或充值" % _credits(tab))

        r = _rect(tab, SUBMIT)
        if not r:
            raise RuntimeError("万相提交按钮不存在")
        _click_xy(tab, r["x"], r["y"])
        log("  万相：已提交，等待出图…")

        t0 = time.time()
        seen_err = ""
        while time.time() - t0 < timeout:
            time.sleep(5)
            new = _results(tab) - base
            if new:
                time.sleep(2)
                urls = sorted(_results(tab) - base)
                log("  万相：出图 %d 张（%.0fs）" % (len(urls), time.time() - t0))
                return urls
            if int(time.time() - t0) % 30 < 5:
                body = _body(tab, 800)
                for h in _QUOTA_HINTS:
                    if h in body:
                        seen_err = h
                        break
                for h in _FAIL_HINTS:
                    if h in body:
                        seen_err = seen_err or h
                        break
            if seen_err:
                raise RuntimeError("万相生成失败：%s" % seen_err)
        raise RuntimeError("万相生成超时 %ds（页面：%s）"
                           % (timeout, _body(tab, 200).replace("\n", " / ")[:120]))
    finally:
        try:
            tab.close()
        except Exception:  # noqa: BLE001
            pass


def ready():
    out = {"cdp": False, "tab": False, "logged_in": None, "credits": None}
    try:
        out["cdp"] = True
        t = cdp.find(_is_wan)
        out["tab"] = bool(t)
        if t:
            tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=15)
            body = _body(tab, 300)
            out["logged_in"] = not re.search(r"Sign in|Log in|登录", body)
            out["credits"] = _credits(tab)
            tab.close()
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(ready(), ensure_ascii=False))
    if len(sys.argv) > 1:
        print(json.dumps(generate(sys.argv[1]), ensure_ascii=False, indent=2))
