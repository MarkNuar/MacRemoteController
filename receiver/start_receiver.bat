@echo off
rem Double-click to run the receiver in a console window. Ctrl+C or close the window to stop.
cd /d "%~dp0.."
where py >nul 2>nul
if %errorlevel%==0 (set PY=py) else (set PY=python)
%PY% receiver\receiver.py %*
echo.
pause
