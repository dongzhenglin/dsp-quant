@echo off
setlocal
rem ============================================================
rem  R357 (2026-10-20): retime the evening chain to after 19:00.
rem  ASCII-ONLY ON PURPOSE: cmd.exe reads this file with the system
rem  ANSI code page; the repo path contains CJK, so no literal paths
rem  are used here. %~dp0 resolves the repo root from this file.
rem  Uses schtasks /Change /ST (in-place retime): it does NOT delete
rem  the task, does NOT reset Last Run Time/Result, and does NOT kill
rem  a running instance. Settings (StartWhenAvailable etc.) untouched.
rem ============================================================
cd /d "%~dp0"
set "LOG=%~dp0logs\apply_r357_schtasks.log"
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%~dp0logs" mkdir "%~dp0logs"
echo ==== R357 apply start %DATE% %TIME% ==== > "%LOG%"

echo [1/4] backups + cleanup >> "%LOG%" 2>&1
copy /y "%~dp0config\tasks.yaml" "%~dp0config\tasks.yaml.bak-r357" >> "%LOG%" 2>&1
copy /y "%~dp0config\tasks.yaml.example" "%~dp0config\tasks.yaml.example.bak-r357" >> "%LOG%" 2>&1
if exist "%~dp0config\_probe_write.txt" del /q "%~dp0config\_probe_write.txt" >> "%LOG%" 2>&1

echo [2/4] retime 21 tasks (schtasks /Change /ST) >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-TushareInc" /ST 19:05 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-AfterCloseScan" /ST 19:10 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-FactorArchive" /ST 19:15 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-AuctionSignal" /ST 19:20 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-AdataHotRank" /ST 19:40 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-AdataNorthFlow" /ST 19:41 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-IndexValuation" /ST 19:45 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-WufuCache" /ST 19:50 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-MinuteBackfill" /ST 19:55 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-DailyPipeline" /ST 20:05 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-TickCollect" /ST 20:15 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-PositionRisk" /ST 20:20 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-EtfMap" /ST 20:35 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-FactorDaily" /ST 20:50 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-FactorLifecycle" /ST 21:05 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-CrowdingCache" /ST 21:20 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-BreadthSentimentCache" /ST 21:21 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-FactorPoolPublish" /ST 21:50 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-FactorCorr" /ST 21:55 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-DimSnapshot" /ST 22:00 >> "%LOG%" 2>&1
schtasks /Change /TN "LWQuant-LakeMatrix" /ST 22:05 >> "%LOG%" 2>&1

echo [3/4] spot check >> "%LOG%" 2>&1
schtasks /Query /TN "LWQuant-DailyPipeline" /FO LIST /V >> "%LOG%" 2>&1
schtasks /Query /TN "LWQuant-EtfMap" /FO LIST /V >> "%LOG%" 2>&1
schtasks /Query /TN "LWQuant-LakeMatrix" /FO LIST /V >> "%LOG%" 2>&1

echo [4/4] registry status >> "%LOG%" 2>&1
"%PY%" -X utf8 "%~dp0scripts\install_tasks.py" --status >> "%LOG%" 2>&1

echo ==== R357 apply done %DATE% %TIME% ==== >> "%LOG%" 2>&1
exit /b 0
