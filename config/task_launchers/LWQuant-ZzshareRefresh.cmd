@echo off
REM LWQuant-ZzshareRefresh — 每日收盘后刷新「自在量化」探活与多源效率基准
REM 时间 18:45：在 18:30 主系统全链之后、19:15 消费因子池之前，不打断既有链条。
REM 说明：日志与执行顺序都在 scripts\refresh_zzshare_cache.py 里（cmd 级重定向在本机会挂起）。
cd /d "D:\DEEPSEEK\DSHQuant"
"D:\DEEPSEEK\DSHQuant\.venv\Scripts\python.exe" -X utf8 "D:\DEEPSEEK\DSHQuant\scripts\refresh_zzshare_cache.py" --quiet
exit /b %errorlevel%
