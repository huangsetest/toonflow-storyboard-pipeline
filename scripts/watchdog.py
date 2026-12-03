# -*- coding: utf-8 -*-
"""豆包桥接看门狗 —— 确保 http://127.0.0.1:8095 一直活着。

问题背景：桥接是「一次性后台进程」，之前靠临时会话拉起，会话一收就死，
表现为 Toonflow 里选「豆包（网页版）」直接报 Connection refused。

做法：每 20 秒探一次 /health，探不到就用「完全分离的子进程」重启 bridge.py。
重启用 DETACHED_PROCESS + CREATE_NEW_PROCESS_GROUP，保证脱离当前会话存活。
"""
import os
import subprocess
import sys
import time
import urllib.request

PY = r"C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe"
BRIDGE = r"C:\doubao-bridge\bridge.py"
WORKDIR = r"C:\doubao-bridge"
LOG = r"C:\doubao-bridge\watchdog.log"
HEALTH = "http://127.0.0.1:8095/health"

DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
INTERVAL = 20


def log(msg):
    line = time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


def healthy():
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(HEALTH, timeout=6) as r:
            return b'"ok"' in r.read()
    except Exception:  # noqa: BLE001
        return False


def spawn_bridge():
    try:
        lf = open(os.path.join(WORKDIR, "bridge_watchdog_out.log"), "ab")
        subprocess.Popen(
            [PY, BRIDGE], cwd=WORKDIR, stdout=lf, stderr=lf,
            creationflags=DETACHED, close_fds=True,
        )
        log("已拉起 bridge.py")
        return True
    except Exception as e:  # noqa: BLE001
        log("拉起失败: %s" % e)
        return False


def main():
    log("看门狗启动 (pid=%d)" % os.getpid())
    fails = 0
    while True:
        try:
            if healthy():
                if fails:
                    log("恢复正常")
                fails = 0
            else:
                fails += 1
                log("探测失败 (%d)" % fails)
                # 连续两次失败再重启，避免抖动时反复拉起
                if fails >= 2:
                    if spawn_bridge():
                        fails = 0
                    time.sleep(15)
        except Exception as e:  # noqa: BLE001
            log("看门狗异常: %s" % e)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    main()
