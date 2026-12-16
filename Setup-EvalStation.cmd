@echo off
setlocal
cd /d "%~dp0" || exit /b 1
title EvalStation v0.1.0-beta.1 - Setup
call scripts\python-launch.cmd scripts\first_run.py --menu
set "result=%ERRORLEVEL%"
if not "%result%"=="0" pause
exit /b %result%
