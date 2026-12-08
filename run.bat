@echo off
cd /d "%~dp0"
title Car Watcher - close this window to stop
call venv\Scripts\activate.bat
:loop
python watcher.py
if errorlevel 3 if not errorlevel 4 (
  echo Restarting after update...
  goto loop
)
pause
