@echo off
setlocal
cd /d "%~dp0" || exit /b 1
title EvalStation v0.2.0-beta.1 - Prepare ARC
call scripts\python-launch.cmd scripts\prepare_arc.py
set "result=%ERRORLEVEL%"
pause
exit /b %result%
