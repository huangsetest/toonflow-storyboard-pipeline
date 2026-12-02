# -*- coding: utf-8 -*-
"""千问生图（create.qianwen.com）驱动模块

被 bridge.py 调用：generate_qwen(prompt, ratio) -> 原图直链
复用 bsk + 已登录千问的 Chrome 实例，不消耗 API，只消耗千问积分。
"""

import json
import re
import time

import qw_upload

QWEN_URL = "https://create.qianwen.com/r/ai-studio-pc/main/gen?tab=image"
QWEN_TIMEOUT = 200

_WIN_JS = (
    "(()=>{const m=document.body.innerText.match(/1K · \\d+:\\d+ · \\d+/);return m?m[0]:'NONE'})()"
)
_IMGS_JS = (
    "(()=>{const a=[...document.querySelectorAll('img')].filter(i=>i.naturalWidth>=400)"
    ".map(i=>(i.src||'')).filter(s=>s.indexOf('aistudio')>=0||s.indexOf('quark-aistudio')>=0);"
    "return JSON.stringify(a)})()"
)
_PAGE_JS = "(()=>document.body.innerText.slice(0,2500))()"
_BUSY_JS = (
    "(()=>{const t=document.body.innerText||'';"
    "return /\u6b63\u5728\u751f\u6210|AI\u52a0\u901f\u7ed8\u56fe/.test(t)"
    "||/\d{1,3}%/.test(t)?'BUSY':'IDLE'})()"
)

_SEEN = set()

_ERR_HINTS = [
    "积分不足", "积分已用完", "余额不足", "额度不足", "额度已用完",
    "生成失败", "内容不合规", "违规", "请稍后再试",
]


_ERR_SCAN_JS = (
    "(()=>{const t=document.body.innerText||'';"
    "const ks=" + json.dumps(_ERR_HINTS, ensure_ascii=False) + ";"
    "const hit=ks.filter(k=>t.indexOf(k)>=0);return hit.length?hit.join(','):'NONE'})()"
)


def _q(bsk, args, timeout=90):
    code, out = bsk(args, timeout=timeout)
    return code, out


def _set_prompt_js(text):
    payload = json.dumps(text, ensure_ascii=False)
    return (
        "(()=>{const t=document.querySelector('textarea');if(!t)return 'NO_TEXTAREA';"
        "const set=Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype,'value').set;"
        "set.call(t," + payload + ");"
        "t.dispatchEvent(new Event('input',{bubbles:true}));"
        "t.dispatchEvent(new Event('change',{bubbles:true}));"
        "return 'SET '+t.value.length})()"
    )


_MARK_GEN_JS = (
    "(()=>{document.querySelectorAll('browser-skill-overlay').forEach(e=>e.remove());"
    "const sp=[...document.querySelectorAll('span')]"
    ".find(e=>(e.textContent||'').trim()==='\u7acb\u5373\u751f\u6210');"
    "if(!sp)return 'NO_BTN';let b=sp;while(b&&!(b.className&&String(b.className).indexOf('zutton')>=0))"
    "{b=b.parentElement}if(!b)return 'NO_ZUTTON';return 'MARK'})()"
)

_CLICK_GEN_JS = (
    "(()=>{document.querySelectorAll('browser-skill-overlay').forEach(e=>e.remove());"
    "const sp=[...document.querySelectorAll('span')]"
    ".find(e=>(e.textContent||'').trim()==='\u7acb\u5373\u751f\u6210'&&e.children.length===0);"
    "if(!sp)return 'NO_BTN';"
    "const o={bubbles:true,cancelable:true,view:window,composed:true};"
    "for(const t of ['pointerdown','mousedown','pointerup','mouseup','click'])"
    "{sp.dispatchEvent(t.indexOf('pointer')===0?new PointerEvent(t,o):new MouseEvent(t,o))}"
    "return 'CLICKED'})()"
)

