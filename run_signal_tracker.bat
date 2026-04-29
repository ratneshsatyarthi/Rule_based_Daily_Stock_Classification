@echo off
setlocal EnableExtensions EnableDelayedExpansion

REM Always run relative to this .bat location
cd /d "%~dp0"

REM Force console to UTF-8 (prevents UnicodeEncodeError on emojis)
chcp 65001 >nul

REM Force Python to use UTF-8 regardless of Windows defaults
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

set "VENV_DIR=.trackerEnv"
set "PY_SCRIPT=signal_tracker_final_updated.py"

if not exist "logs" mkdir "logs"

REM Timestamp for log file
for /f "tokens=1-3 delims=/.- " %%a in ("%date%") do (
  set "D1=%%a"
  set "D2=%%b"
  set "D3=%%c"
)
for /f "tokens=1-3 delims=:." %%a in ("%time%") do (
  set "T1=%%a"
  set "T2=%%b"
  set "T3=%%c"
)
set "T1=%T1: =0%"

set "LOG_FILE=logs\run_%D3%-%D2%-%D1%_%T1%-%T2%-%T3%.log"

echo ============================================================ > "%LOG_FILE%"
echo Start Time : %date% %time% >> "%LOG_FILE%"
echo Work Dir   : %cd% >> "%LOG_FILE%"
echo Script     : %PY_SCRIPT% >> "%LOG_FILE%"
echo Venv       : %VENV_DIR% >> "%LOG_FILE%"
echo ============================================================ >> "%LOG_FILE%"

if not exist "%PY_SCRIPT%" (
  echo ERROR: "%PY_SCRIPT%" not found in %cd%
  echo ERROR: "%PY_SCRIPT%" not found in %cd% >> "%LOG_FILE%"
  pause
  exit /b 1
)

if not exist "%VENV_DIR%\Scripts\python.exe" (
  echo ERROR: Venv python not found at "%VENV_DIR%\Scripts\python.exe"
  echo ERROR: Venv python not found at "%VENV_DIR%\Scripts\python.exe" >> "%LOG_FILE%"
  pause
  exit /b 1
)

if not exist "reports" mkdir "reports"

echo Using: "%VENV_DIR%\Scripts\python.exe" >> "%LOG_FILE%"
echo ------------------------------------------------------------ >> "%LOG_FILE%"

REM Run with explicit UTF-8 flags too (extra safe)
"%VENV_DIR%\Scripts\python.exe" -X utf8 "%PY_SCRIPT%" >> "%LOG_FILE%" 2>&1
set "ERR=%ERRORLEVEL%"

echo ------------------------------------------------------------ >> "%LOG_FILE%"
echo End Time   : %date% %time% >> "%LOG_FILE%"
echo Exit Code  : %ERR% >> "%LOG_FILE%"
echo ============================================================ >> "%LOG_FILE%"

if not "%ERR%"=="0" (
  echo.
  echo ❌ Signal Tracker failed (Exit Code: %ERR%).
  echo Open log:
  echo   %LOG_FILE%
  pause
  exit /b %ERR%
)

echo ✅ Done. Reports generated in "reports\".
exit /b 0
``