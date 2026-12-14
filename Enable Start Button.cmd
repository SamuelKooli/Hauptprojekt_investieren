@echo off
setlocal
rem Lets the "Start Asset Tracker" button on the GitHub Pages link start this copy.
rem It registers the assettracker:// link type for your Windows user only (no admin rights).
rem The link always runs "Start Asset Tracker.cmd" from this folder and ignores the rest of the link.
rem Run it again after moving the folder. "Disable Start Button.cmd" removes it.

set "ASSET_TRACKER_STARTER=%~dp0Start Asset Tracker.cmd"
if not exist "%ASSET_TRACKER_STARTER%" (
    echo "Start Asset Tracker.cmd" was not found next to this file.
    pause
    exit /b 1
)

set "KEY=HKCU\Software\Classes\assettracker"
reg add "%KEY%" /ve /d "URL:Asset Tracker" /f >nul || goto failed
reg add "%KEY%" /v "URL Protocol" /d "" /f >nul || goto failed
reg add "%KEY%\shell\open\command" /ve /d "\"%SystemRoot%\System32\cmd.exe\" /c call \"%ASSET_TRACKER_STARTER%\" --from-link" /f >nul || goto failed

echo The start button is enabled for this folder:
echo   %~dp0
echo.
echo Open your Asset Tracker link and press "Start Asset Tracker".
echo Your browser asks once whether to open Asset Tracker; you can allow it permanently.
pause
exit /b 0

:failed
echo The start button could not be registered.
pause
exit /b 1
