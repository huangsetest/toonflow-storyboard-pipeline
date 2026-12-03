# -*- coding: utf-8 -*-
"""把本地图片通过分块 base64 注入页面，赋值给 input[type=file]。

用法: python qw_upload.py <session> <图片路径> [缩放到最长边]
"""
import base64
import io
import os
import subprocess
import sys

# PIL 只在真正缩放时才需要；桥接的千问通道已改走 CDP，不依赖它。
# 所以这里惰性导入，避免没装 Pillow 时整个桥接启动失败。
try:  # noqa: SIM105
    from PIL import Image
except Exception:  # noqa: BLE001
    Image = None

BSK = ["bsk", "evaluate"]
CHUNK = 24000
ENV = dict(os.environ, BSK_AUTO_START="0")


def ev(session, script):
    p = subprocess.run(BSK + ["--session", session, script], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=ENV, timeout=120)
    out = (p.stdout or "") + (p.stderr or "")
    lines = [l for l in out.splitlines() if "new bsk version" not in l and l.strip()]
    return lines[-1] if lines else ""


def prep(path, max_side=768):
    """返回 (bytes, mime, filename)。有 PIL 就缩放压缩，没有就读原图直传。"""
    if Image is not None:
        im = Image.open(path).convert("RGB")
        w, h = im.size
        scale = min(1.0, max_side / max(w, h))
        if scale < 1.0:
            im = im.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85, optimize=True)
        return buf.getvalue(), "image/jpeg", "ref.jpg"

    with open(path, "rb") as f:
        data = f.read()
    ext = os.path.splitext(path)[1].lower()
    mime = {".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg"}.get(ext, "image/png")
    return data, mime, "ref" + (ext or ".png")


def upload(session, path, max_side=768):
    data, mime, name = prep(path, max_side)
    b64 = base64.b64encode(data).decode()
    ev(session, "(()=>{window.__qb='';return 'INIT'})()")
    for i in range(0, len(b64), CHUNK):
        part = b64[i:i + CHUNK]
        r = ev(session, '(()=>{window.__qb+="%s";return window.__qb.length})()' % part)
        if "INIT" in r or not r:
            raise RuntimeError("分块注入失败: %s" % r)
    js = (
        "(()=>{const b=atob(window.__qb);const a=new Uint8Array(b.length);"
        "for(let i=0;i<b.length;i++)a[i]=b.charCodeAt(i);"
        "const f=new File([a],'%s',{type:'%s'});"
        "const dt=new DataTransfer();dt.items.add(f);"
        "const inp=document.querySelector('input[type=file]');"
        "if(!inp)return 'NO_INPUT';"
        "inp.files=dt.files;"
        "inp.dispatchEvent(new Event('change',{bubbles:true}));"
        "return 'OK '+f.size})()" % (name, mime)
    )
    return ev(session, js)


if __name__ == "__main__":
    s = sys.argv[1]
    f = sys.argv[2]
    ms = int(sys.argv[3]) if len(sys.argv) > 3 else 768
    print(upload(s, f, ms))
