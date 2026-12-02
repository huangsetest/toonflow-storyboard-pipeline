#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wire_refs.py —— 给分镜节点的提示词写上「@参考资产」，并锁定参考图编号

为什么必须做两步：
  1. 提示词里的 `{{ref 1}}`、`{{ref 2}}` 是 Toonflow 的参考图占位符（界面上显示成「参考 1」chip），
     它告诉模型「第几张图是谁」——只连线不写编号，模型不知道谁是谁。
  2. `referenceOrder.in` 决定「第几张」到底对应哪条连线；不写就按连线创建顺序排，
     于是场景图常常抢到 ref 1，人物变成 ref 2，出图人物就跑偏。

⚠️ 顺序很重要：先退出 Toonflow 应用 → 运行本脚本改画布 JSON → 再启动应用。
   应用运行时它会用自己的内存状态覆盖文件。

用法：
    python wire_refs.py plan.json            # 写入
    python wire_refs.py plan.json --check    # 只检查，不写
"""
import argparse
import json
import re
import shutil
import sys
import time
import urllib.parse
import uuid
from pathlib import Path


def enc(src_id, handle="image"):
    """referenceOrder 里存的是 URL-encoded 的 JSON [nodeId, handle]。"""
    return urllib.parse.quote(json.dumps([src_id, handle], separators=(",", ":")),
                              safe="-_.!~*'()")


def dec(value):
    return json.loads(urllib.parse.unquote(value))


def build_block(pairs):
    """pairs: [(role, detail), ...] → 【参考图使用规则】...</n【镜头】"""
    parts = ["{{ref %d}}＝%s：%s" % (i, role, detail) for i, (role, detail) in enumerate(pairs, 1)]
    return (
        "【参考图使用规则】" + "；".join(parts)
        + "。参考图只用于锁定人物形象与场景特征，构图、机位、景别、动作按下面的镜头描述重新安排，"
          "不要把参考图原样拼贴或直接复制构图。\n【镜头】"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("plan")
    ap.add_argument("--canvas", help="覆盖 plan 里的画布名")
    ap.add_argument("--dir", dest="directory", help="覆盖 plan 里的项目目录")
    ap.add_argument("--check", action="store_true", help="只检查不写入")
    a = ap.parse_args()

    plan = json.load(open(a.plan, encoding="utf-8"))
    directory = Path(a.directory or plan["directory"])
    canvas_name = a.canvas or plan["canvas"]
    path = directory / canvas_name
    if not path.exists():
        sys.exit("画布文件不存在: %s" % path)

    d = json.loads(path.read_text(encoding="utf-8"))
    nodes = d["nodes"]
    byid = {n["id"]: n for n in nodes}
    label_of = {n["id"]: (n.get("data") or {}).get("label", "") for n in nodes}
    id_of = {v: k for k, v in label_of.items()}

    meta = {}
    for spec in plan.get("nodes", []):
        meta[spec["label"]] = (spec.get("role") or spec["label"], spec.get("detail") or "")

    links = []
    for link in plan.get("links", []):
        target = link.get("from") or link.get("target")
        sources = link.get("to") or link.get("sources") or []
        if isinstance(sources, str):
            sources = [sources]
        links.append((target, sources))

    # ---------------- 检查模式 ----------------
    if a.check:
        bad = 0
        for target, sources in links:
            tid = id_of.get(target)
            if not tid:
                print("%-22s 节点不存在" % target)
                bad += 1
                continue
            p = (byid[tid].get("data") or {}).get("prompt", "")
            ro = ((byid[tid].get("data") or {}).get("referenceOrder") or {}).get("in") or []
            order = [label_of[dec(x)[0]] for x in ro]
            refs = sorted({int(x) for x in re.findall(r"\{\{ref (\d+)\}\}", p)})
            ok = p.startswith("【参考图使用规则】") and len(refs) == len(sources) == len(order)
            if not ok:
                bad += 1
            print("%-22s %s refs=%s order=%s" % (target, "OK " if ok else "CHECK",
                                                 refs, " | ".join(order)))
        print("\n异常 %d 条" % bad)
        return 0 if not bad else 1

    # ---------------- 写入模式 ----------------
    backup = path.with_suffix(path.suffix + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
    shutil.copy(path, backup)
    print("已备份 -> %s" % backup.name)

    tpl = None
    for e in d.get("edges", []):
        if e.get("sourceHandle") == "image":
            tpl = e
            break
    if tpl is None and d.get("edges"):
        tpl = d["edges"][0]

    added = []

    def find_edge(target, source):
        for e in d.get("edges", []):
            if e.get("target") == target and e.get("source") == source:
                return e
        return None

    def add_edge(target, source):
        tn = byid[target]["position"]
        sn = byid[source]["position"]
        if tpl:
            e = dict(tpl)
        else:  # 画布上一条连线都没有时，造一条最小可用的
            e = {"type": "smoothstep", "data": {}, "label": "", "updatable": True,
                 "selectable": True, "focusable": True, "interactionWidth": 20,
                 "animated": False, "sourceHandle": "image", "targetHandle": "in"}
        e["id"] = str(uuid.uuid4())
        e["source"], e["target"] = source, target
        e["sourceX"], e["sourceY"] = sn["x"] + 380, sn["y"] + 160
        e["targetX"], e["targetY"] = tn["x"], tn["y"] + 160
        d.setdefault("edges", []).append(e)
        return e

    for target, sources in links:
        tid = id_of.get(target)
        if not tid:
            print("  跳过（节点不存在）: %s" % target)
            continue
        node = byid[tid]
        data = node.setdefault("data", {})

        for src in sources:
            sid = id_of.get(src)
            if not sid:
                print("  跳过资产不存在: %s" % src)
                continue
            if not find_edge(tid, sid):
                add_edge(tid, sid)
                added.append("%s <- %s" % (target, src))

        pairs = [meta.get(s, (s, "")) for s in sources if s in id_of]
        old = (data.get("prompt") or "").strip()
        if "【参考图使用规则】" in old:
            old = old.split("【镜头】", 1)[-1].strip()
        new = build_block(pairs) + old
        data["prompt"] = new
        data["promptModel"] = [[{"type": "Write", "text": new}]]
        data["referenceOrder"] = {"in": [enc(id_of[s]) for s in sources if s in id_of]}

    # 让 edges 数组顺序与期望的参考顺序一致（兜底，部分版本按数组顺序编号）
    want = {t: list(srcs) for t, srcs in links}
    first_seen = {}
    for i, e in enumerate(d.get("edges", [])):
        first_seen.setdefault(e.get("target"), i)

    def sort_key(e):
        t = e.get("target")
        rank = 99
        order = want.get(label_of.get(t, ""))
        if order:
            s = label_of.get(e.get("source"))
            if s in order:
                rank = order.index(s)
        return (first_seen.get(t, 0), rank)

    d["edges"] = sorted(d.get("edges", []), key=sort_key)

    path.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n".join(added) or "无新增连线")
    print("nodes = %d, edges = %d" % (len(nodes), len(d["edges"])))
    print("\n现在启动 Toonflow，节点提示词里就会出现「参考 1 / 参考 2」chip。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
