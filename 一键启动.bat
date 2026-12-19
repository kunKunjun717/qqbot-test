@echo off
chcp 65001 >nul
cd /d "%~dp0"
title QQ 机器人一键启动
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-all.ps1"
set "CODE=%ERRORLEVEL%"
echo.
if not "%CODE%"=="0" (
  echo [x] 启动未完成（退出码 %CODE%），请查看上面的提示。
) else (
  echo [+] 启动完成。本窗口可以关闭；请不要关闭“QQ 机器人”日志窗口。
)
pause
exit /b %CODE%