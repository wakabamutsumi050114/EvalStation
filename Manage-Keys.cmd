@echo off
setlocal
cd /d "%~dp0" || exit /b 1
title EvalStation v0.2.0-beta.1 - Manage-Keys
call scripts\python-launch.cmd scripts\manage_keys.py
set "result=%ERRORLEVEL%"
pause
exit /b %result%
