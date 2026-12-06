@echo off
chcp 65001 >nul
title DSHQuant 诊断修复：运行环境（.venv 依赖）
setlocal
set "BASE=%~dp0"
set "PY=%BASE%.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

rem ============================================================
rem  用途：2026-11-13/14 出现过 .venv\Lib\site-packages 里大量 .py
rem  被删除的事件（pandas 依赖的 python-dateutil 只剩空目录），
rem  表现为所有任务在 import pandas 阶段失败：
rem      ImportError: cannot import name gettz
rem  本脚本 = 体检 + 按锁定版本补装缺失包（只补坏的，不动好的）。
rem
rem  不需要管理员权限；需要能访问 PyPI 镜像（默认清华源）。
rem ============================================================

echo.
echo [env] 解释器：%PY%
"%PY%" -V
if errorlevel 1 (
  echo [env] 解释器不可用：先修 .venv\pyvenv.cfg（home/executable 指向已安装的 Python 3.13）
  pause
  exit /b 1
)

echo.
echo [env] 体检 + 自愈 ...
"%PY%" -X utf8 "%BASE%tools\env_doctor.py" --repair
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" echo [env] ✅ 运行环境健康，计划任务可以正常 import pandas 了。
if "%RC%"=="2" echo [env] ❌ 仍有缺口（见上方 ❌ 行）—— 把这段输出发我。
if "%RC%"=="3" echo [env] ❌ 自愈失败（pip 非零退出）—— 多为网络/磁盘问题，见上方 pip 输出。
echo [env] 报告：%BASE%logs\env_doctor_latest.json
echo.
pause
exit /b %RC%
