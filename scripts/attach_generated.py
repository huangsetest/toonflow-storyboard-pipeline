#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把千问 CDP 生成的图挂进第3章画布节点。

用法：
    python attach_generated.py --map '<json映射>'   # label -> 时间戳
    python attach_generated.py --auto                # 按 shots_log + 页面时间戳自动匹配

流程：
  1. 从千问页面抓所有 aistudio-cdn 图，按 13 位时间戳排序
  2. 按生成顺序（时间戳递增）对应到资产/分镜节点顺序
  3. 下载到 assets/<nodeId>/image<uuid>.<ext>
  4. 写画布 JSON 的 data.outputs + 顶层 outputs
"""
import argparse
import json
import re
import time
import urllib.request
import uuid
from pathlib import Path

import cdp_qwen

CANVAS = Path(r"C:\Users\Administrator\Documents\盗墓往事\第3章分镜.json")


def gen_images():
    js = ("JSON.stringify([...new Set([...document.querySelectorAll('img')]"
          ".map(i=>i.src||'').filter(s=>s.indexOf('quark-aistudio-cdn')>=0)]))")
    raw = cdp_qwen.ev(js) or "[]"
    urls = json.loads(raw)

    def ts(u):
        m = re.search(r"(\d{13})", u)
        return int(m.group(1)) if m else 0
    return sorted(urls, key=ts)


def download(url, dest_dir):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    data = urllib.request.urlopen(req, timeout=120).read()
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        ext = "webp"
    elif data[:8] == b"\x89PNG\r\n\x1a\n":
        ext = "png"
    elif data[:2] == b"\xff\xd8":
        ext = "jpg"
    else:
        ext = "png"
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = "image%s.%s" % (uuid.uuid4().hex, ext)
    (dest_dir / name).write_bytes(data)
    return name, len(data)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=int, default=0, help="从第几张生成图开始（0=全部）")
    ap.add_argument("--prefix", default="资产", help="只处理该前缀的节点")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()

    urls = gen_images()
    print("千问生成图 %d 张" % len(urls))
    d = json.loads(CANVAS.read_text(encoding="utf-8"))
    nodes = [n for n in d["nodes"]
             if (n.get("data") or {}).get("label", "").startswith(a.prefix)]
    print("画布 %s 节点 %d 个" % (a.prefix, len(nodes)))

    # 只取未挂图的节点
    todo = [n for n in nodes if not (n.get("data", {}).get("outputs", {}).get("image", {})
                                     .get("value", {}).get("url"))]
    print("待挂图 %d 个" % len(todo))
    if a.dry:
        for n in todo[:10]:
            print("  ", (n.get("data") or {}).get("label"))
        return

    n_ok = min(len(todo), len(urls) - a.start)
    for i, node in enumerate(todo[:n_ok]):
        label = (node.get("data") or {}).get("label")
        url = urls[a.start + i]
        dest = CANVAS.parent / "assets" / node["id"]
        name, size = download(url, dest)
        rel = "assets/%s/%s" % (node["id"], name)
        mime = "image/webp" if name.endswith(".webp") else "image/png"
        node.setdefault("data", {}).setdefault("outputs", {})["image"] = {
            "dataType": "IMAGE", "value": {"url": rel, "mimeType": mime}}
        node["outputs"] = {"image": {"dataType": "IMAGE",
                                      "value": {"url": rel, "mimeType": mime}}}
        print("%-24s <- %s (%d bytes)" % (label, url.split("/")[-1][:30], size), flush=True)

    CANVAS.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    print("已保存画布，共挂 %d 张" % n_ok)


if __name__ == "__main__":
    main()
