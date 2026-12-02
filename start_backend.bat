@echo off
setlocal

REM Start the TradingPlatformNext FastAPI backend.
REM Keep this file in the repository root, beside the backend and frontend folders.

cd /d "%~dp0backend"
if errorlevel 1 (
    echo [ERROR] Could not find the backend folder.
    echo Save start_backend.bat in the TradingPlatformNext repository root.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Backend virtual environment was not found:
    echo %CD%\.venv\Scripts\python.exe
    echo.
    echo Create it with: py -3.11 -m venv .venv
    echo Install dependencies with: .venv\Scripts\python.exe -m pip install -e .[dev]
    pause
    exit /b 1
)

echo Starting TradingPlatformNext backend...
echo Working directory: %CD%
echo API: http://127.0.0.1:8000
echo Press CTRL+C to stop the backend.
echo.

.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

if errorlevel 1 (
    echo.
    echo [ERROR] Backend stopped with an error. Review the messages above.
    pause
)

endlocal
