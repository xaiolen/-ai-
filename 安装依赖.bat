@echo off
setlocal
cd /d "%~dp0"
set PY=python
if exist "py\python.exe" set PY=py\python.exe
echo Interpreter: %PY%
%PY% -m pip install --upgrade pip
%PY% -m pip install -r requirements.txt
echo.
echo Done. Optional: %PY% -m pip install rpaframework
pause
