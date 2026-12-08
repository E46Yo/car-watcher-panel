@echo off
cd /d "%~dp0"
echo Setting up Car Watcher...
python --version >nul 2>&1
if errorlevel 1 (
  echo.
  echo Python isn't installed. Get it from https://www.python.org/downloads/
  echo IMPORTANT: tick "Add python.exe to PATH" on the first install screen.
  pause
  exit /b 1
)
python -m venv venv
call venv\Scripts\activate.bat
python -m pip install --upgrade pip >nul
pip install -r requirements.txt
echo.
echo Done. Next: fill in config.yaml, then double-click test.bat
pause
