#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_canvas.py —— 在 Toonflow 画布上批量建节点、写提示词、设模型、连线

输入一份 plan.json（结构见 references/plan.example.json）：
{
  "directory": "D:\\\\projects\\\\my-novel",     // Toonflow 项目目录
  "canvas":    "第1章分镜.json",                 // 画布文件名
  "nodes": [
    {"label": "资产01 项云峰·现在", "type": "remote-imageGenerationNode",
     "x": 0, "y": 0, "prompt": "...长提示词...",
     "provider": "qianwen", "model": "qianwen-image", "size": "2K", "ratio": "9:16",
     "role": "人物·项云峰（现在，32岁）", "detail": "脸型、寸头、旧黑夹克必须与参考图一致"}
  ],
  "links": [{"from": "分镜01 出狱", "to": ["资产01 项云峰·现在"]}]
}

用法：
    python build_canvas.py plan.json              # 建节点 + 提示词 + 模型 + 连线
    python build_canvas.py plan.json --skip-existing
    python build_canvas.py plan.json --canvas 第2章.json
"""
import argparse
import json
import sys
import time

import tfctl


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("plan")
    ap.add_argument("--canvas", help="覆盖 plan 里的画布名")
    ap.add_argument("--dir", dest="directory", help="覆盖 plan 里的项目目录")
    ap.add_argument("--skip-existing", action="store_true", help="已存在的节点只补配置，不重建")
    a = ap.parse_args()

    plan = json.load(open(a.plan, encoding="utf-8"))
    directory = a.directory or plan["directory"]
    canvas = a.canvas or plan["canvas"]

    m = tfctl.MCP(directory=directory, canvas=canvas)
    m.initialize()
    print("目标: %s / %s" % (directory, canvas))

    existing = m.labels()
    made, updated = [], []

    for spec in plan.get("nodes", []):
        label = spec["label"]
        if label in existing:
            nid = existing[label]
            if not a.skip_existing:
                print("  已存在，跳过: %s" % label)
            updated.append(label)
        else:
            r = m.call("addNode", {
                "type": spec.get("type", "remote-imageGenerationNode"),
                "position": {"x": spec.get("x", 0), "y": spec.get("y", 0)},
                "label": label,
            })
            nid = (r.get("nodeId") or (r.get("node") or {}).get("id"))
            if not nid:
                print("  建节点失败: %s -> %s" % (label, json.dumps(r, ensure_ascii=False)[:200]))
                continue
            made.append(label)
            time.sleep(0.3)

        if spec.get("prompt"):
            m.set_prompt(nid, spec["prompt"])
        if spec.get("provider") and spec.get("model"):
            m.tool(nid, "node:setConfig", {
                "providerId": spec["provider"], "modelId": spec["model"],
                "size": spec.get("size", "2K"), "ratio": spec.get("ratio", "9:16"),
            })

    print("新建 %d，已存在 %d" % (len(made), len(updated)))

    # ---- 连线 ----
    ids = m.labels()
    conns = []
    for link in plan.get("links", []):
        target = link.get("from") or link.get("target")
        sources = link.get("to") or link.get("sources") or []
        if isinstance(sources, str):
            sources = [sources]
        for src in sources:
            if target not in ids or src not in ids:
                print("  连线跳过（节点不存在）: %s <- %s" % (target, src))
                continue
            conns.append({"source": ids[src], "sourceHandle": "image",
                          "target": ids[target], "targetHandle": "in"})
    for i in range(0, len(conns), 32):
        r = m.call("connectNodes", {"connections": conns[i:i + 32]})
        print("  连线批次 %d: %s" % (i // 32 + 1, json.dumps(r, ensure_ascii=False)[:160]))
    print("连线共 %d 条" % len(conns))
    print("\n下一步：python wire_refs.py %s   # 写 {{ref N}} 与 referenceOrder" % a.plan)


if __name__ == "__main__":
    sys.exit(main())
