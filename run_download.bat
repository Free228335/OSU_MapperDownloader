@echo off
setlocal
cd /d "%~dp0"

set "PY=%~dp0.venv\Scripts\python.exe"
if exist "%PY%" goto run

where py >nul 2>nul
if not errorlevel 1 (
    set "PY=py -3"
    goto run
)

set "PY=python"

:run
"%PY%" "%~dp0download_most_played.py" %*
set "RC=%ERRORLEVEL%"
echo.
pause
exit /b %RC%
