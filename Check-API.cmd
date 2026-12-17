@echo off
setlocal
cd /d "%~dp0" || exit /b 1
title EvalStation v0.2.0-beta.1 - Check-API
call scripts\python-launch.cmd tests\test_api69.py
set "result=%ERRORLEVEL%"
pause
exit /b %result%
