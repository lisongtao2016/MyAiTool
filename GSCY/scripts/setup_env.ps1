<#
.SYNOPSIS
    创建 .venv 并安装 GSCY 的 Python 依赖。
.EXAMPLE
    pwsh -File scripts\setup_env.ps1
#>
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Venv = Join-Path $Root '.venv'
$Python = Join-Path $Venv 'Scripts\python.exe'

if (-not (Test-Path -LiteralPath $Python)) {
    Write-Host '[1/2] 创建虚拟环境 .venv' -ForegroundColor Cyan
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        & uv venv $Venv
    } else {
        & python -m venv $Venv
    }
    if ($LASTEXITCODE -ne 0) { throw '创建虚拟环境失败' }
}

Write-Host '[2/2] 安装 requirements.txt' -ForegroundColor Cyan
if (Get-Command uv -ErrorAction SilentlyContinue) {
    & uv pip install --python $Python -r (Join-Path $Root 'requirements.txt')
} else {
    & $Python -m pip install -r (Join-Path $Root 'requirements.txt')
}
if ($LASTEXITCODE -ne 0) { throw '安装依赖失败' }
Write-Host '环境准备完成。' -ForegroundColor Green