_UPLOADER_JS = (
    "(()=>{const up=[...document.querySelectorAll('*')]"
    ".filter(e=>(e.textContent||'').trim()==='\u4e0a\u4f20\u53c2\u8003\u5185\u5bb9').length;"
    "const inp=document.querySelector('input[type=file]');"
    "return JSON.stringify({uploadLabel:up,pending:inp?inp.files.length:-1})})()"
)


def upload_refs(sid, log, refs):
    """把参考图塞进页面上传框，返回成功张数。"""
    ok = 0
    for path in refs:
        try:
            r = qw_upload.upload(sid, path)
            log("  参考图上传 %s -> %s" % (path.rsplit('/', 1)[-1], r))
            if r.startswith("OK"):
                ok += 1
            time.sleep(1.5)
        except Exception as e:  # noqa: BLE001
            log("  参考图上传失败: %s" % e)
    return ok


def _mark(bsk, sid, evaluate, name, js):
    r = evaluate(sid, js)
    return r


def ensure_ratio(bsk, sid, evaluate, log, ratio="9:16"):
    """把分辨率/比例设置成 1K · ratio · 1。"""
    want = "1K · %s · 1" % ratio
    for _ in range(4):
        cur = evaluate(sid, _WIN_JS)
        cur = (cur or "").strip().strip('"')
        if want in cur:
            return True
        # 打开尺寸菜单
        evaluate(
            sid,
            "(()=>{const b=[...document.querySelectorAll('button')]"
            ".find(x=>/1K · \\d+:\\d+ · \\d+/.test((x.textContent||'')));"
            "if(!b)return 'NO_MENU';b.setAttribute('data-qw','sizebtn');return 'MARK'})()",
        )
        bsk(["click", "--selector", '[data-qw="sizebtn"]', "--session", sid], timeout=60)
        time.sleep(1)
        # 标记并真实点击比例项
        evaluate(
            sid,
            "(()=>{const it=[...document.querySelectorAll('[class*=\"ratioItem\"]')]"
            ".find(x=>(x.textContent||'').trim()==='" + ratio + "');"
            "if(!it)return 'NO_ITEM';it.setAttribute('data-qw','ratiobtn');return 'MARK'})()",
        )
        bsk(["click", "--selector", '[data-qw="ratiobtn"]', "--session", sid], timeout=60)
        time.sleep(1)
        # 关掉菜单
        evaluate(sid, "(()=>{document.body.click();return 'OK'})()")
        time.sleep(1)
        cur = evaluate(sid, _WIN_JS)
        cur = (cur or "").strip().strip('"')
        log("  比例检查 -> %s" % cur)
        if want in cur:
            return True
    return False


