<#
.SYNOPSIS
    下载 GSCY 同声传译所需的全部离线模型与 CapsWriter 运行时。
    多连接分段并行 + 断点续传，完成后自动解压；可重复执行。
.EXAMPLE
    pwsh -File scripts\download_models.ps1
#>
param(
    [int]$Workers = 12,
    [int]$ChunkMB = 24,
    [switch]$NoExtract,
    # 只下载指定 Id 的条目，例如 -Only sense-voice
    [string[]]$Only = @()
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Root = Split-Path -Parent $PSScriptRoot

# 镜像前缀：按速度/可用性从快到慢尝试；空字符串表示直连 GitHub
# hk.gh-proxy.com 实测可达数 MB/s，gh-proxy.com 约 200~400KB/s
$Mirrors = @('https://hk.gh-proxy.com/', 'https://gh-proxy.org/', 'https://gh-proxy.com/', '')

$Items = @(
    @{ Id = 'silero_vad';       Url = 'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx';
       Dest = 'models/vad/silero_vad.onnx'; Archive = $null }
    # 注意：2025-09-09 版本是粤语微调版（WSYue-ASR），不能用来识别日语；这里用通用多语言版 2024-07-17
    @{ Id = 'sense-voice';      Url = 'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2';
       Dest = 'models/asr/sense-voice-int8-2024-07-17.tar.bz2'; Archive = 'tar.bz2'; ExtractTo = 'models/asr' }
    # 中文 TTS：Kokoro 仅支持中文+英文
    @{ Id = 'kokoro-v1_1';      Url = 'https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/kokoro-int8-multi-lang-v1_1.tar.bz2';
       Dest = 'models/tts/kokoro-int8-v1_1.tar.bz2'; Archive = 'tar.bz2'; ExtractTo = 'models/tts' }
    # 日语 TTS：Supertonic 3（31 种语言，含 ja；Kokoro 不支持日语）
    @{ Id = 'supertonic-3';     Url = 'https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/sherpa-onnx-supertonic-3-tts-int8-2026-05-11.tar.bz2';
       Dest = 'models/tts/supertonic-3-tts.tar.bz2'; Archive = 'tar.bz2'; ExtractTo = 'models/tts' }
    @{ Id = 'capswriter';       Url = 'https://github.com/HaujetZhao/CapsWriter-Offline/releases/download/v2.6/CapsWriter-Offline-20260914.zip';
       Dest = 'vendor/CapsWriter-Offline-20260914.zip'; Archive = 'zip'; ExtractTo = 'vendor/.caps-zip' }
    @{ Id = 'capswriter-model'; Url = 'https://github.com/HaujetZhao/CapsWriter-Offline/releases/download/models/Sensevoice-Small-ONNX.zip';
       Dest = 'vendor/Sensevoice-Small-ONNX.zip'; Archive = 'zip'; ExtractTo = 'vendor/.capswriter-model' }
    # ---- 可选的中文 ASR 引擎（默认不下载，用 -Only 指定；对应 config.toml 的 [capswriter].model_type） ----
    # Qwen3-ASR-1.7B：准确率最高（类豆包的大模型 ASR），独显推荐 q5_k，集显/显存小用 q4_k
    @{ Id = 'qwen3-asr-q5';    Url = 'https://github.com/HaujetZhao/CapsWriter-Offline/releases/download/models/Qwen3-ASR-1.7B-q5_k.zip';
       Dest = 'vendor/Qwen3-ASR-1.7B-q5_k.zip'; Archive = 'zip'; ExtractTo = 'vendor/.qwen-asr-q5'; Optional = $true }
    @{ Id = 'qwen3-asr-q4';    Url = 'https://github.com/HaujetZhao/CapsWriter-Offline/releases/download/models/Qwen3-ASR-1.7B-q4_k.zip';
       Dest = 'vendor/Qwen3-ASR-1.7B-q4_k.zip'; Archive = 'zip'; ExtractTo = 'vendor/.qwen-asr-q4'; Optional = $true }
    # Fun-ASR-Nano：准确率介于 SenseVoice 与 Qwen3-ASR 之间，显存占用更小
    @{ Id = 'fun-asr-nano';    Url = 'https://github.com/HaujetZhao/CapsWriter-Offline/releases/download/models/Fun-ASR-Nano-GGUF.zip';
       Dest = 'vendor/Fun-ASR-Nano-GGUF.zip'; Archive = 'zip'; ExtractTo = 'vendor/.fun-asr-nano'; Optional = $true }
)

function Get-FileSizeFromServer {
    param([string]$Url)
    foreach ($m in $Mirrors) {
        $out = & curl.exe -sSI -L -m 25 --connect-timeout 10 "$m$Url" 2>$null
        $line = $out | Where-Object { $_ -match '^(?i)content-length:\s*(\d+)' } | Select-Object -Last 1
        if ($line -and ($line -match '(\d+)\s*$')) { return [int64]$Matches[1] }
    }
    return -1
}

function Get-ChunkPlan {
    param([string]$Url, [string]$Dest, [int64]$Size, [int]$ChunkMB)
    $chunkBytes = [int64]$ChunkMB * 1MB
    $partsDir = "$Dest.parts"
    New-Item -ItemType Directory -Force -Path $partsDir | Out-Null
    $plan = @()
    $index = 0
    for ($start = [int64]0; $start -lt $Size; $start += $chunkBytes) {
        $end = [Math]::Min($start + $chunkBytes - 1, $Size - 1)
        $plan += [pscustomobject]@{
            Url      = $Url
            PartPath = Join-Path $partsDir ('{0:d4}.part' -f $index)
            Start    = $start
            End      = $end
            Expected = $end - $start + 1
        }
        $index++
    }
    return $plan
}

Write-Host "== GSCY 模型下载 ==  根目录: $Root" -ForegroundColor Cyan

foreach ($item in $Items) {
    if ($Only.Count -gt 0 -and ($item.Id -notin $Only)) { continue }
    # 可选条目（Optional）只有显式 -Only 指定时才下载，避免默认拉 GB 级大模型
    if ($item.Optional -and ($item.Id -notin $Only)) { continue }
    $destPath = Join-Path $Root $item.Dest
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destPath) | Out-Null
    $size = Get-FileSizeFromServer -Url $item.Url
    if ($size -le 0) { throw "无法获取文件大小: $($item.Url)" }

    if ((Test-Path -LiteralPath $destPath) -and ((Get-Item -LiteralPath $destPath).Length -eq $size)) {
        Write-Host "[跳过] $($item.Id) 已完整下载 ($([math]::Round($size/1MB,1)) MB)" -ForegroundColor DarkGray
    } else {
        Write-Host "[下载] $($item.Id)  $([math]::Round($size/1MB,1)) MB" -ForegroundColor Yellow
        $plan = Get-ChunkPlan -Url $item.Url -Dest $destPath -Size $size -ChunkMB $ChunkMB
        $todo = $plan | Where-Object {
            -not ((Test-Path -LiteralPath $_.PartPath) -and ((Get-Item -LiteralPath $_.PartPath).Length -eq $_.Expected))
        }
        if ($todo) {
            $todo | ForEach-Object -Parallel {
                $p = $_
                $tmp = "$($p.PartPath).tmp"
                $ok = $false
                foreach ($m in $using:Mirrors) {
                    foreach ($attempt in 1..3) {
                        if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force }
                        & curl.exe -sS -L --connect-timeout 15 --speed-time 45 --speed-limit 2048 `
                            -r "$($p.Start)-$($p.End)" -o $tmp "$m$($p.Url)" 2>$null
                        if ((Test-Path -LiteralPath $tmp) -and ((Get-Item -LiteralPath $tmp).Length -eq $p.Expected)) {
                            Move-Item -LiteralPath $tmp -Destination $p.PartPath -Force
                            $ok = $true
                            break
                        }
                        Start-Sleep -Seconds 2
                    }
                    if ($ok) { break }
                }
                if (-not $ok) { throw "分片下载失败: $($p.PartPath)" }
            } -ThrottleLimit $Workers
        }

        # 合并分片
        $outStream = [System.IO.File]::Open($destPath, 'Create', 'Write')
        try {
            foreach ($p in $plan) {
                $bytes = [System.IO.File]::ReadAllBytes($p.PartPath)
                $outStream.Write($bytes, 0, $bytes.Length)
            }
        } finally { $outStream.Dispose() }
        $got = (Get-Item -LiteralPath $destPath).Length
        if ($got -ne $size) { throw "$($item.Id) 合并后大小不符: $got != $size" }
        Remove-Item -LiteralPath "$destPath.parts" -Recurse -Force
        Write-Host "[完成] $($item.Id)" -ForegroundColor Green
    }

    if (-not $NoExtract -and $item.Archive) {
        $extractTo = Join-Path $Root $item.ExtractTo
        New-Item -ItemType Directory -Force -Path $extractTo | Out-Null
        $stamp = Join-Path $extractTo ".extracted-$($item.Id)"
        if (-not (Test-Path -LiteralPath $stamp)) {
            Write-Host "[解压] $($item.Id) -> $extractTo" -ForegroundColor Yellow
            if ($item.Archive -eq 'tar.bz2') {
                & tar.exe -xjf $destPath -C $extractTo
                if ($LASTEXITCODE -ne 0) { throw "解压失败: $($item.Id)" }
            } else {
                Expand-Archive -LiteralPath $destPath -DestinationPath $extractTo -Force
            }
            Set-Content -LiteralPath $stamp -Value (Get-Date).ToString('o')
        }
    }
}

Write-Host "`n全部下载完成。请运行 scripts\setup_models.ps1 整理目录。" -ForegroundColor Green
