@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [SETUP] First-time setup: creating Python 3.12 environment ^(.venv^)...

    set "UV_EXE="
    where uv >nul 2>nul && set "UV_EXE=uv"
    if not defined UV_EXE (
        for /f "delims=" %%F in ('dir /b /s "%LOCALAPPDATA%\Microsoft\WinGet\Packages\uv.exe" 2^>nul') do set "UV_EXE=%%F"
    )
    if not defined UV_EXE if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV_EXE=%USERPROFILE%\.local\bin\uv.exe"

    if not defined UV_EXE (
        echo [SETUP] Installing uv package manager via winget...
        winget install --id astral-sh.uv -e --accept-source-agreements --accept-package-agreements --silent
        for /f "delims=" %%F in ('dir /b /s "%LOCALAPPDATA%\Microsoft\WinGet\Packages\uv.exe" 2^>nul') do set "UV_EXE=%%F"
    )

    if not defined UV_EXE (
        echo [ERROR] Could not find or install 'uv'.
        echo Please install uv from https://docs.astral.sh/uv/getting-started/installation/ and run run.bat again.
        pause
        exit /b 1
    )

    echo [SETUP] Installing dependencies ^(first run may take 2-4 minutes^)...
    "!UV_EXE!" sync --python 3.12
    if errorlevel 1 (
        echo [ERROR] Dependency installation failed. Check your internet connection and try again.
        pause
        exit /b 1
    )
)

echo Starting QuickSport11 Studio at http://127.0.0.1:8000 ...

REM Open standalone app window (Edge or Chrome app mode) after 2 seconds
set "APP_URL=http://127.0.0.1:8000"
set "EDGE=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if not exist "%EDGE%" set "EDGE=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
set "CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe"

if exist "%EDGE%" (
    start "" /b powershell -NoProfile -Command "Start-Sleep -Seconds 2; Start-Process '%EDGE%' -ArgumentList '--app=%APP_URL% --window-size=1280,860'"
) else if exist "%CHROME%" (
    start "" /b powershell -NoProfile -Command "Start-Sleep -Seconds 2; Start-Process '%CHROME%' -ArgumentList '--app=%APP_URL% --window-size=1280,860'"
) else (
    start "" /b powershell -NoProfile -Command "Start-Sleep -Seconds 2; Start-Process '%APP_URL%'"
)

".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
