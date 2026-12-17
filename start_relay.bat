@echo off
setlocal
title Relay Server
cd /d "%~dp0"

curl -s --max-time 1 http://127.0.0.1:8000/api/health >nul 2>&1
if not errorlevel 1 (
    echo Relay is already running at http://127.0.0.1:8000
    start http://127.0.0.1:8000
    timeout /t 2 /nobreak >nul
    exit /b 0
)

curl -s --max-time 1 http://127.0.0.1:11434/api/tags >nul 2>&1
if errorlevel 1 (
    set "OLLAMA_BIN="
    where ollama >nul 2>&1 && set "OLLAMA_BIN=ollama"
    if not defined OLLAMA_BIN if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" set "OLLAMA_BIN=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
    if defined OLLAMA_BIN (
        echo Starting Ollama service...
        start "" /b "%OLLAMA_BIN%" serve >nul 2>&1
        timeout /t 2 /nobreak >nul
    )
)

set "PYTHON_EXE=python"
if exist ".venv\Scripts\python.exe" (
    set "PYTHON_EXE=.venv\Scripts\python.exe"
) else (
    where python >nul 2>&1
    if errorlevel 1 set "PYTHON_EXE=py -3"
)

echo Starting Relay server at http://127.0.0.1:8000 ...
echo Keep this window open while using Relay. Press Ctrl+C to stop.
start "" cmd /c "timeout /t 2 /nobreak >nul && start http://127.0.0.1:8000"

%PYTHON_EXE% -u run_web.py --host 127.0.0.1 --port 8000
if errorlevel 1 (
    echo.
    echo [Error] Relay stopped unexpectedly. Press any key to close...
    pause >nul
)
