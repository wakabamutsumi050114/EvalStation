@echo off
cd /d "%~dp0.."
python -B scripts\evalstation.py
if errorlevel 1 pause
