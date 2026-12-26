@echo off
rem Starts Strontium Cloud. The first time, it asks which Python to use and installs what it needs.
rem   start.bat                   the server on this computer, with its desktop app
rem   start.bat server            only the server
rem   start.bat client            only the desktop app, for a server on another computer
rem   start.bat build             make the client app that you can give to other people
rem   start.bat --choose-python   ask again which Python to use
setlocal
cd /d "%~dp0"
set "check=import sys; sys.exit(sys.version_info < (3, 10))"

if defined VIRTUAL_ENV python -c "%check%" >nul 2>nul && set "found=python" && goto run
if exist ".venv\Scripts\python.exe" .venv\Scripts\python.exe -c "%check%" >nul 2>nul && set "found=.venv\Scripts\python.exe" && goto run
py -3 -c "%check%" >nul 2>nul && set "found=py -3" && goto run
python -c "%check%" >nul 2>nul && set "found=python" && goto run
echo Install Python 3.10 or newer from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
pause
exit /b 1

:run
%found% start.py %*
if errorlevel 1 (
  pause
  exit /b 1
)
