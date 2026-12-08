@echo off
cd /d "%~dp0"
call venv\Scripts\activate.bat
python watcher.py --get-chat-id
pause
