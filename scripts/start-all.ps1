<#
    QQ 机器人一键启动：确保 SnowCat / OneBot 就绪并登录机器人小号，再启动机器人。
    用法：双击工作区根目录的“一键启动.bat”，或在工作区执行：
      powershell -ExecutionPolicy Bypass -File scripts\start-all.ps1
    说明：SnowCat 未运行时，启动它会关闭当前所有 QQ 窗口（注入 OneBot 所需）。
#>
param(
    [string]$BotRoot = '',
    [string]$NapCatRoot = '',
    [int]$LoginTimeoutSeconds = 240,
    [int]$WaitOneBotSeconds = 45,
    [int]$WaitBotSeconds = 25,
    [switch]$NoOpenBrowser
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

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

function Get-BotWorkerProcesses {
    @(Get-BotProcesses | Where-Object { $_.CommandLine -match 'qqbot\.worker' })
}

function Test-BotConnected {
    $workerIds = @(Get-BotWorkerProcesses | ForEach-Object { $_.ProcessId })
    if ($workerIds.Count -eq 0) { return $false }
    try {
        $conns = @(Get-NetTCPConnection -State Established -RemotePort 3001 -ErrorAction SilentlyContinue)
        foreach ($c in $conns) {
            if ($workerIds -contains $c.OwningProcess) { return $true }
        }
    } catch { }
    return $false
}

function Get-WebUiStatusCode {
    try {
        $r = Invoke-WebRequest -Uri 'http://127.0.0.1:6099/webui/' -UseBasicParsing -TimeoutSec 2
        return [int]$r.StatusCode
    } catch {
        try {
            if ($_.Exception.Response) { return [int]$_.Exception.Response.StatusCode }
        } catch { }
        return 0
    }
}

function Get-WebUiToken {
    $cfg = Join-Path $NapCatRoot 'config\webui.json'
    if (-not (Test-Path -LiteralPath $cfg)) { return '' }
    try {
        $json = Get-Content -LiteralPath $cfg -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($json.token) { return [string]$json.token }
    } catch { }
    return ''
}

function Get-WebUiCredential([string]$Token) {
    if (-not $Token) { return '' }
    try {
        $sha = [System.Security.Cryptography.SHA256]::Create()
        try {
            $bytes = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($Token + '.napcat'))
        } finally {
            $sha.Dispose()
        }
        $hash = -join ($bytes | ForEach-Object { $_.ToString('x2') })
        $resp = Invoke-RestMethod -Uri 'http://127.0.0.1:6099/api/auth/login' -Method Post `
            -ContentType 'application/json' -Body (@{ hash = $hash } | ConvertTo-Json) -TimeoutSec 5
        if ($resp.code -eq 0 -and $resp.data -and $resp.data.Credential) {
            return [string]$resp.data.Credential
        }
    } catch { }
    return ''
}

function Get-QQLoginStatus([string]$Credential) {
    $hdr = @{ Authorization = "Bearer $Credential" }
    $resp = Invoke-RestMethod -Uri 'http://127.0.0.1:6099/api/QQLogin/CheckLoginStatus' -Method Post `
        -Headers $hdr -ContentType 'application/json' -Body '{}' -TimeoutSec 5
    return $resp.data
}

function Show-LoginQr([string]$Url) {
    Write-Host "    二维码链接：$Url"
    $py = Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($py) {
        $img = Join-Path $env:TEMP 'qqlink_login_qr.png'
        $code = "import qrcode,sys`nimg=qrcode.make(sys.argv[1])`nimg.save(sys.argv[2])"
        try {
            & $py.Source -c $code $Url $img 2>$null | Out-Null
            if (Test-Path -LiteralPath $img) {
                Start-Process -FilePath $img | Out-Null
                Write-Host '    已打开二维码图片，请用手机 QQ 扫码。' -ForegroundColor Yellow
                return $true
            }
        } catch { }
    }
    return $false
}

function Get-ConfiguredBotQq {
    $cfg = Join-Path $BotRoot 'config.local.toml'
    if (-not (Test-Path -LiteralPath $cfg)) { return '' }
    $inBot = $false
    try {
        foreach ($line in Get-Content -LiteralPath $cfg -Encoding UTF8) {
            if ($line -match '^\s*\[(.+?)\]\s*$') {
                $inBot = ($Matches[1].Trim() -eq 'bot')
                continue
            }
            if ($inBot -and $line -match '^\s*qq\s*=\s*(\d+)') { return $Matches[1] }
        }
    } catch { }
    return ''
}

$botQq = Get-ConfiguredBotQq
$botLabel = if ($botQq) { "机器人小号 $botQq" } else { '机器人小号' }

Write-Host ''
Write-Host '=== QQ 机器人一键启动 ===' -ForegroundColor Cyan
Write-Host "工作区：$BotRoot"
Write-Host "SnowCat：$NapCatRoot"

# ── 1. 确保 SnowCat（WebUI 6099）已运行 ──────────────────────────────
$webuiUp = (Get-WebUiStatusCode) -eq 200
if (-not $webuiUp) {
    # 可能正在启动，稍等再判断一次
    Start-Sleep -Seconds 2
    $webuiUp = (Get-WebUiStatusCode) -eq 200
}

if (-not $webuiUp) {
    $launcher = Join-Path $NapCatRoot 'snowcat-run.ps1'
    if (-not (Test-Path -LiteralPath $launcher)) {
        Write-Err2 "找不到 SnowCat 启动脚本：$launcher"
        Write-Host '    请确认 D:\qqlink_napcat 目录存在且完整。'
        exit 1
    }
    Write-Warn2 'SnowCat 未运行：OneBot（3001）不可用，机器人会一直重连失败。'
    Write-Warn2 '即将启动 SnowCat —— 它会关闭当前所有 QQ 窗口，这是注入 OneBot 所必需的。'
    Write-Step '启动 SnowCat...'
    try {
        & $launcher -NoBrowser
    } catch {
        Write-Err2 "启动 SnowCat 失败：$($_.Exception.Message)"
        exit 1
    }
    $deadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $deadline -and -not (Test-TcpPort -Port 6099)) { Start-Sleep -Milliseconds 500 }
    if (-not (Test-TcpPort -Port 6099)) {
        Write-Err2 'SnowCat WebUI（6099）未能就绪。请查看上面的启动日志，确认 QQ 未被安全软件拦截。'
        exit 1
    }
    Write-Ok 'SnowCat 已启动（WebUI 6099）。'
} else {
    Write-Ok 'SnowCat 已在运行（WebUI 6099）。'
}

