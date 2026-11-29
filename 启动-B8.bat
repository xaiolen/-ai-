@echo off
chcp 65001 >nul
set "APP=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%APP%scripts\start_b8.ps1" -Root "%APP%."
