@echo off
setlocal
title Relay - Private Phone Access (Tailscale Serve)
cd /d "%~dp0"

set "TS_EXE=tailscale"
where tailscale >nul 2>&1
if not errorlevel 1 goto ts_found

if exist "C:\Program Files\Tailscale\tailscale.exe" (
    set "TS_EXE=C:\Program Files\Tailscale\tailscale.exe"
    goto ts_found
)

echo Installing Tailscale via winget (approve Windows UAC prompt if asked)...
winget install --id Tailscale.Tailscale -e --accept-package-agreements --accept-source-agreements
if exist "C:\Program Files\Tailscale\tailscale.exe" (
    set "TS_EXE=C:\Program Files\Tailscale\tailscale.exe"
)

:ts_found
curl -s --max-time 1 http://127.0.0.1:8000/api/health >nul 2>&1
if errorlevel 1 (
    echo Starting Relay backend on 127.0.0.1:8000...
    start "" cmd /c start_relay.bat
    timeout /t 3 /nobreak >nul
)

echo Checking Tailscale connection...
"%TS_EXE%" status >nul 2>&1
if errorlevel 1 (
    echo Opening Tailscale login in browser...
    "%TS_EXE%" up
)

echo.
echo Enabling private Tailnet HTTPS proxy (tailnet-only, NOT public)...
"%TS_EXE%" serve --bg http://127.0.0.1:8000

echo.
echo ================================================================
echo  Your private Relay URL (accessible only to YOUR devices):
"%TS_EXE%" serve status
echo ================================================================
echo  On your phone:
echo  1. Install the Tailscale app and sign in with the SAME account.
echo  2. Open the https://...ts.net URL shown above in Chrome/Safari.
echo  3. Tap "Install App" (Android) or Share -> Add to Home Screen (iOS).
echo ================================================================
pause
