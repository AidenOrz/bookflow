@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

if exist "%~dp0runtime\poppler\Library\bin" set "PATH=%~dp0runtime\poppler\Library\bin;%PATH%"
if exist "%~dp0runtime\poppler\bin" set "PATH=%~dp0runtime\poppler\bin;%PATH%"
if exist "%~dp0runtime\tesseract" set "PATH=%~dp0runtime\tesseract;%PATH%"

set "_ENV_PY="
if not defined BOOKFLOW_PYTHON (
    if exist "%~dp0bookflow.env" (
        for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%~dp0bookflow.env") do (
            if /i "%%A"=="BOOKFLOW_PYTHON" set "_ENV_PY=%%~B"
        )
    )
    if exist "%~dp0data\bookflow.env" (
        for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%~dp0data\bookflow.env") do (
            if /i "%%A"=="BOOKFLOW_PYTHON" set "_ENV_PY=%%~B"
        )
    )
)
if not defined BOOKFLOW_PYTHON if defined _ENV_PY set "BOOKFLOW_PYTHON=%_ENV_PY%"

set "PY="
if defined BOOKFLOW_PYTHON if exist "%BOOKFLOW_PYTHON%" set "PY=%BOOKFLOW_PYTHON%"
if not defined PY if exist "%~dp0runtime\python\python.exe" set "PY=%~dp0runtime\python\python.exe"
if not defined PY if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY if exist "%~dp0venv\Scripts\python.exe" set "PY=%~dp0venv\Scripts\python.exe"
if not defined PY set "PY=python"

"%PY%" -X utf8 "%~dp0bookflow.py" ui %*
if errorlevel 1 (
    echo.
    echo [bookflow] WebUI exited with error code %ERRORLEVEL%.
    pause
    exit /b %ERRORLEVEL%
)
