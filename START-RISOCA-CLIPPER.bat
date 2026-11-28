@echo off
setlocal
title RiSoCa Clipper startup
cd /d "%~dp0"
echo Starting RiSoCa Clipper from:
echo   %CD%
echo.
echo Startup messages and errors will remain visible in this window.
echo The first launch on a computer may create its Python environment and install packages.
echo.
powershell.exe -NoLogo -NoExit -ExecutionPolicy Bypass -File "%~dp0Start-Dashboard.ps1"
