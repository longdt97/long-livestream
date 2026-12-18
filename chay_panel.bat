@echo off
setlocal
cd /d "%~dp0"
title Long LiveStream - Trang dieu khien
call :venv || goto :eof
echo Trang dieu khien dang chay. Mo trinh duyet: http://localhost:8800
echo (Dong cua so nay = tat trang dieu khien. Cac luong tren tram van chay.)
".venv\Scripts\python.exe" run.py panel --port 8800 --data data_panel
pause
goto :eof

:venv
if exist ".venv\Scripts\python.exe" exit /b 0
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
%PY% --version >nul 2>nul || (echo Chua cai Python 3. Tai tai https://www.python.org/downloads/ va tick "Add python.exe to PATH". & pause & exit /b 1)
echo Lan dau: dang cai thu vien, vui long doi...
%PY% -m venv .venv || (pause & exit /b 1)
".venv\Scripts\python.exe" -m pip install -q --upgrade pip
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt || (pause & exit /b 1)
exit /b 0
