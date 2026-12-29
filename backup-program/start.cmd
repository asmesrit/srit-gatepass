@echo off
title Gate Pass daily backup - setup
rem Sets up the daily backup of the Gate Pass app on this computer.
rem The readable setup steps and the backup program itself follow below.
set "SETUP_FILE=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$t = [IO.File]::ReadAllText($env:SETUP_FILE); $m = '#---' + 'SETUP---'; & ([ScriptBlock]::Create($t.Substring($t.IndexOf($m))))"
echo.
pause
exit /b
