@echo off
rem Removes the assettracker:// link type that "Enable Start Button.cmd" added.
reg delete "HKCU\Software\Classes\assettracker" /f >nul 2>&1
echo The start button is disabled. Start Asset Tracker with "Start Asset Tracker.cmd" instead.
pause
