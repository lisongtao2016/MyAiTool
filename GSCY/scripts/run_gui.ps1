# 打开图形界面（选择麦克风 / 音源 / 播报设备后点“开始”）
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Extra
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $Python)) { $Python = Join-Path $Root '.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $Python)) { throw '未找到 .venv，请先运行 scripts\setup_env.ps1' }
$env:PYTHONPATH = Join-Path $Root 'src'
# 注意：Windows PowerShell 5.1 下 $ErrorActionPreference='Stop' 时，原生程序写 stderr 会被当成
# 终止错误，脚本随即终止并杀掉子进程（表现为“一点开始窗口就关闭”）。改用 Start-Process 独立启动，
# 不再接管它的 stderr/stdout；日志仍写在 logs\gscy.log。
Start-Process -FilePath $Python -ArgumentList (@('-m', 'gscy', 'gui') + $Extra) -WorkingDirectory $Root
exit 0
