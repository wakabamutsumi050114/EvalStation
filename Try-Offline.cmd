@echo off
setlocal
cd /d "%~dp0" || exit /b 1
call scripts\python-launch.cmd scripts\evalstation.py --try-offline %*
set "result=%ERRORLEVEL%"
if /i not "%~1"=="--json" pause
exit /b %result%
