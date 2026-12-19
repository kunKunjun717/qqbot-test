@echo off
chcp 65001 >nul
cd /d "%~dp0"
title QQ 机器人
where python >nul 2>nul
if errorlevel 1 (
  echo 未找到 python 命令，请先安装 Python 3.12+ 并勾选 Add to PATH。
  pause
  exit /b 1
)
echo 正在启动 QQ 机器人，请保持本窗口开着；按 Ctrl+C 可停止。
python main.py
echo.
echo 机器人已退出。
pause
