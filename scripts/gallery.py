#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gallery.py —— 把分镜图和它的「参考资产」排成一页，方便逐张验收

用法：
    python gallery.py --canvas 第1章分镜.json [--dir 项目目录] [--log shots_log.json]
                      [--out 分镜总览.html] [--title "第1章 离家"]
"""
import argparse
import json
import os
import urllib.parse
from pathlib import Path

CSS = """
:root{color-scheme:dark}
body{margin:0;padding:28px;background:#0f1115;color:#e8eaf0;
     font-family:"PingFang SC","Microsoft YaHei",system-ui,sans-serif}
h1{font-size:20px;margin:0 0 6px}
p.sub{color:#8b93a7;font-size:13px;margin:0 0 22px}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:16px}
figure{margin:0;background:#171a21;border:1px solid #232833;border-radius:10px;overflow:hidden}
figure img{width:100%;display:block;aspect-ratio:9/16;object-fit:cover;background:#0b0d11}
figcaption{padding:8px 10px 10px;font-size:12px;color:#c8cfdd;line-height:1.7}
figcaption b{display:block;font-size:13px;color:#fff;margin-bottom:4px}
.tag{display:inline-block;margin:2px 4px 0 0;padding:1px 6px;border-radius:4px;
     background:#243043;color:#9dc0ff;font-size:11px}
@media(max-width:1100px){.grid{grid-template-columns:repeat(3,1fr)}}
@media(max-width:760px){.grid{grid-template-columns:repeat(2,1fr)}}
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--canvas", required=True)
    ap.add_argument("--dir", dest="directory")
    ap.add_argument("--log", default=str(Path(__file__).resolve().parent / "shots_log.json"))
    ap.add_argument("--out", default="分镜总览.html")
    ap.add_argument("--title", default="分镜总览")
    a = ap.parse_args()

    directory = Path(a.directory or ".")
    canvas = json.loads((directory / a.canvas).read_text(encoding="utf-8"))
    log = json.loads(Path(a.log).read_text(encoding="utf-8")) if os.path.exists(a.log) else {}

    label_of = {n["id"]: (n.get("data") or {}).get("label", "") for n in canvas["nodes"]}
    refs = {}
    for n in canvas["nodes"]:
        data = n.get("data") or {}
        ro = (data.get("referenceOrder") or {}).get("in") or []
        if ro:
            names = []
            for x in ro:
                try:
                    names.append(label_of[json.loads(urllib.parse.unquote(x))[0]])
                except Exception:  # noqa: BLE001
                    pass
            refs[data.get("label", "")] = names

    cards = []
    for label in sorted(refs or log, key=lambda s: s):
        rec = log.get(label) or {}
        url = rec.get("url")
        if not url:
            continue
        tags = "".join('<span class="tag">%s</span>' % r for r in refs.get(label, []))
        cards.append('<figure><img src="%s" loading="lazy">'
                     '<figcaption><b>%s</b>%s</figcaption></figure>' % (url, label, tags))

    html = ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<title>%s</title><style>%s</style></head><body>'
            '<h1>%s</h1><p class="sub">每格下方是这一镜提示词里 @ 的参考资产。共 %d 张。</p>'
            '<div class="grid">%s</div></body></html>'
            % (a.title, CSS, a.title, len(cards), "\n".join(cards)))

    out = directory / a.out
    out.write_text(html, encoding="utf-8")
    print(out, "|", len(cards), "张")


if __name__ == "__main__":
    main()
