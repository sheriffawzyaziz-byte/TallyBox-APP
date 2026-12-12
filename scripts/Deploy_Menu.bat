@echo off
setlocal
cd /d "%~dp0"
title Restaurant Deploy

:menu
set "args="
cls
echo ==========================================
echo   Restaurant Deploy
echo ==========================================
echo   1. Check only        (no VM changes)
echo   2. Update code       (keeps VM records/media; runs migrations)
echo   3. Save demo snapshot (from the lab)
echo   4. Reset demo        (restore snapshot on VM)
echo   0. Exit
echo ==========================================
set "choice="
set /p choice=Choose 0-4: 

if "%choice%"=="1" (
    set "args=-Mode Update -ValidateOnly"
    goto run
)
if "%choice%"=="2" (
    set "args=-Mode Update"
    goto run
)
if "%choice%"=="3" (
    set "args=-Mode Snapshot"
    goto run
)
if "%choice%"=="4" (
    set "args=-Mode Reset"
    goto run
)
if "%choice%"=="0" goto end
goto menu

:run
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Deploy_Restaurant.ps1" %args%
echo.
echo Exit code: %errorlevel%
echo.
pause
goto menu

:end
endlocal
 