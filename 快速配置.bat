@echo off
chcp 65001 >nul
cd /d "%~dp0"
title QQ 机器人 - 快速配置
where python >nul 2>nul
if errorlevel 1 (
  echo 未找到 python 命令，请先安装 Python 3.12+ 并勾选 Add to PATH。
  pause
  exit /b 1
)
echo 正在启动本地配置页面，浏览器会自动打开……
echo 请保持本窗口开着；按 Ctrl+C 可关闭配置页面。
python main.py --configure
echo.
echo 配置页面已关闭。
pause
