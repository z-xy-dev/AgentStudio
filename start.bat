@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

REM ------------------------------------------------------------
REM Python discovery order (no machine-specific paths):
REM   1) AGENTSTUDIO_PYTHON environment variable
REM   2) .venv\Scripts\python.exe next to this script
REM   3) first python.exe on PATH that actually has "flask"
REM      (machines often have several pythons; the first one
REM       on PATH is not always the usable one)
REM ------------------------------------------------------------

set "PYTHON_PATH="

if defined AGENTSTUDIO_PYTHON (
  if exist "%AGENTSTUDIO_PYTHON%" set "PYTHON_PATH=%AGENTSTUDIO_PYTHON%"
)

if not defined PYTHON_PATH (
  if exist "%~dp0.venv\Scripts\python.exe" set "PYTHON_PATH=%~dp0.venv\Scripts\python.exe"
)

if not defined PYTHON_PATH (
  for /f "delims=" %%P in ('where python.exe 2^>nul') do (
    if not defined PYTHON_PATH (
      "%%P" -c "import flask" >nul 2>&1
      if not errorlevel 1 set "PYTHON_PATH=%%P"
    )
  )
)

if not defined PYTHON_PATH (
  echo [ERROR] No usable Python interpreter was found.
  echo         Looked for: AGENTSTUDIO_PYTHON, .venv\Scripts\python.exe,
  echo                     python.exe on PATH with "flask" installed.
  echo         Fix:  python -m pip install -r requirements.txt
  echo         Or:   set AGENTSTUDIO_PYTHON=C:\path\to\python.exe
  pause
  exit /b 1
)

echo Using interpreter: %PYTHON_PATH%

REM Final guard: never print "Server started" for a broken interpreter.
"%PYTHON_PATH%" -c "import flask" >nul 2>&1
if errorlevel 1 (
  echo [ERROR] flask is not installed for this python:
  echo         %PYTHON_PATH%
  echo         Fix:  "%PYTHON_PATH%" -m pip install -r requirements.txt
  pause
  exit /b 1
)

REM ------------------------------------------------------------
REM Free port 8999 -- but only kill it when the holder IS a
REM python.exe (an old AgentStudio instance). Anything else is
REM reported and left untouched.
REM ------------------------------------------------------------
for /f "tokens=5" %%a in ('netstat -ano 2^>nul ^| findstr ":8999" ^| findstr "LISTENING"') do (
  set "PID=%%a"
  for /f "tokens=1" %%n in ('tasklist /FI "PID eq !PID!" /NH /FO TABLE 2^>nul') do (
    if /i "%%n"=="python.exe" (
      echo Stopping old AgentStudio server ^(PID !PID!^)
      taskkill /F /PID !PID! >nul 2>&1
    ) else (
      echo [WARN] Port 8999 is held by a non-python process ^(PID !PID! / %%n^). Left untouched.
      echo        Details:  python builtin_skills\port-doctor\scripts\port_doctor.py query 8999
    )
  )
)

ping -n 2 127.0.0.1 >nul

REM ------------------------------------------------------------
REM Large-project indexing limits (50K+ files / 500K+ lines)
REM ------------------------------------------------------------
set "AGENTSTUDIO_INDEX_MAX_FILES=100000"
set "AGENTSTUDIO_INDEX_MAX_CHUNKS=300000"
set "AGENTSTUDIO_INDEX_SCAN_LIMIT=500000"
set "AGENTSTUDIO_EMB_MAX_CHUNKS=80000"

echo Starting Agent Studio...
start "Agent Studio Server" "%PYTHON_PATH%" run_with_log.py
ping -n 5 127.0.0.1 >nul
echo Server started. Opening browser at http://localhost:8999
echo Log file: log\server_YYYYMMDD.log in the project folder
echo            ^(also printed live in the server window^)
start "" http://localhost:8999
echo To stop: close the "Agent Studio Server" window.
pause