def generate_qwen(bsk, sid, evaluate, log, prompt, ratio="9:16", timeout=None, refs=None):
    """在当前 sid 会话里出一张图，返回原图 URL。"""
    timeout = timeout or QWEN_TIMEOUT
    log("  千问：%s" % prompt[:50])

    # 每次生成前刷新页面，避免上一张的结果区/弹层干扰按钮点击
    try:
        bsk(["navigate", QWEN_URL, "--session", sid], timeout=120)
        time.sleep(4)
    except Exception as e:  # noqa: BLE001
        log("  页面刷新失败: %s" % e)

    # 额度预检：积分/额度已用完就直接报错，别白等 200 秒
    _QUOTA = ("积分不足", "积分已用完", "余额不足", "额度不足", "额度已用完")
    try:
        pre = (evaluate(sid, _ERR_SCAN_JS) or "").strip().strip('"')
        if pre and "NONE" not in pre and any(k in pre for k in _QUOTA):
            raise RuntimeError("千问额度不足：%s" % pre)
    except RuntimeError:
        raise
    except Exception as e:  # noqa: BLE001
        log("  额度预检失败（忽略）: %s" % e)

    if refs:
        n_ok = upload_refs(sid, log, refs)
        if n_ok == 0:
            log("  警告：参考图全部上传失败，将按纯文生图继续")
        time.sleep(2)

    if refs:
        # 上传参考图后比例会变成「自适应」，此时强行改比例容易打断提交，沿用自适应
        cur = (evaluate(sid, _WIN_JS) or "").strip().strip('"')
        log("  比例（参考图模式）-> %s" % cur)
    else:
        ok = ensure_ratio(bsk, sid, evaluate, log, ratio)
        if not ok:
            log("  比例设置未生效，按当前比例继续")

    # 等历史图库加载稳定后再取基线（图库是懒加载，过早取会漏）
    baseline = set()
    stable = 0
    prev_n = -1
    for _ in range(12):
        raw = evaluate(sid, _IMGS_JS)
        try:
            m = re.search(r"\[[\s\S]*\]", raw or "")
            cur = set(json.loads(m.group(0))) if m else set()
        except Exception:  # noqa: BLE001
            cur = set()
        baseline |= cur
        if len(cur) == prev_n:
            stable += 1
        else:
            stable = 0
        prev_n = len(cur)
        if stable >= 2 and len(cur) > 0:
            break
        time.sleep(1.5)
    log("  基线图 %d 张" % len(baseline))

    t0_ms = int(time.time() * 1000)

    r = evaluate(sid, _set_prompt_js(prompt))
    if "SET" not in (r or ""):
        raise RuntimeError("千问输入框写入失败: %s" % r)
    time.sleep(1)
    clicked = False
    if "MARK" in (evaluate(sid, _MARK_GEN_JS) or ""):
        code, out = bsk(["click", "--selector", '[data-qw="gen"]', "--session", sid], timeout=60)
        clicked = "click ok" in (out or "")
    if not clicked:
        started = False
    for attempt in range(2):
        clicked = "CLICKED" in (evaluate(sid, _CLICK_GEN_JS) or "")
        if not clicked:
            raise RuntimeError("千问生成按钮点击失败")
        # 等页面出现任务迹象：进度文字或百分比
        for _ in range(6):
            time.sleep(3)
            if "BUSY" in (evaluate(sid, _BUSY_JS) or ""):
                started = True
                break
        if started:
            break
        log("  未检测到任务，重试点击(%d)" % (attempt + 1))
    if not started:
        log("  仍未检测到进度，按已提交处理")
    log("  已点击立即生成，等待出图…")

    deadline = time.time() + timeout
    tick = 0
    last_err = ""
    while time.time() < deadline:
        time.sleep(3)
        tick += 1
        raw = evaluate(sid, _IMGS_JS)
        try:
            m = re.search(r"\[[\s\S]*\]", raw or "")
            cands = json.loads(m.group(0)) if m else []
        except Exception:  # noqa: BLE001
            cands = []
        best = None
        for src in cands:
            if not isinstance(src, str) or src in baseline:
                continue
            url = src.split("&x-oss-process")[0]
            if "ai_image" not in url and "/d%2F" not in url and "%2Fraw" not in url:
                continue
            if url in _SEEN:
                continue
            if re.search(r"(^|%2F|/)(ref|ref\d+)[._-]", url.split("?")[0], re.I):
                continue  # 自己上传的参考图，不是生成结果
            m_ts = re.search(r"(?:%2F|/)(\d{13})-", url)
            if not m_ts:
                if best is None:
                    best = url
                continue
            ts = int(m_ts.group(1))
            if ts < t0_ms - 30000:
                continue  # 历史图，跳过
            if best is None or ts > best[0]:
                best = (ts, url)
        if best:
            url = best[1] if isinstance(best, tuple) else best
            _SEEN.add(url)
            return url
        if tick % 5 == 0:
            hit = (evaluate(sid, _ERR_SCAN_JS) or "").strip().strip('"')
            if hit and "NONE" not in hit:
                last_err = hit
                break
    raise RuntimeError("千问生成超时或失败%s" % ("（%s）" % last_err if last_err else ""))
