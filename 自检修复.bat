@echo off
setlocal
cd /d "%~dp0"

rem Keep this file ASCII-only. Windows cmd parses .bat with the OEM code page;
rem non-ASCII text here would break the if/start blocks below.

if exist "py\pythonw.exe" (
    start "" "py\pythonw.exe" "doctor.py"
    exit /b 0
)
if exist "py\python.exe" (
    start "" "py\python.exe" "doctor.py"
    exit /b 0
)
echo Cannot find py\python.exe here. Run this from the repository root (or fetch the runtime first).
pause
exit /b 1
