@echo off
chcp 65001 >nul
rem BIM_GO - 作者：刘志海 · lzh11233@163.com
setlocal
title BIM_GO Server (0.0.0.0:9001)
set "ROOT=%~dp0"
set "PY=C:\Program Files\Python313\python.exe"

echo.
echo   BIM_GO Server - listening 0.0.0.0:9001
echo   ----------------------------------------
echo.

if not exist "%PY%" (
  echo   [ERROR] Python not found: %PY%
  pause
  exit /b 1
)

echo   Before starting, stop IIS site BIM_GO if it occupies port 9001:
echo     Import-Module WebAdministration; Stop-Website -Name "BIM_GO"
echo.
echo   URL: http://192.168.124.200:9001/
echo.

"%PY%" "%ROOT%server.py" --port 9001 --host 0.0.0.0

echo.
echo   Service stopped. If it crashed, see error above.
pause
