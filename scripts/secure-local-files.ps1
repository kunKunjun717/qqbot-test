# 收紧本机敏感配置文件的访问权限：只允许当前 Windows 用户读写（SEC-06）。
# 用法（在 D:\qqlink 下）：
#   powershell -ExecutionPolicy Bypass -File scripts\secure-local-files.ps1
param(
    [string]$WorkDir = (Split-Path -Parent $PSScriptRoot)
)

$currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$targets = @(
    (Join-Path $WorkDir "config.local.toml"),
    (Join-Path $WorkDir "secrets.local.env")
)

foreach ($file in $targets) {
    if (-not (Test-Path -LiteralPath $file)) {
        Write-Host "跳过（不存在）：$file"
        continue
    }
    & icacls $file /inheritance:r /grant:r "${currentUser}:(F)" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Error "设置权限失败：$file"
    } else {
        Write-Host "已限制为仅当前用户可读写：$file"
    }
}

$dataDir = Join-Path $WorkDir "data"
if (Test-Path -LiteralPath $dataDir) {
    & icacls $dataDir /inheritance:r /grant:r "${currentUser}:(OI)(CI)(F)" /T | Out-Null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "已限制运行时数据目录：$dataDir"
    }
}
