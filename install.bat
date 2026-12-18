@echo off
REM =============================================================================
REM Homelab Smart Home Box — Double-Click Windows Installer & Launcher
REM Checks/installs Python 3 + Docker Desktop via winget, starts Docker,
REM and opens the Smart Home Box Browser Setup Wizard!
REM =============================================================================
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set EXITCODE=%ERRORLEVEL%
if not "%EXITCODE%"=="0" (
    echo.
    echo Installer exited with error code %EXITCODE%.
    pause
)
exit /b %EXITCODE%
