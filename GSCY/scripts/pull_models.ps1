<#
.SYNOPSIS
    按性能档位预先下载 Ollama 翻译模型（高配 / 中配 / 低配）。
    高配：demonbyron/HY-MT1.5-1.8B（腾讯混元翻译 1.8B，约 1.1GB，约 0.1s/句，又快又准）
    中配：qwen3:4b-instruct-2507-q4_K_M（约 2.5GB，16G 内存或 6~8G 独显）
    低配：demonbyron/HY-MT1.5-1.8B（腾讯混元翻译 1.8B，约 1.1GB，8G 内存无独显也能跑，又快又准）
.EXAMPLE
    pwsh -File scripts\pull_models.ps1                 # 读 config.toml 的 [general] profile
    pwsh -File scripts\pull_models.ps1 -Profile low    # 指定档位下载
    pwsh -File scripts\pull_models.ps1 -Profile all    # 三档翻译模型全部下载
#>
param(
    [ValidateSet('config', 'high', 'mid', 'low', 'all')]
    [string]$Profile = 'config'
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot

$Models = [ordered]@{
    high = 'demonbyron/HY-MT1.5-1.8B'
    mid  = 'qwen3:4b-instruct-2507-q4_K_M'
    low  = 'demonbyron/HY-MT1.5-1.8B'
}

if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    throw '未找到 ollama 命令：请先安装 Ollama（https://ollama.com/download）并重新打开终端'
}

if ($Profile -eq 'config') {
    $Profile = 'high'
    $cfg = Join-Path $Root 'config.toml'
    if (Test-Path -LiteralPath $cfg) {
        $text = Get-Content -LiteralPath $cfg -Raw -Encoding utf8
        $m = [regex]::Match($text, '(?m)^\s*profile\s*=\s*["'']([^"'']+)["'']')
        if ($m.Success) { $Profile = $m.Groups[1].Value.Trim().ToLower() }
    }
    Write-Host "config.toml 的 [general] profile = $Profile" -ForegroundColor Cyan
}

$levels = if ($Profile -eq 'all') { @('high', 'mid', 'low') } else { @($Profile) }
foreach ($level in $levels) {
    $model = $Models[$level]
    if (-not $model) { throw "未知性能档位: $level（可选 high / mid / low / all）" }
    Write-Host "[下载] $level -> $model" -ForegroundColor Yellow
    & ollama pull $model
    if ($LASTEXITCODE -ne 0) { throw "下载失败: $model" }
}
Write-Host '完成。' -ForegroundColor Green
