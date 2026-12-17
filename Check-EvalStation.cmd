@echo off
setlocal
cd /d "%~dp0" || exit /b 1
title EvalStation v0.2.0-beta.1 - Check
call scripts\python-launch.cmd scripts\evalstation.py --self-check
set "result=%ERRORLEVEL%"
if "%result%"=="0" (echo PASS) else (echo CHECK FAILED - run Setup-EvalStation.cmd)
pause
exit /b %result%
