@echo off
setlocal
cd /d "%~dp0"

rem The assettracker:// start button passes --from-link. Its web page switches
rem over by itself, so the server must not open a second browser tab.
set "ASSET_TRACKER_ARGS=--open"
if /i "%~1"=="--from-link" set "ASSET_TRACKER_ARGS=--open --no-browser"

rem Find a standard Python installation, including an unregistered Windows install.
set "ASSET_TRACKER_PYTHON="
if exist ".venv\Scripts\python.exe" (
    set "ASSET_TRACKER_PYTHON=%CD%\.venv\Scripts\python.exe"
    goto local_python
)
for /d %%D in ("%LocalAppData%\Programs\Python\Python3*") do (
    if exist "%%D\python.exe" set "ASSET_TRACKER_PYTHON=%%D\python.exe"
)
if defined ASSET_TRACKER_PYTHON goto local_python

rem Otherwise try the Windows Python launcher, then Python on PATH.
py -3 --version >nul 2>&1
if not errorlevel 1 goto python_launcher
python --version >nul 2>&1
if not errorlevel 1 goto python_path
echo Python was not found. Please install Python 3.11 or newer from python.org.
pause
exit /b 1

:local_python
"%ASSET_TRACKER_PYTHON%" server.py %ASSET_TRACKER_ARGS%
goto finished

:python_launcher
py -3 server.py %ASSET_TRACKER_ARGS%
goto finished

:python_path
python server.py %ASSET_TRACKER_ARGS%

:finished
if errorlevel 1 pause
