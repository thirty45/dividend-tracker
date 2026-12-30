@echo off
setlocal
cd /d "%~dp0"
set "PYTHON=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if exist "%PYTHON%" (
  "%PYTHON%" preview.py
) else (
  where py >nul 2>nul
  if errorlevel 1 (python preview.py) else (py -3 preview.py)
)
if errorlevel 1 pause
