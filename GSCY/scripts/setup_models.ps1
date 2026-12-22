<#
.SYNOPSIS
    整理 download_models.ps1 解压出来的目录：
      vendor/.caps-zip          -> vendor/CapsWriter-Offline
      vendor/.capswriter-model  -> vendor/CapsWriter-Offline/models/SenseVoice-Small
      vendor/.qwen-asr-q5|q4    -> vendor/CapsWriter-Offline/models/Qwen3-ASR
      vendor/.fun-asr-nano      -> vendor/CapsWriter-Offline/models/Fun-ASR-Nano
    并补全 CapsWriter 的 config_server.py（model_type 缺失/非法时写 sensevoice；已是合法引擎则保留）。
.EXAMPLE
    pwsh -File scripts\setup_models.ps1
#>
param([switch]$KeepArchives)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Vendor = Join-Path $Root 'vendor'
$ServerDir = Join-Path $Vendor 'CapsWriter-Offline'

function Move-Children {
    param([string]$From, [string]$To)
    if (-not (Test-Path -LiteralPath $From)) { return }
    New-Item -ItemType Directory -Force -Path $To | Out-Null
    Get-ChildItem -LiteralPath $From -Force | ForEach-Object {
        $target = Join-Path $To $_.Name
        if ($_.PSIsContainer -and (Test-Path -LiteralPath $target -PathType Container)) {
            # 目标已有同名目录：递归合并
            Move-Children -From $_.FullName -To $target
            Remove-Item -LiteralPath $_.FullName -Recurse -Force
        } else {
            Move-Item -LiteralPath $_.FullName -Destination $target -Force
        }
    }
}

# ---- CapsWriter 程序目录 ----
$capsZip = Join-Path $Vendor '.caps-zip'
if (Test-Path -LiteralPath $capsZip) {
    # 发行版 zip 可能套了一层或两层 CapsWriter-Offline 目录：
    # 找到含 config_server.py 的那层，逐级展开到顶层
    while (-not (Test-Path -LiteralPath (Join-Path $capsZip 'config_server.py'))) {
        $inner = Get-ChildItem -LiteralPath $capsZip -Directory -Force |
            Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'config_server.py') } |
            Select-Object -First 1
        if (-not $inner) { break }
        Move-Children -From $inner.FullName -To $capsZip
        Remove-Item -LiteralPath $inner.FullName -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $ServerDir | Out-Null
    Move-Children -From $capsZip -To $ServerDir
    Remove-Item -LiteralPath $capsZip -Recurse -Force
    Write-Host "[整理] CapsWriter 程序 -> $ServerDir" -ForegroundColor Cyan
}

# ---- 兜底：若 ServerDir 下还嵌套一层 CapsWriter-Offline（旧脚本解压结果） ----
$nested = Join-Path $ServerDir 'CapsWriter-Offline'
if ((Test-Path -LiteralPath $nested) -and (Test-Path -LiteralPath (Join-Path $nested 'config_server.py'))) {
    Get-ChildItem -LiteralPath $nested -Force | ForEach-Object { Move-Item -LiteralPath $_.FullName -Destination (Join-Path $ServerDir $_.Name) -Force }
    Remove-Item -LiteralPath $nested -Recurse -Force
    Write-Host "[整理] 展开嵌套的 CapsWriter-Offline 目录" -ForegroundColor Cyan
}

# ---- SenseVoice 模型（CapsWriter 端） ----
$capsModel = Join-Path $Vendor '.capswriter-model'
if (Test-Path -LiteralPath $capsModel) {
    $entries = @(Get-ChildItem -LiteralPath $capsModel -Force)
    if ($entries.Count -eq 1 -and $entries[0].PSIsContainer) {
        Move-Children -From $entries[0].FullName -To $capsModel
        Remove-Item -LiteralPath $entries[0].FullName -Recurse -Force
    }
    $target = Join-Path $ServerDir 'models\SenseVoice-Small'
    Move-Children -From $capsModel -To $target
    Remove-Item -LiteralPath $capsModel -Recurse -Force
    Write-Host "[整理] CapsWriter 模型 -> $target" -ForegroundColor Cyan
}

