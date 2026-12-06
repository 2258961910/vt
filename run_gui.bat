@echo off
cd /d "%~dp0"
set "PY=D:/Program Files\LiveTranslate-portable-v2026.08.17.1\LiveTranslate\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [ERROR] Python with PyQt6 not found:
  echo   %PY%
  echo Edit PY in this file to point at your interpreter.
  pause
  exit /b 1
)
"%PY%" -m vt.gui %*
