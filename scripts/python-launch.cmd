@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONPATH="
set "PYTHONHOME="
set "PYTHONNOUSERSITE=1"
set "ES_PY="
for /f "delims=" %%P in ('%SystemRoot%\System32\where.exe python.exe 2^>nul') do if not defined ES_PY call :check "%%P"
if not defined ES_PY for /f "delims=" %%P in ('py -3 -I -c "import sys; print(sys.executable)" 2^>nul') do if not defined ES_PY call :check "%%P"
if not defined ES_PY for /d %%P in ("%USERPROFILE%\AppData\Local\Programs\Python\Python3*" "%ProgramFiles%\Python3*") do if not defined ES_PY call :check "%%~fP\python.exe"
if not defined ES_PY goto missing
for %%P in ("%ES_PY%") do set "PATH=%%~dpP;%PATH%"
"%ES_PY%" -B %*
exit /b %ERRORLEVEL%
:check
if not exist "%~1" exit /b 0
for %%D in ("%~dp1.") do if /i "%%~nxD"=="WindowsApps" exit /b 0
"%~1" -I -c "import sys; sys.exit(sys.version_info[:2] < (3,11))" >nul 2>nul
if not errorlevel 1 set "ES_PY=%~1"
exit /b 0
:missing
echo Python 3.11+ required for automated exams.
echo https://www.python.org/downloads/windows/
echo No installation needed for the quick test. Open Start-Here.html.
if /i "%~1"=="scripts\first_run.py" if /i "%~2"=="--menu" (
    echo [1] Open quick test   [2] Python official downloads   [3] Exit
    choice /c 123 /n
    if errorlevel 3 exit /b 15
    if errorlevel 2 (
        start "" "https://www.python.org/downloads/windows/"
    ) else (
        start "" "Start-Here.html"
    )
    exit /b 0
)
exit /b 15
