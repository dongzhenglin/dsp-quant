@echo off
chcp 936 >nul
title DSHQuant - 安装计划任务

REM ============================================================
REM  计划任务注册需要管理员权限：本机非管理员访问任务计划
REM  会被 Windows 拒绝（schtasks ->「拒绝访问」）。
REM  这里自动检查并按需弹 UAC 提升；已是管理员则直接继续。
REM ============================================================
net session >nul 2>&1
if errorlevel 1 (
  echo ============================================================
  echo   [DSHQuant] 注册计划任务需要管理员权限
  echo   正在申请提升权限，请在弹窗中点【是】...
  echo   （若不弹窗：请右键本文件 -^> 以管理员身份运行）
  echo ============================================================
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -ArgumentList '--elevated' -Verb RunAs"
  exit /b
)

cd /d "%~dp0"
echo ============================================================
echo   DSHQuant 计划任务安装器（管理员模式）
echo   安装后每日数据链自动运行（不再需要手动点启动）
echo   卸载：本脚本 --uninstall
echo ============================================================
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY if exist "runtime\python\python.exe" set "PY=runtime\python\python.exe"
if not defined PY if exist "portable-py\Scripts\python.exe" set "PY=portable-py\Scripts\python.exe"
if not defined PY set "PY=python"

echo [1/2] 当前状态:
"%PY%" scripts\install_tasks.py --status
echo.
echo [2/2] 开始注册...
"%PY%" scripts\install_tasks.py --install
echo.
echo 若仍失败（例如受限账户），可改用免管理员备用方案：
echo   "%PY%" scripts\install_tasks.py --startup
echo.
echo 完成后可用以下命令查看：
echo   schtasks /Query /TN LWQuant-DailyPipeline /V /FO LIST
pause