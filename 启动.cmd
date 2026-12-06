@echo off
REM DSHQuant launcher: bundled Python first, else repo venv, else system Python.
REM 2026-11-05: probe each candidate with a real import before using it --
REM a venv python.exe is only a redirector: if its base interpreter was
REM uninstalled or the account changed, it exits 103 and prints nothing
REM useful, and this script used to "start" nothing at all.
cd /d "%~dp0"
set "PY="

if exist "runtime\python\python.exe" set "PY=runtime\python\python.exe"
if not defined PY if exist "portable-py\Scripts\python.exe" set "PY=portable-py\Scripts\python.exe"
REM dev/clone: prefer repo venv (system Python often lacks numpy/pandas)
if not defined PY if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

if defined PY (
  "%PY%" -c "import sys" >nul 2>&1
  if errorlevel 1 (
    echo [launcher] "%PY%" is not runnable.
    echo [launcher] Its base interpreter is probably gone ^(uninstalled Python, or a different Windows account^).
    echo [launcher] Fix A: edit .venv\pyvenv.cfg -^> home / executable = an existing Python 3.13 folder
    echo [launcher] Fix B: delete .venv, recreate it, then: pip install -r requirements.txt
    set "PY="
  )
)

if not defined PY (
  python -c "import sys" >nul 2>&1
  if not errorlevel 1 set "PY=python"
)

if not defined PY (
  echo [launcher] No usable Python found.
  echo [launcher] Install Python 3.13:  winget install --id Python.Python.3.13 -e --scope user
  echo [launcher] Then run this file again.
  pause
  exit /b 1
)

echo [launcher] Python: %PY%
"%PY%" launcher.py
pause