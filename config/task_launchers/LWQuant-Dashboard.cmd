@echo off
title LWQuant - LWQuant-Dashboard
chcp 65001 >nul
cd /d "D:\DEEPSEEK\DSHQuant"
set "DSQ_TASK=LWQuant-Dashboard"
"D:\DEEPSEEK\DSHQuant\.venv\Scripts\python.exe" "D:\DEEPSEEK\DSHQuant\data\task_run.py" --task "LWQuant-Dashboard" --script "D:\DEEPSEEK\DSHQuant\tools\dashboard.py" --source scheduled -- "--out" "logs/dashboard.html"
