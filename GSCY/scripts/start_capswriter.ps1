<#
.SYNOPSIS
    单独启动 CapsWriter-Offline 服务端（GSCY 运行时也会自动启动它）。
.EXAMPLE
    pwsh -File scripts\start_capswriter.ps1
#>
param(
    [int]$Port = 6016,
    [int]$TimeoutSeconds = 120
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$ServerDir = Join-Path $Root 'vendor\CapsWriter-Offline'
$Exe = Join-Path $ServerDir 'start_server.exe'

function Test-Port([int]$p) {
    try {
        $client = [System.Net.Sockets.TcpClient]::new()
        $ok = $client.ConnectAsync('127.0.0.1', $p).Wait(500)
        $client.Dispose()
        return $ok
    } catch { return $false }
}

if (Test-Port $Port) {
    Write-Host "CapsWriter 服务端已在运行（端口 $Port）。" -ForegroundColor Green
    exit 0
}
if (-not (Test-Path -LiteralPath $Exe)) {
    throw "未找到 $Exe，请先运行 scripts\download_models.ps1 与 scripts\setup_models.ps1"
}

$LogDir = Join-Path $Root 'logs'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
Write-Host "启动 CapsWriter 服务端: $Exe" -ForegroundColor Cyan
Start-Process -FilePath $Exe -WorkingDirectory $ServerDir -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $LogDir 'capswriter-server.log') `
    -RedirectStandardError (Join-Path $LogDir 'capswriter-server.err.log') | Out-Null

$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
while ((Get-Date) -lt $deadline) {
    if (Test-Port $Port) {
        Write-Host "CapsWriter 服务端已就绪（端口 $Port）。" -ForegroundColor Green
        exit 0
    }
    Start-Sleep -Milliseconds 500
}
throw "等待 CapsWriter 服务端就绪超时，请查看 logs\capswriter-server.log"
