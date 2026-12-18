@echo off
cd /d "%~dp0"
:loop
".venv\Scripts\python.exe" run.py panel --port 8800 --data data_panel
timeout /t 5 /nobreak >nul
goto loop
