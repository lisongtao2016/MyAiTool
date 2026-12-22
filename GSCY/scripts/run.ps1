<#
.SYNOPSIS
    运行 GSCY 同声传译：pwsh -File scripts\run.ps1 [--no-tts] [--no-playback] [-v]
#>
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Args
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) { throw '未找到 .venv，请先运行 scripts\setup_env.ps1' }
$env:PYTHONPATH = Join-Path $Root 'src'
& $Python -m gscy run @Args
exit $LASTEXITCODE
