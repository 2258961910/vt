@echo off
rem ---------------------------------------------------------------------------
rem One-time environment setup: create .venv, install torch + requirements.
rem Text here stays ASCII on purpose: .bat files are parsed in the console code
rem page, so non-ASCII lines can turn into mojibake. All Chinese guidance is
rem printed by tools\bootstrap.py, which writes UTF-8 to the console safely.
rem ---------------------------------------------------------------------------
setlocal
cd /d "%~dp0"

set "BASE="
for %%C in ("py -3.12" "py -3.13" "py -3.11" "python" "py") do (
    if not defined BASE (
        %%~C -c "import sys; sys.exit(0 if sys.version_info>=(3,11) else 1)" >nul 2>&1
        if not errorlevel 1 set "BASE=%%~C"
    )
)

if not defined BASE (
    echo.
    echo [ERROR] Python 3.11 or newer was not found on PATH.
    echo         Download: https://www.python.org/downloads/
    echo         Tick "Add python.exe to PATH" during setup, then run setup.bat again.
    echo.
    pause
    exit /b 2
)

echo [setup] bootstrapping with: %BASE%
%BASE% "tools\bootstrap.py" %*
set "RC=%errorlevel%"
if not "%RC%"=="0" pause
exit /b %RC%
