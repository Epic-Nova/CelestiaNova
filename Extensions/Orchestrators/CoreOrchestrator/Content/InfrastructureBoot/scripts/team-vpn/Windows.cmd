@echo off
setlocal
cd /d "%~dp0"
if /I "%~1"=="disconnect" (
  py -3 -I ".\setup.py" disconnect
) else (
  py -3 -I ".\setup.py" connect
)
if errorlevel 1 (pause & exit /b 1)
pause
