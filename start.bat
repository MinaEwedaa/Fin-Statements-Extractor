@echo off
title Financial Statement Exporter
cd /d "%~dp0"

echo ==========================================================
echo           Financial Statement Exporter Launcher
echo ==========================================================
echo.
echo [1/2] Launching backend server...
echo [2/2] Opening frontend in your default browser...
echo.

python start.py

pause
