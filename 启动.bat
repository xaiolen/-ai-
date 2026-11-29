@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title Xiaoying RPA Studio

rem 安装包瘦身后便携 Python 不再随包，缺了先从仓库拉一次（约 180MB），之后一直在本机
if exist "py\pythonw.exe" (
  start "" "py\pythonw.exe" run.py
  exit /b
)

echo.
echo [首次运行] 正在获取 Python 运行环境，约 180MB，请保持网络畅通...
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
echo Python 运行环境没取到（网络不通或被拦截）。
echo 可以重跑：scripts\bootstrap_runtime.ps1 -Package py
echo 或自己装 Python 3.10+ 并勾选 Add to PATH。
pause
exit /b
