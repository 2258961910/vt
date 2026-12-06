@echo off
rem ---------------------------------------------------------------------------
rem Launch the GUI. On first run the environment is created via setup.bat.
rem Set VT_PYTHON beforehand to use another interpreter (e.g. an existing venv).
rem ---------------------------------------------------------------------------
setlocal
cd /d "%~dp0"

set "PY=%VT_PYTHON%"
if not defined PY set "PY=%~dp0.venv\Scripts\python.exe"

if not exist "%PY%" (
    echo [run] no environment yet - preparing it first ^(one time, needs internet^)
    call "%~dp0setup.bat"
    if errorlevel 1 exit /b 1
)

if not exist "%PY%" (
    echo [ERROR] environment still missing: %PY%
    pause
    exit /b 1
)

"%PY%" -m vt.gui %*
set "RC=%errorlevel%"
if not "%RC%"=="0" (
    echo.
    echo [ERROR] GUI exited with code %RC% - see the messages above.
    pause
)
exit /b %RC%
