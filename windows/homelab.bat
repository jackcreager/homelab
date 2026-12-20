@echo off
REM =============================================================================
REM Homelab Smart Home Box — Double-Click Windows All-in-One Launcher
REM First run: checks/installs Python & Docker (Desktop or WSL2) & opens Setup UI.
REM Returning user: opens a simple menu to Start, Update, Backup, or Manage Apps.
REM =============================================================================
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0homelab.ps1" %*
set EXITCODE=%ERRORLEVEL%
echo.
if not "%EXITCODE%"=="0" (
    echo Exited with error code %EXITCODE%.
)
pause
exit /b %EXITCODE%
