@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
title EvalStation v0.2.0-beta.1
call scripts\python-launch.cmd scripts\starter.py %*
set "result=%ERRORLEVEL%"
if "%~1"=="" if not "%result%"=="0" pause
exit /b %result%
