@echo off
setlocal
cd /d "%~dp0" || exit /b 1
title EvalStation v0.1.0-beta.1 - Start
call scripts\python-launch.cmd scripts\evalstation.py --models
set "result=%ERRORLEVEL%"
if not "%result%"=="0" pause
exit /b %result%