# ── 2. 确保机器人小号已登录、OneBot 3001 已监听 ──────────────────────
$onebotUp = Test-TcpPort -Port 3001
if (-not $onebotUp) {
    $token = Get-WebUiToken
    $credential = Get-WebUiCredential $token

    if ($credential) {
        try { $status = Get-QQLoginStatus $credential } catch { $status = $null }

        if ($status -and -not $status.isLogin) {
            Write-Step "$botLabel 尚未登录 SnowCat，请扫码登录。"
            $webuiUrl = "http://127.0.0.1:6099/webui/?token=$token"
            if (-not $NoOpenBrowser) {
                try { Start-Process $webuiUrl | Out-Null } catch { }
            }
            Write-Host "    WebUI：$webuiUrl" -ForegroundColor DarkGray

            $shownQr = ''
            $openedQr = $false
            $lastPhase = ''
            $deadline = (Get-Date).AddSeconds($LoginTimeoutSeconds)
            while ((Get-Date) -lt $deadline) {
                try {
                    $status = Get-QQLoginStatus $credential
                } catch {
                    Start-Sleep -Seconds 3
                    continue
                }
                if ($status.isLogin) { break }

                if ($status.loginPhase -and $status.loginPhase -ne $lastPhase) {
                    $lastPhase = $status.loginPhase
                    Write-Host "    登录状态：$lastPhase"
                }
                if ($status.loginError) { Write-Warn2 "登录错误：$($status.loginError)" }

                if ($status.qrcodeurl) {
                    if (-not $openedQr -and $status.loginPhase -eq 'waiting_qrcode') {
                        $openedQr = $true
                        $shownQr = $status.qrcodeurl
                        Show-LoginQr $shownQr | Out-Null
                    } elseif ($openedQr -and $status.qrcodeurl -ne $shownQr) {
                        $shownQr = $status.qrcodeurl
                        Write-Host '    二维码已刷新，请在 WebUI 页面查看或重新扫码。' -ForegroundColor DarkYellow
                    }
                }
                Start-Sleep -Seconds 3
            }
            if (-not $status -or -not $status.isLogin) {
                Write-Err2 "等待扫码登录超时（$LoginTimeoutSeconds 秒）。"
                Write-Host "    请打开 $webuiUrl 扫码登录 $botLabel 后，重新双击“一键启动.bat”。"
                exit 1
            }
            Write-Ok "$botLabel 登录成功。"
        } elseif ($status) {
            Write-Ok "$botLabel 已登录。"
        } else {
            Write-Warn2 "已获取 WebUI 凭据，但读取 QQ 登录状态失败。"
            if (-not $NoOpenBrowser -and $token) {
                try { Start-Process "http://127.0.0.1:6099/webui/?token=$token" | Out-Null } catch { }
            }
        }
    } else {
        Write-Warn2 "无法读取 SnowCat 登录状态（WebUI API 不可用）。"
        if (-not $NoOpenBrowser -and $token) {
            try { Start-Process "http://127.0.0.1:6099/webui/?token=$token" | Out-Null } catch { }
        }
    }

    # 登录后等待 OneBot 监听 3001
    $deadline = (Get-Date).AddSeconds($WaitOneBotSeconds)
    while ((Get-Date) -lt $deadline -and -not (Test-TcpPort -Port 3001)) { Start-Sleep -Milliseconds 500 }
    $onebotUp = Test-TcpPort -Port 3001
    if (-not $onebotUp) {
        Write-Err2 'OneBot（ws://127.0.0.1:3001）仍未监听。'
        Write-Host '    已登录但端口没起来时，请检查 SnowCat 的 OneBot 网络配置：'
        Write-Host "    ${NapCatRoot}\config\onebot11_<QQ号>.json 中 websocketServers 是否启用了 127.0.0.1:3001。"
        exit 1
    }
}
Write-Ok 'OneBot 3001 已监听。'

