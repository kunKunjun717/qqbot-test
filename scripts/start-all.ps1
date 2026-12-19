<#
    QQ 机器人一键启动（重写版）
    用法：双击工作区根目录的“一键启动.bat”，或在工作区执行：
      powershell -ExecutionPolicy Bypass -File scripts\start-all.ps1
    流程：
      1. 若 OneBot（127.0.0.1:3001）未监听，确保 SnowCat（WebUI 6099）已启动；
      2. 打开 WebUI 等待主人扫码登录机器人小号，直到 OneBot 端口就绪；
      3. 若机器人未运行，则通过“启动机器人.bat”启动它。
    注意：SnowCat 启动时会关闭本机所有 QQ 窗口，这是注入 OneBot 所必需的。
#>
param(
    [string]$BotRoot = '',
    [string]$NapCatRoot = '',
    [int]$LoginTimeoutSeconds = 300,
    [switch]$NoOpenBrowser
)

$ErrorActionPreference = 'Stop'
if (-not $BotRoot) { $BotRoot = Split-Path -Parent $PSScriptRoot }
if (-not $NapCatRoot) { $NapCatRoot = Join-Path (Split-Path -Parent $BotRoot) 'qqlink_napcat' }

function Write-Step([string]$m) { Write-Host "[*] $m" -ForegroundColor Cyan }
function Write-Ok([string]$m)   { Write-Host "[+] $m" -ForegroundColor Green }
function Write-Warn2([string]$m){ Write-Host "[!] $m" -ForegroundColor Yellow }
function Write-Err2([string]$m) { Write-Host "[x] $m" -ForegroundColor Red }

function Test-TcpPort {
    param([string]$TargetHost = '127.0.0.1', [int]$Port, [int]$TimeoutMs = 800)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $ar = $client.BeginConnect($TargetHost, $Port, $null, $null)
        if (-not $ar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)) { return $false }
        $client.EndConnect($ar)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Get-BotProcesses {
    @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and ($_.CommandLine -match '(^|[\s"])main\.py([\s"]|$)' -or $_.CommandLine -match 'qqbot\.worker') })
}

function Get-WebUiUrl {
    $url = 'http://127.0.0.1:6099/webui/'
    $cfg = Join-Path $NapCatRoot 'config\webui.json'
    if (Test-Path -LiteralPath $cfg) {
        try {
            $token = (Get-Content -LiteralPath $cfg -Raw -Encoding UTF8 | ConvertFrom-Json).token
            if ($token) { return $url + '?token=' + $token }
        } catch { }
    }
    return $url
}

Write-Host ''
Write-Host '=== QQ 机器人一键启动 ===' -ForegroundColor Cyan
Write-Host "工作区：$BotRoot"
Write-Host "SnowCat：$NapCatRoot"

$onebotUp = Test-TcpPort -Port 3001

if (-not $onebotUp) {
    if (-not (Test-TcpPort -Port 6099)) {
        $launcher = Join-Path $NapCatRoot 'snowcat-run.ps1'
        if (-not (Test-Path -LiteralPath $launcher)) {
            Write-Err2 "找不到 SnowCat 启动脚本：$launcher"
            exit 1
        }
        Write-Warn2 'SnowCat 未运行，即将启动（会先关闭本机所有 QQ 窗口）。'
        try {
            & $launcher -NoBrowser
        } catch {
            Write-Err2 "启动 SnowCat 失败：$($_.Exception.Message)"
            exit 1
        }
        $deadline = (Get-Date).AddSeconds(30)
        while ((Get-Date) -lt $deadline -and -not (Test-TcpPort -Port 6099)) { Start-Sleep -Milliseconds 500 }
        if (-not (Test-TcpPort -Port 6099)) {
            Write-Err2 'SnowCat WebUI（6099）未能就绪，请查看上面 SnowCat 的日志。'
            exit 1
        }
    } else {
        Write-Ok 'SnowCat 已在运行（WebUI 6099）。'
    }

    $webuiUrl = Get-WebUiUrl
    Write-Step '请用手机 QQ 扫码登录机器人小号（QQ 窗口或浏览器里的 SnowCat WebUI）。'
    Write-Host "    WebUI：$webuiUrl" -ForegroundColor DarkGray
    if (-not $NoOpenBrowser) {
        try { Start-Process $webuiUrl | Out-Null } catch { }
    }
    Write-Step "等待 OneBot（127.0.0.1:3001）就绪，最多 $LoginTimeoutSeconds 秒..."
    $deadline = (Get-Date).AddSeconds($LoginTimeoutSeconds)
    while ((Get-Date) -lt $deadline -and -not (Test-TcpPort -Port 3001)) { Start-Sleep -Seconds 1 }
    $onebotUp = Test-TcpPort -Port 3001
    if (-not $onebotUp) {
        Write-Err2 '等待登录超时：OneBot（3001）未监听。'
        Write-Host "    请打开 $webuiUrl 扫码登录机器人小号后，重新运行一键启动。"
        Write-Host "    若已登录仍没有 3001 端口，请检查 ${NapCatRoot}\config\onebot11_<QQ号>.json 中的 websocketServers。"
        exit 1
    }
}
Write-Ok 'OneBot（127.0.0.1:3001）已监听。'

$botProcs = Get-BotProcesses
if ($botProcs.Count -gt 0) {
    Write-Ok "机器人已在运行（PID $(($botProcs | ForEach-Object { $_.ProcessId }) -join ', ')），无需重复启动。"
} else {
    Write-Step '启动机器人...'
    $bat = Join-Path $BotRoot '启动机器人.bat'
    if (Test-Path -LiteralPath $bat) {
        Start-Process -FilePath 'cmd.exe' -ArgumentList @('/c', ('"' + $bat + '"')) -WorkingDirectory $BotRoot | Out-Null
    } else {
        Start-Process -FilePath 'python.exe' -ArgumentList 'main.py' -WorkingDirectory $BotRoot | Out-Null
    }
    Start-Sleep -Seconds 5
    $botProcs = Get-BotProcesses
    if ($botProcs.Count -eq 0) {
        Write-Err2 '机器人未能启动，请查看新打开的“QQ 机器人”窗口中的错误信息。'
        exit 1
    }
    Write-Ok "机器人已启动（PID $(($botProcs | ForEach-Object { $_.ProcessId }) -join ', ')）。"
}

Write-Host ''
Write-Ok '全部就绪：SnowCat（6099）+ OneBot（3001）+ 机器人。'
Write-Host '    请不要关闭“QQ 机器人”日志窗口；本窗口可以关闭。' -ForegroundColor Gray
exit 0