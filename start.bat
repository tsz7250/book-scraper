@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Scraper Launcher
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

set "PYTHON_EXE=python"
if exist ".venv\Scripts\python.exe" set "PYTHON_EXE=.venv\Scripts\python.exe"

"%PYTHON_EXE%" cli_interface.py

echo.
pause