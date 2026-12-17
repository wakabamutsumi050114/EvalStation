@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONPATH="
set "PYTHONHOME="
set "PYTHONNOUSERSITE=1"
set "ES_PY="
set "ES_MINOR=11"
if /i "%~1"=="scripts\evalstation.py" if /i "%~2"=="--try-offline" set "ES_MINOR=8"
if exist "runtime\python" (
    if not exist "runtime\python\python.exe" goto broken
    if not exist "runtime\python\python314._pth" goto broken
    if not exist "runtime\python\python314.zip" goto broken
    set "ES_PY=%CD%\runtime\python\python.exe"
    goto run
)
for /f "delims=" %%P in ('%SystemRoot%\System32\where.exe python.exe 2^>nul') do if not defined ES_PY call :check "%%P"
if not defined ES_PY for /f "delims=" %%P in ('py -3 -I -c "import sys; print(sys.executable)" 2^>nul') do if not defined ES_PY call :check "%%P"
if not defined ES_PY for /d %%P in ("%USERPROFILE%\AppData\Local\Programs\Python\Python3*" "%ProgramFiles%\Python3*") do if not defined ES_PY call :check "%%~fP\python.exe"
if not defined ES_PY goto missing
:run
for %%P in ("%ES_PY%") do set "PATH=%%~dpP;%PATH%"
"%ES_PY%" -X utf8 -B %*
exit /b %ERRORLEVEL%
:check
if not exist "%~1" exit /b 0
for %%D in ("%~dp1.") do if /i "%%~nxD"=="WindowsApps" exit /b 0
"%~1" -I -c "import sys; sys.exit(sys.version_info[:2] < (3,%ES_MINOR%))" >nul 2>nul
if not errorlevel 1 set "ES_PY=%~1"
exit /b 0
:broken
echo {"passed":false,"error":"runtime_incomplete","next":"Extract the full Windows x64 portable ZIP into a new folder."}
exit /b 16
:missing
if /i "%~1"=="scripts\starter.py" (
    echo {"passed":false,"error":"python_missing","next":"Get the Windows x64 portable ZIP or open Start-Here.html"}
    if "%~2"=="" start "" "Start-Here.html"
    exit /b 15
)
if "%ES_MINOR%"=="8" (
    echo Offline CLI needs Python 3.8+. For browser scoring, open Start-Here.html.
    exit /b 15
)
echo Python 3.11+ required for API and sandbox modes only.
echo https://www.python.org/downloads/windows/
echo No installation needed for the quick test. Open Start-Here.html.
if /i "%~1"=="scripts\first_run.py" if /i "%~2"=="--menu" (
    echo [1] Start now in browser   [2] Python downloads   [3] Exit   [D] Offline demo ^(Python 3.8+^)
    choice /c 123D /n
    if errorlevel 5 exit /b 15
    if errorlevel 4 goto offline
    if errorlevel 3 exit /b 15
    if errorlevel 2 (
        start "" "https://www.python.org/downloads/windows/"
    ) else (
        start "" "Start-Here.html"
    )
    exit /b 0
)
exit /b 15
:offline
call Try-Offline.cmd
exit /b %ERRORLEVEL%
