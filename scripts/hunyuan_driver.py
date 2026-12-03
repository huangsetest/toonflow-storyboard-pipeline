# -*- coding: utf-8 -*-
"""腾讯元宝（混元 Hy Image）网页版生图驱动 —— 直连 CDP 版。

为什么不用浏览器扩展：
    夸克里加载 bsk 扩展不稳定（服务工作线程会被回收、协议版本易 mismatch），
    而夸克本身就带 `--remote-debugging-port=9333`，直接说 CDP 更稳、更轻。

对外接口：
    ready()                                   -> dict 探测结果
    generate(log, prompt, n=1, timeout=240)   -> [原图 URL, ...]

踩过的坑（务必保留注释，都是血泪）：
1. 输入框是 Quill 富文本 `.ql-editor`，必须用 **CDP Input.insertText** 真实输入；
   直接改 innerHTML / execCommand 不会触发 Quill 状态，发送键会一直灰着。
2. 「AI 生图」是工具栏开关 `button[aria-label="AI 生图"]`，点一下后该按钮**从 DOM 消失**，
   换成芯片条（Hy Image3.5 preview / 比例）。所以「按钮消失」= 已开启。
3. 结果有两种形态：
   - 直接出卡片：`div[data-origin-url]` = 原图 PNG（几 MB）；`img.src` 是 533×400 缩略 webp。
   - 折叠成过程列表 `.hyc-card-box-process-list__content__header-wrapper`（data-status=false），
     **必须先点开**才渲染图片，否则怎么等都是 0 张。
4. 偶发「网络异常，请稍后重试」，元宝会自己重试一次，所以轮询要耐心；
   但若 4 个卡片都是骨架，就是真失败，交给上层换引擎。
"""
import json
import os
import re
import time

import quark_cdp as cdp

YUANBAO_HOME = "https://yuanbao.tencent.com/"
YUANBAO_URL = "https://yuanbao.tencent.com/chat/"
CHAT_PREFIX = "https://yuanbao.tencent.com/chat"

# 命中即判失败（额度 / 风控 / 登录）
_ERR_HINTS = (
    "积分不足", "额度不足", "额度已用完", "次数已用完", "今日次数", "已达上限", "今日额度",
    "内容不合规", "违反", "违规", "无法生成", "生成失败", "请修改后重试", "换个话题",
    "操作过于频繁", "系统繁忙", "请求过于频繁", "当前人数过多",
    "请先登录", "登录后使用", "扫码登录",
)

_TICK = 2.0
_LOAD_TIMEOUT = 30

_TAB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_hy_tab.txt")
_cached_tab_id = None


def _log_default(msg):
    print(msg, flush=True)


def _load_tab_id():
    global _cached_tab_id
    if _cached_tab_id:
        return _cached_tab_id
    try:
        tid = open(_TAB_FILE, encoding="utf-8").read().strip()
        if tid:
            _cached_tab_id = tid
    except Exception:  # noqa: BLE001
        pass
    return _cached_tab_id


def _save_tab_id(tid):
    global _cached_tab_id
    _cached_tab_id = tid
    try:
        open(_TAB_FILE, "w", encoding="utf-8").write(tid)
    except Exception:  # noqa: BLE001
        pass


def _is_chat(t):
    return t.get("type") == "page" and (t.get("url") or "").startswith(CHAT_PREFIX)


# ---------------------------------------------------------------- 探测

_PROBE_JS = ("JSON.stringify({e:!!document.querySelector('.ql-editor'),"
             "b:(document.body?document.body.innerText.slice(0,400):'')})")


def _probe_login(tab):
    """返回 (有输入框, 已登录)。已登录的标志是侧栏出现「用户xxxx」。"""
    try:
        d = json.loads(tab.eval(_PROBE_JS) or "{}")
    except Exception:  # noqa: BLE001
        return False, False
    body = d.get("b") or ""
    return bool(d.get("e")), ("用户" in body and "扫码登录" not in body)


def _open_tab(tid, timeout=12):
    return cdp.Tab(cdp.ws_base() + tid, timeout=timeout)


