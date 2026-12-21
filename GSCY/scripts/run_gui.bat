@echo off
rem 双击启动 GSCY 图形界面（不依赖 PowerShell，避免 5.1 下 stderr 被当成错误杀掉窗口）
chcp 65001 >nul
setlocal
set "ROOT=%~dp0.."
set "PYTHON=%ROOT%\.venv\Scripts\pythonw.exe"
if not exist "%PYTHON%" set "PYTHON=%ROOT%\.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
  echo 未找到 .venv，请先运行 scripts\setup_env.ps1 安装环境。
  pause
  exit /b 1
)
set "PYTHONPATH=%ROOT%\src"
cd /d "%ROOT%"
start "" "%PYTHON%" -m gscy gui %*
exit /b 0
