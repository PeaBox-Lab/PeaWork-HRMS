@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title PeaWork HRMS Setup
color 0A
echo ============================================================
echo                 PeaWork Windows Setup
echo ============================================================
echo.

where py >nul 2>nul
if !errorlevel!==0 (
  set "PYTHON=py"
) else (
  where python >nul 2>nul
  if errorlevel 1 goto :no_python
  set "PYTHON=python"
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/5] Creating the private Python environment...
  "!PYTHON!" -m venv .venv
  if errorlevel 1 goto :failed
) else (
  echo [1/5] Existing Python environment found.
)

echo [2/5] Installing or updating required libraries...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" -m pip install -r requirements\v2.txt
if errorlevel 1 goto :failed

echo [3/5] Applying database migrations...
".venv\Scripts\python.exe" -m alembic upgrade head
if errorlevel 1 goto :failed

echo [4/5] Creating the desktop launcher...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\create_desktop_shortcut.ps1"
if errorlevel 1 goto :failed

echo [5/5] Starting PeaWork in the background...
"%WINDIR%\System32\wscript.exe" "%~dp0scripts\launch_peawork.vbs"
if errorlevel 1 goto :failed

echo.
echo Setup completed. PeaWork is running at http://127.0.0.1:8090
echo Use the "PeaWork HRMS" desktop shortcut to start it again.
echo Use "PeaWork HRMS - Stop" to stop the background server.
echo The server runs with no visible console window.
echo.
start "" powershell -NoProfile -Command "Start-Sleep -Seconds 3; Start-Process 'http://127.0.0.1:8090'"
exit /b 0

:no_python
color 0C
echo ERROR: Python was not found.
echo Install Python 3.12 from python.org and enable "Add Python to PATH",
echo then run install.bat again.
goto :hold

:failed
color 0C
echo.
echo ERROR: PeaWork setup did not complete.
echo Review the messages above, correct the problem, and run install.bat again.

:hold
echo.
pause
exit /b 1
