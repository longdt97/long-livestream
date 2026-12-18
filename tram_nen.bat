@echo off
cd /d "%~dp0"
:loop
".venv\Scripts\python.exe" run.py agent --data data_agent
if %errorlevel%==2 exit /b 2
timeout /t 5 /nobreak >nul
goto loop
