@echo off
rem Installs Strontium Cloud next to this file the first time, then starts it.
rem   start.bat            the desktop app
rem   start.bat server     only the server
setlocal
cd /d "%~dp0"
set "mode=app"
if /i "%~1"=="server" set "mode=server"

if exist ".venv\Scripts\python.exe" goto installed
echo Installing Strontium Cloud. This happens once and takes a few minutes.
set "find=py -3"
where py >nul 2>nul || set "find=python"
%find% -c "import sys; sys.exit(sys.version_info < (3, 10))" || goto nopython
%find% -m venv .venv || goto failed

:installed
rem Install again after an update: the copy of pyproject.toml shows what was installed.
fc /b pyproject.toml ".venv\installed-%mode%" >nul 2>nul && goto run
if "%mode%"=="app" (".venv\Scripts\python.exe" -m pip install --quiet -e ".[desktop]") else (".venv\Scripts\python.exe" -m pip install --quiet -e .)
if errorlevel 1 goto failed
copy /y pyproject.toml ".venv\installed-%mode%" >nul

:run
if "%mode%"=="server" goto server
start "" ".venv\Scripts\pythonw.exe" -m strontium %*
exit /b 0

:server
".venv\Scripts\python.exe" -m strontium.server %2 %3 %4 %5 %6 %7 %8 %9
exit /b %errorlevel%

:nopython
echo Install Python 3.10 or newer from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
pause
exit /b 1

:failed
echo The installation didn't work. The lines above say why.
pause
exit /b 1
