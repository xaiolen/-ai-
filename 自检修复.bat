@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem 小莹急救入口：优先用独立体检器（不依赖主程序源码），
rem Python 都坏了才退回随包修复补丁。
if exist "小莹AI-自检修复.exe" (
    start "" "小莹AI-自检修复.exe"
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
if exist "repair\小莹AI-修复补丁.exe" (
    start "" "repair\小莹AI-修复补丁.exe"
    exit /b 0
)
echo 找不到小莹安装文件，请重新解压完整安装包，或联系发包人。
pause
