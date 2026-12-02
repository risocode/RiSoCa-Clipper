@echo off
setlocal
title RiSoCa Clipper setup
cd /d "%~dp0"
echo Setting up RiSoCa Clipper on this computer:
echo   %CD%
echo.
echo This is the first-time button. It checks this PC, installs what is missing,
echo downloads the AI model that fits, then starts the project.
echo If a step fails, the manual steps for that step are printed and this window stays open.
echo After setup works, use START-RISOCA-CLIPPER.bat to open the project.
echo.
echo   1. Checks this computer and installs what is missing
echo   2. Starts Ollama at http://127.0.0.1:11434
echo   3. Downloads the AI model that fits this computer (first time only)
echo   4. Starts the dashboard at http://127.0.0.1:8765
echo.

if not exist "%~dp0Setup-Machine.ps1" goto MissingFiles
if not exist "%~dp0Start-Local-Ollama.ps1" goto MissingFiles
if not exist "%~dp0Start-Dashboard.ps1" goto MissingFiles
if not exist "%~dp0shorts_generator\machine_setup.py" goto MissingFiles

echo [1/4] Checking this computer
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Setup-Machine.ps1" -Step Prepare
if errorlevel 1 goto Failed
echo.
echo [2/4] Ollama
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-Local-Ollama.ps1"
if errorlevel 1 goto Failed
echo.
echo [3/4] AI model
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Setup-Machine.ps1" -Step Model
if errorlevel 1 goto Failed
echo.
echo [4/4] Dashboard and browser
powershell.exe -NoLogo -NoProfile -NoExit -ExecutionPolicy Bypass -File "%~dp0Start-Dashboard.ps1"
if errorlevel 1 goto Failed
exit /b 0

:MissingFiles
echo.
echo FAILED: This folder is not a complete RiSoCa Clipper project.
echo Do these steps by hand:
echo   1. Open the folder that contains SETUP-RISOCA-CLIPPER.bat.
echo   2. Confirm these files are there:
echo        Setup-Machine.ps1
echo        Start-Local-Ollama.ps1
echo        Start-Dashboard.ps1
echo        shorts_generator\machine_setup.py
echo   3. If any file is missing, download the project again from GitHub.
echo   4. Run SETUP-RISOCA-CLIPPER.bat from that project folder.
goto StayOpen

:Failed
echo.
echo ----------------------------------------------------------------
echo Setup stopped. Read FAILED above this line.
echo Follow the numbered steps printed there, then run this file again.
echo Steps that already finished are skipped the next time.
echo This window stays open so you can read the steps.
echo ----------------------------------------------------------------
goto StayOpen

:StayOpen
echo.
pause
exit /b 1
