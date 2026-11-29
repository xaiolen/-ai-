@echo off
setlocal
cd /d "%~dp0"
title Xiaoying RPA Studio

rem Prefer the portable Python shipped in .\py  (no system install needed)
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
echo Portable python folder "py" not found.
echo Re-extract the whole package, or install Python 3.10+ with "Add to PATH".
echo https://www.python.org/downloads/windows/
pause
exit /b
