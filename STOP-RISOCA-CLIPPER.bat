@echo off
setlocal
title RiSoCa Clipper shutdown
cd /d "%~dp0"
set "CLIPPER_PROJECT_ROOT=%~dp0"
echo Stopping RiSoCa Clipper services from:
echo   %CD%
echo.
powershell.exe -NoLogo -NoExit -ExecutionPolicy Bypass -Command "try { & (Join-Path $env:CLIPPER_PROJECT_ROOT 'Stop-Dashboard.ps1'); & (Join-Path $env:CLIPPER_PROJECT_ROOT 'AI\Scripts\stop-server.ps1') } catch { Write-Host $_ -ForegroundColor Red }"
