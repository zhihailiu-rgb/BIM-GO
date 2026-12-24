@echo off
chcp 65001 >nul
rem BIM_GO - 作者：刘志海 · lzh11233@163.com
setlocal
title BIM_GO - RVT to GLB / GLB Preview (offline)
set "ROOT=%~dp0"
set "PORT=8765"

echo.
echo   BIM_GO : RVT -^> GLB + Preview  (offline, this computer only)
echo   ----------------------------------------
echo.

if exist "%ROOT%bin\cli\RVTconverter.exe" goto check
echo   [ERROR] bin\cli\RVTconverter.exe not found.
echo   Please keep the folder structure as delivered.
pause
exit /b 1

:check
where py >nul 2>nul
if not errorlevel 1 goto usepy
where python >nul 2>nul
if not errorlevel 1 goto usepython
goto useps

:usepy
echo   Engine: Python (py launcher)
echo   Opening browser... close this window to stop the server.
echo.
py -3 "%ROOT%server.py" --port %PORT% --open
goto end

:usepython
echo   Engine: Python
echo   Opening browser... close this window to stop the server.
echo.
python "%ROOT%server.py" --port %PORT% --open
goto end

:useps
echo   Engine: built-in PowerShell (Python not required)
echo   Opening browser... close this window to stop the server.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%server.ps1" -Port %PORT% -Open
goto end

:end
echo.
echo   Server stopped.
pause
