@echo off
setlocal
title RiSoCa Clipper setup
cd /d "%~dp0"
echo Setting up RiSoCa Clipper on this computer:
echo   %CD%
echo.
echo This is the first-time button. It checks this PC, installs what is missing,
echo downloads the AI model that fits, then starts the project.
echo After that, use START-RISOCA-CLIPPER.bat to open it.
echo.
echo   1. Checks this computer and installs what is missing
echo   2. Starts Ollama at http://127.0.0.1:11434
echo   3. Downloads the AI model that fits this computer (first time only)
echo   4. Starts the dashboard at http://127.0.0.1:8765
echo.
echo [1/4] Checking this computer
powershell.exe -NoLogo -ExecutionPolicy Bypass -File "%~dp0Setup-Machine.ps1" -Step Prepare
if errorlevel 1 (
    echo.
    echo Setup did not finish. Nothing was started. Read the message above, then run this again.
    pause
    exit /b 1
)
echo.
echo [2/4] Ollama
powershell.exe -NoLogo -ExecutionPolicy Bypass -File "%~dp0Start-Local-Ollama.ps1"
if errorlevel 1 (
    echo.
    echo Ollama did not start. The dashboard and browser were not opened.
    pause
    exit /b 1
)
echo.
echo [3/4] AI model
powershell.exe -NoLogo -ExecutionPolicy Bypass -File "%~dp0Setup-Machine.ps1" -Step Model
if errorlevel 1 (
    echo.
    echo The AI model is not ready. The dashboard was not opened.
    pause
    exit /b 1
)
echo.
echo [4/4] Dashboard and browser
powershell.exe -NoLogo -NoExit -ExecutionPolicy Bypass -File "%~dp0Start-Dashboard.ps1"
