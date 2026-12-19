# 可选：配置开机/登录自启动（NFR-02 / NFR-09 的 auto_start 可选项）。
# 默认不安装。执行本脚本会在当前用户登录时用 pythonw 后台启动 main.py。
# 用法（在 D:\qqlink 下，可按需调整参数）：
#   powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1 -Remove
param(
    [string]$WorkDir = (Split-Path -Parent $PSScriptRoot),
    [string]$TaskName = "QQBot",
    [switch]$Remove
)

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "已移除计划任务：$TaskName"
    exit 0
}

$pythonw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $pythonw) {
    Write-Error "找不到 pythonw.exe，请先安装 Python 并加入 PATH。"
    exit 1
}

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "main.py" -WorkingDirectory $WorkDir
$trigger = New-ScheduledTaskTrigger -AtLogOn
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Force | Out-Null
Write-Host "已创建登录自启动任务：$TaskName"
Write-Host "可在 config.local.toml 中把 [startup] auto_start 设为 true 作为部署记录。"
