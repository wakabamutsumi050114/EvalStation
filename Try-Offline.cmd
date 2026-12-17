@echo off
setlocal
title EvalStation v0.2.0-beta.1 - Offline
cd /d "%~dp0" || exit /b 1
call scripts\python-launch.cmd scripts\evalstation.py --try-offline %*
set "result=%ERRORLEVEL%"
if /i "%~1"=="--json" exit /b %result%
if "%result%"=="15" (
    echo Opening the browser edition. Click the demo button to score a sample.
    start "" "%~dp0Start-Here.html"
    exit /b 15
)
pause
exit /b %result%