def _tab(log):
    """复用「已登录」的元宝标签页；都不可用才新建。"""
    global _cached_tab_id
    tid = _load_tab_id()
    if tid:
        try:
            tab = _open_tab(tid)
            ok, logged = _probe_login(tab)
            if ok and logged:
                return tab, False
            tab.close()
        except Exception:  # noqa: BLE001
            pass
        _cached_tab_id = None

    try:
        cands = [t for t in cdp.targets() if _is_chat(t)]
    except Exception:  # noqa: BLE001
        cands = []
    for t in cands:
        try:
            tab = _open_tab(t["id"])
            ok, logged = _probe_login(tab)
            if ok and logged:
                _save_tab_id(t["id"])
                return tab, False
            tab.close()
        except Exception:  # noqa: BLE001
            continue

    t = cdp.new_tab(YUANBAO_URL)
    log("  元宝：新建标签页 %s" % t["id"][:8])
    _save_tab_id(t["id"])
    tab = _open_tab(t["id"], timeout=30)
    t0 = time.time()
    while time.time() - t0 < _LOAD_TIMEOUT:
        ok, _ = _probe_login(tab)
        if ok:
            break
        time.sleep(1)
    return tab, True


def _check_login(tab):
    ok, logged = _probe_login(tab)
    if not ok:
        raise RuntimeError("元宝输入框未出现（页面卡住或网络异常）")
    if not logged:
        raise RuntimeError("元宝未登录，请先在夸克里登录 yuanbao.tencent.com")


def _new_chat(tab, log):
    """点侧栏「新建对话」回到空会话（不整页刷新，省加载与登录态风险）。"""
    try:
        r = tab.eval(
            "(()=>{const b=document.querySelector('[aria-label=\"新建对话\"]')"
            "||document.querySelector('.yb-new-chat-entry__item');"
            "if(!b)return 'NONE';b.click();return 'CLICK'})()"
        )
    except Exception:  # noqa: BLE001
        r = "ERR"
    if r != "CLICK":
        log("  元宝：没找到「新建对话」，沿用当前会话")
        return
    time.sleep(1.2)


# ---------------------------------------------------------------- 开关

_TOGGLE_JS = "(()=>!!document.querySelector('button[aria-label=\"AI 生图\"]'))()"


def _enable_image_mode(tab, log):
    """确保「AI 生图」开启。开启后开关从工具栏消失，换成芯片条。"""
    if not tab.eval(_TOGGLE_JS):
        return True
    r = tab.eval(
        "(()=>{const b=document.querySelector('button[aria-label=\"AI 生图\"]');"
        "if(!b)return 'NONE';b.click();return 'CLICK'})()"
    )
    if r == "NONE":
        return True
    for _ in range(12):
        time.sleep(0.8)
        if not tab.eval(_TOGGLE_JS):
            log("  元宝：已切到 AI 生图")
            return True
    log("  元宝：开关点了但界面没变，按已开启继续")
    return False


# ---------------------------------------------------------------- 输入/发送

def _fill(tab, text):
    tab.eval("(()=>{const e=document.querySelector('.ql-editor');e.focus();return 1})()")
    time.sleep(0.2)
    tab.send("Input.insertText", text=text)
    time.sleep(0.4)
    got = tab.eval("(()=>document.querySelector('.ql-editor').innerText.trim())()") or ""
    if not got:
        raise RuntimeError("元宝输入框写入失败")
    return got


def _send(tab, log):
    ok = tab.eval(
        "(()=>{const b=document.querySelector('[aria-label=\"发送\"]');"
        "if(!b)return 'NONE';b.click();return 'CLICK'})()"
    )
    if ok != "NONE":
        log("  元宝：已点发送")
        return
    tab.eval("(()=>{document.querySelector('.ql-editor').focus();return 1})()")
    for t in ("keyDown", "keyUp"):
        tab.send("Input.dispatchKeyEvent", type=t, key="Enter", code="Enter",
                 windowsVirtualKeyCode=13, nativeVirtualKeyCode=13)
    log("  元宝：发送键没找到，改用回车")


# ---------------------------------------------------------------- 取图

