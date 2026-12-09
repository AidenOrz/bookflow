@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "PY="
if exist "E:\ocr-venv\Scripts\python.exe" (
    set "PY=E:\ocr-venv\Scripts\python.exe"
) else if exist "%~dp0.venv\Scripts\python.exe" (
    set "PY=%~dp0.venv\Scripts\python.exe"
) else if exist "%~dp0venv\Scripts\python.exe" (
    set "PY=%~dp0venv\Scripts\python.exe"
) else (
    set "PY=python"
)

"%PY%" -X utf8 "%~dp0bookflow.py" ui %*
if errorlevel 1 (
    echo.
    echo [bookflow] WebUI exited with error code %ERRORLEVEL%.
    pause
    exit /b %ERRORLEVEL%
)
