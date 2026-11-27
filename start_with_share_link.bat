@echo off
title Financial Statement Exporter + ngrok Tunnel
cd /d "%~dp0"

echo ==========================================================
echo        Financial Statement Exporter + ngrok Tunnel
echo ==========================================================
echo.
echo Cleaning up any stale server on port 8000...
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8000 " ^| findstr "LISTENING"') do taskkill /F /PID %%a >nul 2>&1

echo Starting backend server on port 8000...
start "Backend Server" cmd /k "python app.py"

echo Waiting 2 seconds for server to initialize...
timeout /t 2 /nobreak >nul

echo Opening local frontend...
start "" http://127.0.0.1:8000

echo.
echo ==========================================================
echo Starting ngrok tunnel on port 8000...
echo Public URL: https://criteria-kindness-unfasten.ngrok-free.dev
echo ==========================================================
echo.
ngrok http 8000 --url https://criteria-kindness-unfasten.ngrok-free.dev

pause
