<#
.SYNOPSIS
    把 GSCY 连全部模型整理成一份可整体拷走的目录：
      - 不带 -Dest：把所选档位的 Ollama 翻译模型收集到项目里的 ollama-models\（之后整个 GSCY 文件夹就是完整包）
      - 带   -Dest：把项目文件（含 models\、vendor\ 和已收集的 ollama-models\）复制到目标目录，
                     并把所选档位的 Ollama 模型一并放到 <Dest>\ollama-models\
.EXAMPLE
    pwsh -File scripts\pack.ps1                              # 把三档 Ollama 模型收集进 .\ollama-models
    pwsh -File scripts\pack.ps1 -Profile low                 # 只收集低配 demonbyron/HY-MT1.5-1.8B（约 1.1 GB）
    pwsh -File scripts\pack.ps1 -Dest E:\GSCY                # 打包到 E:\GSCY（含 ollama-models）
    pwsh -File scripts\pack.ps1 -Dest E:\GSCY -Profile low   # 只带低配模型（最小）
    pwsh -File scripts\pack.ps1 -Dest E:\GSCY -SkipOllama    # 不带 Ollama 模型（目标机自行 ollama pull）
    pwsh -File scripts\pack.ps1 -DryRun                      # 只打印要复制什么，不实际复制
#>
param(
    [string]$Dest = '',
    [ValidateSet('low', 'mid', 'high', 'all')]
    [string]$Profile = 'all',
    [string]$OllamaModelsDir = $(if ($env:OLLAMA_MODELS) { $env:OLLAMA_MODELS } else { Join-Path $env:USERPROFILE '.ollama\models' }),
    [switch]$SkipOllama,
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$RepoOllama = Join-Path $Root 'ollama-models'

if ($Dest) {
    $DestFull = [IO.Path]::GetFullPath($Dest, (Get-Location).Path)
    $RootFull = [IO.Path]::GetFullPath($Root) + [IO.Path]::DirectorySeparatorChar
    if ($DestFull.StartsWith($RootFull, [StringComparison]::OrdinalIgnoreCase)) {
        throw "目标目录不能位于项目目录里面：$DestFull"
    }
} else {
    $DestFull = ''
    if ($SkipOllama) { throw '未指定 -Dest 时只做“收集 Ollama 模型到 ollama-models\”，不能同时用 -SkipOllama' }
}
$OllamaOut = if ($DestFull) { Join-Path $DestFull 'ollama-models' } else { $RepoOllama }

# Ollama 模型来源：优先用项目里已收集的 ollama-models\，没有再读本机 Ollama 目录
$sourceIsRepo = Test-Path -LiteralPath (Join-Path $RepoOllama 'blobs')
$ollamaSource = if ($sourceIsRepo) { $RepoOllama } else { $OllamaModelsDir }

$OllamaModel = [ordered]@{
    high = 'demonbyron/HY-MT1.5-1.8B'
    mid  = 'qwen3:4b-instruct-2507-q4_K_M'
    low  = 'demonbyron/HY-MT1.5-1.8B'
}
$levels = if ($Profile -eq 'all') { @('high', 'mid', 'low') } else { @($Profile) }

function Format-Size([double]$bytes) {
    if ($bytes -ge 1GB) { return ('{0:N2} GB' -f ($bytes / 1GB)) }
    if ($bytes -ge 1MB) { return ('{0:N1} MB' -f ($bytes / 1MB)) }
    return ('{0:N0} KB' -f ($bytes / 1KB))
}

$totalBlobBytes = [long]0
$copiedModels = @()
$ollamaBytes = [long]0
$copiedRepoBytes = [long]0

# ---- 1) 复制项目文件（仅 -Dest 时）----
if ($DestFull) {
    Write-Host "[1/3] 复制项目文件 -> $DestFull" -ForegroundColor Cyan
    Write-Host '      （排除 .venv / logs / __pycache__ / .git；ollama-models 由下一步按档位挑选复制）'
    if ($sourceIsRepo) {
        $repoOllamaBytes = (Get-ChildItem -LiteralPath $RepoOllama -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
        Write-Host ("      项目里已有 ollama-models\（{0}）" -f (Format-Size $repoOllamaBytes))
    }
    if (-not $DryRun) {
        New-Item -ItemType Directory -Force -Path $DestFull | Out-Null
        # robocopy: 0~7 都是成功（含“有文件被复制”），>=8 才是失败
        & robocopy $Root $DestFull /E /XD .venv logs __pycache__ .git ollama-models /XF *.pyc /NFL /NDL /NJH /NJS /NP | Out-Null
        if ($LASTEXITCODE -ge 8) { throw "robocopy 复制项目文件失败（退出码 $LASTEXITCODE）" }
        $global:LASTEXITCODE = 0
        $copiedRepoBytes = (Get-ChildItem -LiteralPath $DestFull -Recurse -File -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -notmatch '\\ollama-models\\' } | Measure-Object Length -Sum).Sum
    } else {
        $copiedRepoBytes = (Get-ChildItem -LiteralPath $Root -Recurse -File -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -notmatch '\\(\.venv|logs|__pycache__|\.git|ollama-models)\\' } |
            Measure-Object Length -Sum).Sum
    }
    Write-Host ("      项目文件约 {0}" -f (Format-Size $copiedRepoBytes))
} else {
    Write-Host "[1/3] 不复制项目文件（未指定 -Dest），只把 Ollama 模型收集到 $OllamaOut" -ForegroundColor Cyan
    if ($sourceIsRepo) {
        Write-Host '      提示：项目里已有 ollama-models\，本步骤将检查并按档位补齐缺失模型'
    }
}

