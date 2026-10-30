@echo off
rem Jeonjasingo (Hometax/Wetax submission) launcher. Double-click to start without a console window.
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo Python environment is missing. Run setup.ps1 first.
    pause
    exit /b 1
)
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0main.py" %*
