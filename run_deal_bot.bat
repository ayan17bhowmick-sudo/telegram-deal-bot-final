@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo First-time setup: creating virtual environment and installing free packages...
    python -m venv .venv
    if errorlevel 1 (
        echo Python was not found on PATH. Install Python 3.11+ from python.org and try again.
        pause
        exit /b 1
    )
    ".venv\Scripts\pip.exe" install --upgrade pip
    ".venv\Scripts\pip.exe" install -r requirements.txt
    if errorlevel 1 (
        echo Failed to install dependencies.
        pause
        exit /b 1
    )
)

if not exist ".env" (
    if exist ".env.example" copy /y ".env.example" ".env" >nul
)

".venv\Scripts\python.exe" -m src.gui
if errorlevel 1 (
    echo.
    echo App exited with an error. Check the message above.
    pause
)
