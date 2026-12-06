@echo off
REM LWQuant-TdxApiGateway — 登录/开机时确保 tdx-api 网关（127.0.0.1:8080）在线
REM
REM 背景（2026-12-06）：已接入上游 github.com/oficcejo/tdx-api 的预编译 web/server.exe，
REM 实测 9/9 端点可用（五档盘口、日K、分时、逐笔、交易日、代码表、指数）。
REM 它是常驻进程：机器重启后 8080 不再监听，params 里的 enabled=true 会「静默失效」
REM （系统自动降级到其它源、不报错，但五档盘口这类独有能力就没了）。
REM
REM 本启动器只做一件事：没在跑就拉起来，已在跑就立刻退出（幂等）。
REM 就绪判定与日志都在 scripts\ensure_tdxapi_gateway.py（首次启动约 40~95 秒）。
cd /d D:\DEEPSEEK\DSHQuant
D:\DEEPSEEK\DSHQuant\.venv\Scripts\python.exe -X utf8 D:\DEEPSEEK\DSHQuant\scripts\ensure_tdxapi_gateway.py
exit /b %errorlevel%
