@echo off
setlocal
cd /d "%~dp0"
title Xiaoying AI - Fetch Runtime Assets

rem Keep this file ASCII-only: non-ASCII text can break cmd parsing on GBK locales.

echo.
echo Checking runtime assets (Ollama, models, WebView2, Playwright, portable Python, MiniMind weights)
echo.
if exist "py\python.exe" (
  "py\python.exe" fetch_assets.py
  exit /b
)

echo Portable Python is not here yet, fetching it first...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap_runtime.ps1" -Package py
if exist "py\python.exe" (
  "py\python.exe" fetch_assets.py
) else (
  echo Download failed. Check the network and try again.
  pause
)
exit /b
