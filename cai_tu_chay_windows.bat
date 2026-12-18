@echo off
setlocal
cd /d "%~dp0"
net session >nul 2>&1 || (echo Hay chuot phai vao file nay - chon "Run as administrator". & pause & exit /b 1)
set "WHAT=%~1"
if "%WHAT%"=="" set "WHAT=tram"
if /i "%WHAT%"=="panel" (
  set "TN=Long LiveStream Panel"
  set "BAT=panel_nen.bat"
) else (
  set "TN=Long LiveStream Tram"
  set "BAT=tram_nen.bat"
)
if not exist ".venv\Scripts\python.exe" (echo Hay chay chay_tram.bat hoac chay_panel.bat mot lan truoc. & pause & exit /b 1)
if /i not "%WHAT%"=="panel" if not exist "data_agent\agent.json" (echo Hay chay lenh ket noi tram (chay_tram.bat --panel ...) mot lan truoc. & pause & exit /b 1)
echo Dong cac cua so chay_tram.bat / chay_panel.bat dang mo truoc khi tiep tuc.
pause
schtasks /Create /F /SC ONSTART /RU SYSTEM /RL HIGHEST /TN "%TN%" /TR "\"%~dp0%BAT%\"" || (pause & exit /b 1)
schtasks /Run /TN "%TN%" >nul
echo.
echo Xong! "%TN%" da chay nen va se tu chay moi khi VPS khoi dong lai.
echo Go bo: schtasks /Delete /TN "%TN%" /F
pause
