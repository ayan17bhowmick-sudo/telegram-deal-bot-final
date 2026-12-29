@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Run run_deal_bot.bat once first to create .venv.
    pause
    exit /b 1
)

echo Installing PyInstaller...
".venv\Scripts\pip.exe" install --quiet pyinstaller

echo Building TelegramDealBot.exe...
".venv\Scripts\pyinstaller.exe" --noconfirm --onefile --windowed --name TelegramDealBot --distpath "%~dp0" --collect-submodules src src\gui.py

if errorlevel 1 (
    echo Build failed.
    pause
    exit /b 1
)

echo.
echo Done! Double-click TelegramDealBot.exe inside this folder anytime.
pause