# ── 3. 启动机器人（若已在运行则跳过）──────────────────────────────
$botProcs = Get-BotProcesses
if ($botProcs.Count -gt 0) {
    Write-Ok "机器人已在运行（PID $(($botProcs | ForEach-Object { $_.ProcessId }) -join ', ')），无需重复启动。"
    if (-not (Test-BotConnected)) {
        Write-Step '等待机器人自动重连 OneBot...'
        $deadline = (Get-Date).AddSeconds(20)
        while ((Get-Date) -lt $deadline -and -not (Test-BotConnected)) { Start-Sleep -Seconds 1 }
        if (-not (Test-BotConnected)) {
            Write-Warn2 '机器人进程存在，但尚未与 OneBot 建立连接；请查看“QQ 机器人”窗口日志（它每 5 秒重连一次）。'
            exit 1
        }
    }
    Write-Ok '机器人已连接 OneBot。'
} else {
    Write-Step '启动机器人...'
    $bat = Join-Path $BotRoot '启动机器人.bat'
    if (Test-Path -LiteralPath $bat) {
        Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', ('"' + $bat + '"') -WorkingDirectory $BotRoot | Out-Null
    } else {
        Start-Process -FilePath 'python.exe' -ArgumentList 'main.py' -WorkingDirectory $BotRoot | Out-Null
    }

    $deadline = (Get-Date).AddSeconds($WaitBotSeconds)
    $connected = $false
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 1
        if (Test-BotConnected) { $connected = $true; break }
    }
    if ($connected) {
        Write-Ok '机器人已启动并连接 OneBot。'
    } elseif ((Get-BotProcesses).Count -gt 0) {
        Write-Warn2 '机器人已启动，但暂时未确认与 OneBot 的连接；请查看“QQ 机器人”窗口日志。'
    } else {
        Write-Err2 '机器人进程未能保持运行。请查看“QQ 机器人”窗口中的配置/启动错误。'
        exit 1
    }
}

Write-Host ''
Write-Ok '全部就绪：SnowCat（6099）+ OneBot（3001）+ 机器人。'
$botProcs = Get-BotProcesses
if ($botProcs.Count -gt 0) {
    Write-Host "    机器人进程 PID：$(($botProcs | ForEach-Object { $_.ProcessId }) -join ', ')"
}
Write-Host '    不要关闭“QQ 机器人”日志窗口；本窗口可以关闭。' -ForegroundColor Gray
exit 0
