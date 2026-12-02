@echo off
setlocal
title RiSoCa Clipper
cd /d "%~dp0"
echo Starting RiSoCa Clipper from:
echo   %CD%
echo.
echo This starts the project. It does not install tools or download a model.
echo Use SETUP-RISOCA-CLIPPER.bat the first time on a computer.
echo.
echo   1. Ollama at http://127.0.0.1:11434
echo   2. The Clipper dashboard at http://127.0.0.1:8765
echo.
echo [1/2] Ollama
powershell.exe -NoLogo -ExecutionPolicy Bypass -File "%~dp0Start-Local-Ollama.ps1"
if errorlevel 1 (
    echo.
    echo Ollama did not start. The dashboard and browser were not opened.
    echo If this computer has never been set up, run SETUP-RISOCA-CLIPPER.bat first.
    pause
    exit /b 1
)
echo.
echo [2/2] Dashboard and browser
powershell.exe -NoLogo -NoExit -ExecutionPolicy Bypass -File "%~dp0Start-Dashboard.ps1"
