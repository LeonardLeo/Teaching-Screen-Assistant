@echo off
setlocal

if not exist .venv\Scripts\python.exe (
    echo The virtual environment is missing. Run setup.bat first.
    pause
    exit /b 1
)

if not exist .env (
    echo .env is missing. Copy .env.example to .env and add your API key.
    pause
    exit /b 1
)

.venv\Scripts\python.exe app.py
if errorlevel 1 (
    echo.
    echo The application stopped with an error.
    pause
)
