@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 小莹 AI · 补取运行资源

echo.
echo 正在检查运行资源（Ollama、模型、WebView2、Playwright、便携 Python、MiniMind 权重）
echo.
if exist "py\python.exe" (
  "py\python.exe" fetch_assets.py
  exit /b
)

echo 便携 Python 还没取到，先下载 Python 环境...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap_runtime.ps1" -Package py
if exist "py\python.exe" (
  "py\python.exe" fetch_assets.py
) else (
  echo 下载失败，请检查网络后重试。
  pause
)
exit /b
