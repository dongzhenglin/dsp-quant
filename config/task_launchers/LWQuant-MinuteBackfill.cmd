@echo off
title LWQuant · LWQuant-MinuteBackfill · 启动中
echo [launcher] LWQuant · LWQuant-MinuteBackfill · 正在启动（Python 输出将逐行显示在下方）...
chcp 65001 >nul
cd /d "D:\DEEPSEEK\DSHQuant"
set "LWQUANT_CACHE_DIR=D:\DEEPSEEK\DSHQuant\data"
set "DSQ_RAW_ARCHIVE=%DSQ_RAW_ARCHIVE%"
if not defined DSQ_RAW_ARCHIVE set "DSQ_RAW_ARCHIVE=1"
set "DSQ_TASK=LWQuant-MinuteBackfill"
"D:\DEEPSEEK\DSHQuant\.venv\Scripts\python.exe" "D:\DEEPSEEK\DSHQuant\data\task_run.py" --task "LWQuant-MinuteBackfill" --script "D:\DEEPSEEK\DSHQuant\data\minute_backfill_astock.py" --source scheduled -- "--workers" "14"
