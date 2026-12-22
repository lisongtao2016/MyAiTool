<#
.SYNOPSIS
    把项目目录里打包好的 ollama-models\ 装入本机 Ollama（离线，无需联网）。
    目标目录默认取环境变量 OLLAMA_MODELS，没有则用 %USERPROFILE%\.ollama\models。
.EXAMPLE
    pwsh -File scripts\install_ollama_models.ps1
    pwsh -File scripts\install_ollama_models.ps1 -DryRun          # 只打印将复制什么
    pwsh -File scripts\install_ollama_models.ps1 -OllamaModelsDir D:\ollama\models
#>
param(
    [string]$OllamaModelsDir = $(if ($env:OLLAMA_MODELS) { $env:OLLAMA_MODELS } else { Join-Path $env:USERPROFILE '.ollama\models' }),
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Src = Join-Path $Root 'ollama-models'

if (-not (Test-Path -LiteralPath (Join-Path $Src 'blobs'))) {
    throw "未找到 $Src\blobs：请先在原电脑运行 pwsh -File scripts\pack.ps1 收集 Ollama 模型，或整包复制时带上 ollama-models\ 文件夹"
}

function Format-Size([double]$bytes) {
    if ($bytes -ge 1GB) { return ('{0:N2} GB' -f ($bytes / 1GB)) }
    if ($bytes -ge 1MB) { return ('{0:N1} MB' -f ($bytes / 1MB)) }
    return ('{0:N0} KB' -f ($bytes / 1KB))
}

$files = @(Get-ChildItem -LiteralPath $Src -Recurse -File)
$totalBytes = ($files | Measure-Object Length -Sum).Sum
Write-Host ("把 {0} 个文件（{1}）装入 Ollama 模型目录: {2}" -f $files.Count, (Format-Size $totalBytes), $OllamaModelsDir) -ForegroundColor Cyan
if ($DryRun) {
    $files | ForEach-Object { Write-Host ("  {0}  {1}" -f $_.FullName.Substring($Src.Length + 1), (Format-Size $_.Length)) }
    Write-Host '（DryRun：未复制任何文件）' -ForegroundColor DarkGray
    exit 0
}

New-Item -ItemType Directory -Force -Path (Join-Path $OllamaModelsDir 'blobs'), (Join-Path $OllamaModelsDir 'manifests') | Out-Null
foreach ($sub in @('blobs', 'manifests')) {
    $from = Join-Path $Src $sub
    if (-not (Test-Path -LiteralPath $from)) { continue }
    Write-Host "  复制 $sub ..." -ForegroundColor Cyan
    & robocopy $from (Join-Path $OllamaModelsDir $sub) /E /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "复制 $sub 失败（robocopy 退出码 $LASTEXITCODE）" }
    $global:LASTEXITCODE = 0
}

Write-Host '复制完成。请重启 Ollama 后执行 ollama list 确认：' -ForegroundColor Green
Write-Host '  Get-Process ollama* -ErrorAction SilentlyContinue | Stop-Process -Force'
Write-Host '  （然后从开始菜单重新打开 Ollama，再运行: ollama list）'
