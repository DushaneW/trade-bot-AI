@echo off
rem Double-click to start Quorum on Windows. Keep this window open while Quorum runs.
setlocal
cd /d "%~dp0"

fc /b requirements.txt .venv\installed.txt >nul 2>nul
if errorlevel 1 (
  echo Quorum's packages are missing or out of date. Running the installer first.
  call "%~dp0install.bat"
  if errorlevel 1 exit /b 1
)

title Quorum
".venv\Scripts\python.exe" run.py %*
if errorlevel 1 pause
