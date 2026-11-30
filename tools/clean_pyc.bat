@echo off
cd /d "%~dp0.."
if exist __pycache__ rd /s /q __pycache__
if exist xiaoying\__pycache__ rd /s /q xiaoying\__pycache__
if exist docs\cockpit\__pycache__ rd /s /q docs\cockpit\__pycache__
exit /b 0
