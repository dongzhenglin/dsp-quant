@echo off
chcp 65001 >nul
title DSHQuant 一键修复：计划任务注册 + DevDriver 电源/触发设置
setlocal
set "BASE=%~dp0"
set "PY=%BASE%.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

rem ============================================================
rem  这两件事都需要管理员（实测均报 Access is denied）：
rem    (1) 注册计划任务    -- schtasks /Create
rem    (2) 改 DevDriver 设置 -- Set-ScheduledTask
rem  原因：本机是笔记本，DevDriver 原带
rem    DisallowStartIfOnBatteries=True / StopIfGoingOnBatteries=True
rem    StartWhenAvailable=False / MultipleInstances=IgnoreNew
rem    => 巡检轮次会被电源条件中断、被实例策略拒绝、错过的触发不补跑。
rem  非管理员双击本脚本会自动申请 UAC（同意后继续）。
rem ============================================================
net session >nul 2>&1
if errorlevel 1 (
  echo [i] 需要管理员权限，正在申请 UAC ... 请在弹窗里点"是"
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

cd /d "%BASE%"
echo ============================================================
echo   DSHQuant 一键修复（管理员模式）  %date% %time%
echo ============================================================

echo [1/3] 注册计划任务（幂等，共 28 个；缺的 4 个会被补上）
"%PY%" -X utf8 scripts\install_tasks.py --install
echo.
echo [2/3] 解除 DevDriver 电源限制 + 开启补跑 + 实例策略改 Queue
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { $s=(Get-ScheduledTask -TaskName 'LWQuant-DevDriver').Settings; $s.DisallowStartIfOnBatteries=$false; $s.StopIfGoingOnBatteries=$false; $s.StartWhenAvailable=$true; $s.MultipleInstances='Queue'; $null=Set-ScheduledTask -TaskName 'LWQuant-DevDriver' -Settings $s -ErrorAction Stop; Write-Host '  OK 设置已写入' } catch { Write-Host ('  X 失败: ' + $_.Exception.Message) }"
echo.
echo [3/3] 校验
"%PY%" -X utf8 scripts\install_tasks.py --status
echo.
echo --- DevDriver 当前设置（期望 两个 Batteries=False / StartWhenAvailable=True / Queue）---
powershell -NoProfile -Command "(Get-ScheduledTask -TaskName 'LWQuant-DevDriver').Settings | Select-Object DisallowStartIfOnBatteries,StopIfGoingOnBatteries,StartWhenAvailable,MultipleInstances | Format-List"
echo.
echo 完成。门户「今日要点 - 系统健康」在下一次健康扫描后应转为全绿。
pause
