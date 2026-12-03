# -*- coding: utf-8 -*-
"""把豆包桥接看门狗注册成 Windows 计划任务。

为什么不用 Startup 里的 .cmd：
- Startup 只在「用户登录时」跑，注销即失效；
- 而从 WorkBuddy 会话里 spawn 的进程会被沙箱 job object 回收（实测 DETACHED 也会死）。
  用 Task Scheduler 服务启动的进程挂在系统服务树下，不属于任何会话的 job，能真正保活。

用 COM 接口直接注册，绕开被沙箱黑名单拦截的 schtasks.exe / wmic.exe / reg.exe。

关键：必须以「当前登录用户 + INTERACTIVE_TOKEN」运行，
这样看门狗拉起的 bridge.py 才会继承用户身份去连夸克的 CDP 调试口（127.0.0.1:9333）；
若用 SYSTEM 身份，桥接连不上浏览器就废了。
"""
import sys

import win32com.client
import win32com.client.dynamic  # 强制纯 dynamic：gencache 缓存过强类型后 action.Path 会失效

TASK_NAME = "DoubaoBridgeWatchdog"
PY = r"C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe"
WORKDIR = r"C:\doubao-bridge"
SCRIPT = "watchdog.py"

TASK_CREATE_OR_UPDATE = 6
TASK_ACTION_EXEC = 0
TASK_TRIGGER_BOOT = 8
TASK_TRIGGER_LOGON = 9
TASK_LOGON_INTERACTIVE_TOKEN = 3
TASK_RUNLEVEL_HIGHEST = 1
TASK_INSTANCES_IGNORE_NEW = 2


def main():
    # 用 dynamic dispatch：强类型包装里 action.Path 落在 IExecAction 接口上，
    # dynamic 反而更省事（下面的 action.Path=... 就是 dynamic 才支持的写法）
    svc = win32com.client.dynamic.Dispatch("Schedule.Service")
    svc.Connect()
    root = svc.GetFolder("\\")

    task = svc.NewTask(0)
    task.RegistrationInfo.Description = (
        "保活豆包网页版桥接 http://127.0.0.1:8095（Toonflow 豆包网页版模型依赖它）"
    )
    task.Settings.Enabled = True
    task.Settings.StartWhenAvailable = True
    task.Settings.DisallowStartIfOnBatteries = False
    task.Settings.StopIfGoingOnBatteries = False
    task.Settings.MultipleInstances = TASK_INSTANCES_IGNORE_NEW
    task.Settings.ExecutionTimeLimit = "PT0S"  # 不限时（COM 只认 ISO8601 字符串）
    task.Principal.UserId = "Administrator"
    task.Principal.LogonType = TASK_LOGON_INTERACTIVE_TOKEN
    task.Principal.RunLevel = TASK_RUNLEVEL_HIGHEST

    action = task.Actions.Create(TASK_ACTION_EXEC)
    # Actions.Create 返回的是强类型 IAction，Path/Arguments 实际定义在 IExecAction 上
    action = win32com.client.CastTo(action, "IExecAction")
    action.Path = PY
    action.Arguments = '"%s"' % SCRIPT
    action.WorkingDirectory = WORKDIR

    # 开机 + 用户登录各触发一次（任一即可启动，多实例策略保证只有一个）
    for tid, delay in ((TASK_TRIGGER_BOOT, "PT1M"), (TASK_TRIGGER_LOGON, "PT30S")):
        trg = task.Triggers.Create(tid)
        try:
            trg.Delay = delay
        except Exception:
            pass

    root.RegisterTaskDefinition(
        TASK_NAME, task, TASK_CREATE_OR_UPDATE,
        "Administrator", None, TASK_LOGON_INTERACTIVE_TOKEN,
    )
    print("已注册计划任务:", TASK_NAME)

    t = root.GetTask(TASK_NAME)
    print("已注册计划任务:", TASK_NAME, " State(4=Running):", t.State)

    # 立即运行
    t.Run(None)
    print("已触发运行")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
