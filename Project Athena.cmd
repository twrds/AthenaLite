@echo off
rem Starts Project Athena on Windows. Double-click this file and keep its window
rem open while you use the app; closing the window stops Project Athena.
rem After an update the app stops with code 75 (or 76 when it needs new
rem packages); this file installs them while nothing is running and starts
rem the app again.

setlocal
cd /d "%~dp0"

net session >nul 2>&1
if %errorlevel%==0 (
  echo This window runs as administrator. Outlook cannot be reached from here.
  echo Close it and double-click Project Athena.cmd without "Run as administrator".
  pause
  exit /b 1
)

if not exist "venv\Scripts\python.exe" (
  echo Project Athena is not installed in this folder yet.
  echo See README.md, Run from source on Windows.
  pause
  exit /b 1
)

set ATHENA_LITE_LAUNCHER=1
set OPEN=

:run
"venv\Scripts\python.exe" app.py %OPEN% %*
set CODE=%errorlevel%
if "%CODE%"=="76" goto packages
if "%CODE%"=="75" goto again
exit /b %CODE%

:packages
echo Installing new packages...
"venv\Scripts\python.exe" -m pip install -r requirements.txt --disable-pip-version-check
if errorlevel 1 (
  echo The new packages could not be installed. Project Athena was not started.
  pause
  exit /b 1
)

:again
echo Starting the new version...
set OPEN=--no-open
goto run
