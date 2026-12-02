@echo off
rem 启动网页生图桥接（豆包 + 千问两条通道共用一个服务）
rem 首次使用先设置 BSK_INSTANCE 为 `bsk browsers` 里已登录的 Chrome 实例 ID
cd /d %~dp0

if "%BSK_INSTANCE%"=="" (
  echo [!] 未设置 BSK_INSTANCE，请先运行: bsk browsers
  echo     然后 set BSK_INSTANCE=xxxxxxxx
  exit /b 1
)

set BSK_AUTO_START=0
python bridge.py
