@echo off
setlocal

where python >nul 2>nul
if errorlevel 1 (
    echo Python was not found. Install Python 3.10 or newer and enable "Add Python to PATH".
    pause
    exit /b 1
)

if not exist .venv (
    echo Creating virtual environment...
    python -m venv .venv
    if errorlevel 1 goto :error
)

echo Installing dependencies...
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
if errorlevel 1 goto :error
pip install -r requirements.txt
if errorlevel 1 goto :error

if not exist .env (
    copy .env.example .env >nul
    echo.
    echo Created .env. Open it and add your OPENAI_API_KEY before running.
)

echo.
echo Setup complete.
echo Run the program with run.bat.
pause
exit /b 0

:error
echo.
echo Setup failed. Review the messages above.
pause
exit /b 1
