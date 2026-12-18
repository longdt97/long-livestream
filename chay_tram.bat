@echo off
setlocal
cd /d "%~dp0"
title Long LiveStream - Tram phat
if not exist "tools\ffmpeg.exe" (
  echo [!] Chua co tools\ffmpeg.exe va tools\ffprobe.exe - xem tools\HUONG_DAN_FFMPEG.txt
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" call :mkvenv || exit /b 1
echo Tram phat dang chay. Dong cua so nay KHONG lam dung live (ffmpeg chay rieng).
echo Muon dung luong: bam Dung tren trang dieu khien. Mo lai cua so nay: tram tu nhan lai cac luong.
".venv\Scripts\python.exe" run.py agent --data data_agent %*
pause
goto :eof

:mkvenv
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
%PY% --version >nul 2>nul || (echo Chua cai Python 3. Tai tai https://www.python.org/downloads/ va tick "Add python.exe to PATH". & pause & exit /b 1)
echo Lan dau: dang cai thu vien, vui long doi...
%PY% -m venv .venv || (pause & exit /b 1)
".venv\Scripts\python.exe" -m pip install -q --upgrade pip
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt || (pause & exit /b 1)
exit /b 0