# ---- 2) 复制 Ollama 翻译模型 ----
if ($SkipOllama) {
    Write-Host '[2/3] 跳过 Ollama 模型（目标机需自行 ollama pull）' -ForegroundColor Yellow
} else {
    Write-Host "[2/3] 复制 Ollama 翻译模型（来源: $ollamaSource）" -ForegroundColor Cyan
    $blobDir = Join-Path $ollamaSource 'blobs'
    $manifestRoot = Join-Path $ollamaSource 'manifests'
    if (-not (Test-Path -LiteralPath $blobDir)) {
        throw "未找到 Ollama 模型目录 $blobDir；请确认已安装 Ollama，或用 -OllamaModelsDir 指定，或加 -SkipOllama"
    }
    foreach ($level in $levels) {
        $spec = $OllamaModel[$level]
        $parts = $spec.Split(':', 2)
        $name = $parts[0]
        $tag = if ($parts.Count -gt 1) { $parts[1] } else { 'latest' }
        # 形如 demonbyron/HY-MT1.5-1.8B 的社区模型没有 library\ 这一层
        $manifestRel = if ($name.Contains('/')) { "registry.ollama.ai\$name\$tag" } else { "registry.ollama.ai\library\$name\$tag" }
        # 单个模型来源：优先当前来源目录（项目 ollama-models\ 或 Ollama 目录），
        # 当前来源里没有这个模型时回退到另一个目录（比如新下载了模型还没收集进项目）
        $modelBlobDir = $blobDir
        $manifestFile = Join-Path $manifestRoot $manifestRel
        if (-not (Test-Path -LiteralPath $manifestFile) -and $ollamaSource -ne $OllamaModelsDir) {
            $fallbackManifest = Join-Path (Join-Path $OllamaModelsDir 'manifests') $manifestRel
            $fallbackBlobs = Join-Path $OllamaModelsDir 'blobs'
            if ((Test-Path -LiteralPath $fallbackManifest) -and (Test-Path -LiteralPath $fallbackBlobs)) {
                $manifestFile = $fallbackManifest
                $modelBlobDir = $fallbackBlobs
            }
        }
        if (-not (Test-Path -LiteralPath $manifestFile)) {
            Write-Host "      [跳过] $level -> $spec（没有该模型）" -ForegroundColor Yellow
            continue
        }
        $manifest = Get-Content -LiteralPath $manifestFile -Raw | ConvertFrom-Json
        $digests = @($manifest.config.digest) + @($manifest.layers | ForEach-Object { $_.digest })
        Write-Host "      $level -> $spec"
        $modelBytes = [long]0
        $modelDigests = @()
        foreach ($digest in $digests) {
            if (-not $digest) { continue }
            $blobName = 'sha256-' + $digest.Substring('sha256:'.Length)
            $src = Join-Path $modelBlobDir $blobName
            if (-not (Test-Path -LiteralPath $src)) {
                Write-Host "        [警告] 缺少 blob: $blobName" -ForegroundColor Yellow
                continue
            }
            $size = (Get-Item -LiteralPath $src).Length
            $modelBytes += $size
            $modelDigests += $blobName
        }
        $dstManifest = Join-Path $OllamaOut ("manifests\" + $manifestRel)
        $allPresent = (Test-Path -LiteralPath $dstManifest) -and (@($modelDigests | Where-Object {
                    -not (Test-Path -LiteralPath (Join-Path $OllamaOut ("blobs\" + $_))) }).Count -eq 0)
        if ($allPresent) {
            Write-Host ("        已存在，跳过（{0}）" -f (Format-Size $modelBytes)) -ForegroundColor DarkGray
            $totalBlobBytes += $modelBytes
            if ($DestFull -and ($ollamaSource -ne $OllamaOut)) { $ollamaBytes += $modelBytes }
            $copiedModels += $spec
            continue
        }
        foreach ($blobName in $modelDigests) {
            $src = Join-Path $modelBlobDir $blobName
            $srcSize = (Get-Item -LiteralPath $src).Length
            Write-Host ("        {0}  {1}" -f $blobName, (Format-Size $srcSize))
            if (-not $DryRun) {
                $dstBlob = Join-Path $OllamaOut ("blobs\" + $blobName)
                New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dstBlob) | Out-Null
                Copy-Item -LiteralPath $src -Destination $dstBlob -Force
            }
        }
        if (-not $DryRun) {
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dstManifest) | Out-Null
            Copy-Item -LiteralPath $manifestFile -Destination $dstManifest -Force
        }
        $totalBlobBytes += $modelBytes
        if ($DestFull -and ($ollamaSource -ne $OllamaOut)) { $ollamaBytes += $modelBytes }
        $copiedModels += $spec
    }
    if ($copiedModels.Count -eq 0) {
        Write-Host '      [警告] 没有可复制的 Ollama 模型' -ForegroundColor Yellow
    }
}

# ---- 3) 汇总 ----
Write-Host '[3/3] 完成' -ForegroundColor Green
if ($DryRun) { Write-Host '（DryRun：以上只是计划，未复制任何文件）' -ForegroundColor DarkGray }
if ($DestFull) {
    $totalOut = $copiedRepoBytes + $ollamaBytes
    Write-Host ("目标目录: {0}（项目文件 {1} + Ollama 模型 {2}，共约 {3}）" -f $DestFull, (Format-Size $copiedRepoBytes), (Format-Size $ollamaBytes), (Format-Size $totalOut))
} else {
    Write-Host ("项目目录: {0}（ollama-models 约 {1}）" -f $Root, (Format-Size $totalBlobBytes))
}
if ($copiedModels.Count -gt 0) {
    Write-Host ("Ollama 模型: {0}（{1}）" -f ($copiedModels -join ', '), (Format-Size $totalBlobBytes))
    Write-Host '到目标电脑后运行 pwsh -File scripts\install_ollama_models.ps1 即可把 ollama-models 装入本机 Ollama（详见 换机安装说明.md）'
}
