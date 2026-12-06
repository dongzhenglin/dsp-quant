@echo off
title LWQuant · LWQuant-IndexValuation · 启动中
echo [launcher] LWQuant · LWQuant-IndexValuation · 正在启动（Python 输出将逐行显示在下方）...
chcp 65001 >nul
cd /d "D:\DEEPSEEK\DSHQuant"
set "LWQUANT_CACHE_DIR=D:\DEEPSEEK\DSHQuant\data"
set "DSQ_RAW_ARCHIVE=%DSQ_RAW_ARCHIVE%"
if not defined DSQ_RAW_ARCHIVE set "DSQ_RAW_ARCHIVE=1"
set "DSQ_TASK=LWQuant-IndexValuation"
"D:\DEEPSEEK\DSHQuant\.venv\Scripts\python.exe" "D:\DEEPSEEK\DSHQuant\data\task_run.py" --task "LWQuant-IndexValuation" --script "D:\DEEPSEEK\DSHQuant\data\fetch_index_valuation.py" --source scheduled -- "--with-csi"
