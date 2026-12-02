#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_shots.py —— 批量跑分镜图，断点续跑

特点（都是踩坑换来的）：
  * 单镜 200 秒上限，超时自动 cancel 再继续，不会一条卡死整批
  * 失败的自动重试一轮
  * 日志累积到 shots_log.json；重开应用后 getGenerationStatus 会全部变 idle，
    所以「已成功」判定必须看日志里记录的 url，不能看节点状态
  * 每张跑完立刻落日志，进程被杀也不丢进度

用法：
    python run_shots.py --canvas 第1章分镜.json --prefix 分镜
    python run_shots.py --canvas 第1章分镜.json --only 分镜04 分镜11
    python run_shots.py --canvas 第1章分镜.json --prefix 分镜 --force   # 连已成功的也重跑
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

import tfctl

LOG = Path(os.environ.get("SHOTS_LOG") or (Path(__file__).resolve().parent / "shots_log.json"))


def load_log():
    if LOG.exists():
        return json.loads(LOG.read_text(encoding="utf-8"))
    return {}


def save_log(d):
    LOG.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--canvas", required=True)
    ap.add_argument("--dir", dest="directory")
    ap.add_argument("--prefix", default="分镜")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--timeout", type=int, default=200)
    ap.add_argument("--interval", type=int, default=6)
    ap.add_argument("--retry", type=int, default=1, help="失败重试轮数，0 = 不重试")
    ap.add_argument("--force", action="store_true", help="已成功的也重跑")
    a = ap.parse_args()

    m = tfctl.MCP(directory=a.directory, canvas=a.canvas)
    m.initialize()
    all_nodes = m.nodes()
    # 只挑图像节点：前缀「分镜」也会命中「分镜脚本·16镜」这类文本节点
    imgs = [n for n in all_nodes if "imageGenerationNode" in (n.get("type") or "")]
    if a.only:
        wanted = set(a.only)
        nodes = [n for n in imgs if n["label"] in wanted]
    else:
        nodes = [n for n in imgs if n["label"].startswith(a.prefix)]
    nodes.sort(key=lambda n: n["label"])
    if not nodes:
        sys.exit("没有匹配的节点")

    log = load_log()
    todo = []
    for n in nodes:
        rec = log.get(n["label"]) or {}
        if rec.get("url") and not a.force:
            print("跳过（已成功）: %s" % n["label"])
            continue
        todo.append(n)
    print("待生成 %d / %d，日志 %s" % (len(todo), len(nodes), LOG))

    failed = []

    def run(n):
        t0 = time.time()
        st, url, err = m.generate(n["id"], timeout=a.timeout, interval=a.interval)
        log[n["label"]] = {"status": st, "url": url, "error": err,
                           "sec": int(time.time() - t0),
                           "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        save_log(log)
        print("%-22s %-9s %3ds %s" % (n["label"], st, time.time() - t0,
                                      (url or err or "")[-60:]), flush=True)
        if st != "succeeded" or not url:
            failed.append(n)

    for n in todo:
        run(n)
        time.sleep(2)

    for r in range(a.retry):
        if not failed:
            break
        batch, failed = failed, []
        print("---- 重试第 %d 轮：%d 张 ----" % (r + 1, len(batch)))
        for n in batch:
            run(n)
            time.sleep(2)

    ok = sum(1 for v in log.values() if v.get("url"))
    print("\n完成：有图 %d 张；仍失败 %s" % (ok, [n["label"] for n in failed] or "无"))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
