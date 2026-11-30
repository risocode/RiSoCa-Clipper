@echo off
setlocal
title RiSoCa Clipper startup
cd /d "%~dp0"
echo Starting RiSoCa Clipper from:
echo   %CD%
echo.
echo This window starts everything used on this PC:
echo   1. Ollama at http://127.0.0.1:11434
echo   2. The Clipper dashboard
echo   3. The browser at http://127.0.0.1:8765
echo.
echo [1/2] Ollama
powershell.exe -NoLogo -ExecutionPolicy Bypass -File "%~dp0Start-Local-Ollama.ps1"
if errorlevel 1 (
    echo.
    echo Ollama did not start. The dashboard and browser were not opened.
    pause
    exit /b 1
)
echo.
echo [2/2] Dashboard and browser
powershell.exe -NoLogo -NoExit -ExecutionPolicy Bypass -File "%~dp0Start-Dashboard.ps1"