# ---- 可选 ASR 引擎模型（-Only qwen3-asr-q5 / qwen3-asr-q4 / fun-asr-nano 下载）----
foreach ($pair in @(
    @{ Stage = 'vendor\.qwen-asr-q5';  Target = 'models\Qwen3-ASR' },
    @{ Stage = 'vendor\.qwen-asr-q4';  Target = 'models\Qwen3-ASR' },
    @{ Stage = 'vendor\.fun-asr-nano'; Target = 'models\Fun-ASR-Nano' }
)) {
    $stage = Join-Path $Root $pair.Stage
    if (-not (Test-Path -LiteralPath $stage)) { continue }
    $target = Join-Path $ServerDir $pair.Target
    $entries = @(Get-ChildItem -LiteralPath $stage -Force)
    if ($entries.Count -eq 1 -and $entries[0].PSIsContainer) {
        Move-Children -From $entries[0].FullName -To $stage
        Remove-Item -LiteralPath $entries[0].FullName -Recurse -Force
    }
    Move-Children -From $stage -To $target
    Remove-Item -LiteralPath $stage -Recurse -Force
    Write-Host "[整理] CapsWriter 引擎模型 -> $target" -ForegroundColor Cyan
}

# ---- 修正 config_server.py 的 model_type ----
# 默认写 sensevoice；若当前已是合法引擎（如 qwen_asr / fun_asr_nano），保留不动（由 config.toml 的 [capswriter].model_type 决定）
$cfgFile = Join-Path $ServerDir 'config_server.py'
if (Test-Path -LiteralPath $cfgFile) {
    $text = Get-Content -LiteralPath $cfgFile -Raw -Encoding utf8
    $m = [regex]::Match($text, "(?m)^\s*model_type\s*=\s*['""]([^'""]+)['""]")
    $current = if ($m.Success) { $m.Groups[1].Value } else { '' }
    if ($current -notin @('sensevoice', 'qwen_asr', 'fun_asr_nano', 'paraformer')) {
        $new = [regex]::Replace($text, "(?m)^(\s*model_type\s*=\s*)['""][^'""]+['""]", "`$1'sensevoice'", 1)
        if ($new -ne $text) {
            Set-Content -LiteralPath $cfgFile -Value $new -Encoding utf8 -NoNewline
            Write-Host '[整理] config_server.py: model_type = sensevoice' -ForegroundColor Cyan
        }
    }
} else {
    Write-Host "[警告] 未找到 $cfgFile" -ForegroundColor Yellow
}

# ---- 给 CapsWriter 的 core/__init__.py 打 UTF-8 标准输出补丁 ----
# 服务端输出被重定向（GSCY 拉到 logs\capswriter-server.log，或 start_capswriter.ps1）时，Windows 按系统
# ANSI 代码页（如日文环境 cp932）编码，打印中文会抛 UnicodeEncodeError 并立即退出（退出码 1）。
# GSCY 启动服务端前也会自动补同一份（幂等），这里提前补好，单独用 start_capswriter.ps1 也不出错。
$coreInit = Join-Path $ServerDir 'core\__init__.py'
$py = Join-Path $Root '.venv\Scripts\python.exe'
if ((Test-Path -LiteralPath $coreInit) -and (Test-Path -LiteralPath $py)) {
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $env:PYTHONPATH = Join-Path $Root 'src'
        $patched = & $py -c "import sys; from pathlib import Path; from gscy.capswriter_server import ensure_server_utf8_stdio; print('1' if ensure_server_utf8_stdio(Path(sys.argv[1])) else '0')" $ServerDir 2>$null
        if ($LASTEXITCODE -eq 0 -and $patched -eq '1') {
            Write-Host '[整理] core/__init__.py: UTF-8 标准输出补丁' -ForegroundColor Cyan
        }
    } catch {
        Write-Host '[警告] core/__init__.py 的 UTF-8 补丁未写入（GSCY 启动服务端时会再补）' -ForegroundColor Yellow
    } finally {
        $ErrorActionPreference = $oldEap
    }
}

# ---- 清理误下载的粤语版 SenseVoice（2025-09-09） ----
$yueDir = Join-Path $Root 'models\asr\sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09'
if (Test-Path -LiteralPath $yueDir) {
    Remove-Item -LiteralPath $yueDir -Recurse -Force
    Write-Host '[清理] 粤语微调版 SenseVoice（2025-09-09）' -ForegroundColor DarkGray
}
$yueArchive = Join-Path $Root 'models\asr\sense-voice-int8.tar.bz2'
if (Test-Path -LiteralPath $yueArchive) {
    Remove-Item -LiteralPath $yueArchive -Force
    Write-Host '[清理] sense-voice-int8.tar.bz2' -ForegroundColor DarkGray
}

if (-not $KeepArchives) {
    Get-ChildItem -LiteralPath (Join-Path $Root 'models') -Recurse -File -Include *.tar.bz2 -ErrorAction SilentlyContinue |
        ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force; Write-Host "[清理] $($_.Name)" -ForegroundColor DarkGray }
    Get-ChildItem -LiteralPath $Vendor -File -Include *.zip -ErrorAction SilentlyContinue |
        ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force; Write-Host "[清理] $($_.Name)" -ForegroundColor DarkGray }
}

Write-Host '目录整理完成。' -ForegroundColor Green
