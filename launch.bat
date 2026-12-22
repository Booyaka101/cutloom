@echo off
setlocal

where py >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python launcher 'py' not found. Please install Python 3.12 from https://www.python.org/
    pause
    exit /b 1
)

py -3.12 --version >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python 3.12 is required. Install Python 3.12 and re-run launch.bat.
    pause
    exit /b 1
)

echo Starting CutLoom local workbench...
py -3.12 -m cutloom.cli ui
if errorlevel 1 (
    echo [ERROR] CutLoom failed to start. Check dependencies with: py -3.12 -m cutloom.cli doctor
    pause
    exit /b 1
)

endlocal
