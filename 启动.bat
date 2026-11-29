@echo off
setlocal
cd /d "%~dp0"
title Xiaoying RPA Studio

rem Keep this file ASCII-only. Windows cmd parses .bat with the OEM code page,
rem and non-ASCII lines here can break the if/start blocks below.

if exist "py\pythonw.exe" (
  start "" "py\pythonw.exe" run.py
  exit /b
)

echo.
echo [First run] Fetching the Python runtime (~180 MB). Keep the network connected.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap_runtime.ps1" -Package py
if exist "py\pythonw.exe" (
  start "" "py\pythonw.exe" run.py
  exit /b
)

where python >nul 2>&1
if errorlevel 1 goto nopython

python -c "import PIL,mss,pyautogui,pytesseract,robot,openpyxl" >nul 2>&1
if errorlevel 1 (
  echo First run: installing dependencies, please wait...
  python -m pip install -r requirements.txt
)
python run.py
pause
exit /b

:nopython
echo.
echo Python runtime was not fetched (network blocked or too slow).
echo Retry: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\bootstrap_runtime.ps1 -Package py
echo Or install Python 3.10+ and check "Add to PATH".
pause
exit /b
