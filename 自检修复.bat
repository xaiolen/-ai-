@echo off
setlocal
cd /d "%~dp0"

rem Keep this file ASCII-only. Windows cmd parses .bat with the OEM code page;
rem non-ASCII text here would break the if/start blocks below.
rem The installer ships these two helpers under ASCII names on purpose.

if exist "XiaoyingAI-SelfCheck.exe" (
    start "" "XiaoyingAI-SelfCheck.exe"
    exit /b 0
)
if exist "doctor.exe" (
    start "" "doctor.exe"
    exit /b 0
)
if exist "py\pythonw.exe" (
    start "" "py\pythonw.exe" "doctor.py"
    exit /b 0
)
if exist "py\python.exe" (
    start "" "py\python.exe" "doctor.py"
    exit /b 0
)
if exist "repair\XiaoyingAI-Patch.exe" (
    start "" "repair\XiaoyingAI-Patch.exe"
    exit /b 0
)
echo Cannot find the Xiaoying installation files. Reinstall the package or contact the maintainer.
pause
exit /b 1