# 1) 卡片上的原图地址；2) 兜底：资源记录里带 text2img 且不是缩略图的
_IMGS_JS = r"""(()=>{
  const out=[];
  document.querySelectorAll('[data-origin-url]').forEach(e=>{
    const u=e.getAttribute('data-origin-url');
    if(u&&/^https?:/.test(u)) out.push(u);
  });
  if(!out.length){
    try{
      performance.getEntriesByType('resource').forEach(r=>{
        const u=r.name||'';
        if(/hunyuan-prod.*text2img/.test(u) && !/thumbnail|imageMogr2/.test(u) && !/\.(webp)/i.test(u)){
          out.push(u);
        }
      });
    }catch(e){}
  }
  return JSON.stringify([...new Set(out)]);
})()"""

_EXPAND_JS = r"""(()=>{
  let n=0;
  document.querySelectorAll('.hyc-card-box-process-list__content__header-wrapper').forEach(s=>{
    if(s.getAttribute('data-status')==='false'){ s.click(); n++; }
  });
  return n;
})()"""


def _imgs(tab):
    try:
        return json.loads(tab.eval(_IMGS_JS) or "[]")
    except Exception:  # noqa: BLE001
        return []


def _tail(tab):
    try:
        return tab.eval("(()=>document.body.innerText.replace(/\\r/g,'').slice(-900))()") or ""
    except Exception:  # noqa: BLE001
        return ""


def _busy(tab):
    t = _tail(tab)
    return bool(re.search(r"正在生成|生成中|绘制中|排队|%", t))


# ---------------------------------------------------------------- 生成

def generate(log=None, prompt=None, n=1, timeout=240):
    """生成 n 张原图，返回 URL 列表。"""
    log = log or _log_default
    n = max(1, min(int(n or 1), 4))
    tab, _created = _tab(log)
    try:
        _check_login(tab)
        _new_chat(tab, log)
        _enable_image_mode(tab, log)

        base = set(_imgs(tab))
        _fill(tab, prompt)
        _send(tab, log)

        t0 = time.time()
        expanded = False
        err_hit = ""
        while time.time() - t0 < timeout:
            time.sleep(_TICK)
            cur = _imgs(tab)
            fresh = [u for u in cur if u not in base]
            if not fresh and not expanded:
                try:
                    if tab.eval(_EXPAND_JS):
                        expanded = True
                        log("  元宝：展开了折叠的结果列表")
                        time.sleep(1.5)
                        continue
                except Exception:  # noqa: BLE001
                    pass
            if fresh:
                # 等数量稳定，避免只拿到 1/4
                stable = 0
                while stable < 2 and time.time() - t0 < timeout + 40:
                    time.sleep(1.5)
                    now = [u for u in _imgs(tab) if u not in base]
                    if len(now) > len(fresh):
                        fresh, stable = now, 0
                    else:
                        stable += 1
                log("  元宝：出图 %d 张（%.0fs）" % (len(fresh), time.time() - t0))
                return fresh[:n]
            txt = _tail(tab)
            for hint in _ERR_HINTS:
                if hint in txt:
                    err_hit = hint
                    break
            if err_hit:
                break
        raise RuntimeError("元宝生成超时/失败%s" % ("（%s）" % err_hit if err_hit else ""))
    finally:
        try:
            tab.close()
        except Exception:  # noqa: BLE001
            pass


def ready():
    """探测：端口是否在听、元宝是否开着、是否登录。"""
    out = {"cdp": False, "tab": False, "logged_in": False, "chrome": None}
    try:
        out["chrome"] = cdp.version().get("Browser")
        out["cdp"] = True
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
        return out
    try:
        cands = [t for t in cdp.targets() if _is_chat(t)]
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
        return out
    out["tab"] = bool(cands)
    for t in cands:
        try:
            tab = _open_tab(t["id"])
            ok, logged = _probe_login(tab)
            tab.close()
            if ok and logged:
                out["logged_in"] = True
                _save_tab_id(t["id"])
                break
        except Exception as e:  # noqa: BLE001
            out["error"] = str(e)
    return out


if __name__ == "__main__":
    print(json.dumps(ready(), ensure_ascii=False, indent=1))
