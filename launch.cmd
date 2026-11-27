@echo off
where.exe pythonw.exe >nul 2>nul
if not errorlevel 1 (
    start "" pythonw.exe "%~dp0launcher.pyw"
    exit /b
)
where.exe pyw.exe >nul 2>nul
if not errorlevel 1 (
    start "" pyw.exe -3 "%~dp0launcher.pyw"
    exit /b
)
echo Install Python 3.11 or later with Tkinter and add it to PATH.
pause
