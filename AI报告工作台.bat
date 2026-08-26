@echo off
setlocal EnableExtensions
title AI Report Workbench Launcher

set "PROJECT_DIR=C:\Users\Administrator\Documents\Codex\2026-08-18\new-chat-2"
set "START_SCRIPT=%PROJECT_DIR%\start.bat"
set "PYTHON_EXE=%PROJECT_DIR%\.venv\Scripts\python.exe"
set "APP_URL=http://127.0.0.1:8000/#hot-intent"
set "HEALTH_URL=http://127.0.0.1:8000/api/health"

if not exist "%PROJECT_DIR%\app\main.py" (
    echo [ERROR] The AI Report Workbench project was not found:
    echo         %PROJECT_DIR%
    echo The project may have been moved or renamed.
    echo.
    pause
    exit /b 1
)

if not exist "%PYTHON_EXE%" (
    echo [ERROR] Virtual environment Python was not found:
    echo         %PYTHON_EXE%
    echo.
    pause
    exit /b 1
)

if not exist "%START_SCRIPT%" (
    echo [ERROR] The start.bat file was not found:
    echo         %START_SCRIPT%
    echo.
    pause
    exit /b 1
)

call :service_ready
if not errorlevel 1 goto open_page

echo [INFO] Starting AI Report Workbench...
start "AI Report Workbench Server" /min cmd.exe /d /k call "%START_SCRIPT%" --no-browser

for /L %%I in (1,1,30) do (
    "%PYTHON_EXE%" -c "import time; time.sleep(1)" >nul 2>&1
    call :service_ready
    if not errorlevel 1 goto open_page
)

echo.
echo [ERROR] The service did not start within 30 seconds.
echo Open the minimized "AI Report Workbench Server" window to view details.
echo.
pause
exit /b 2

:open_page
if /I "%~1"=="--no-browser" (
    echo [INFO] Service is ready: %APP_URL%
    exit /b 0
)
start "" "%APP_URL%"
exit /b 0

:service_ready
"%PYTHON_EXE%" -c "import sys,urllib.request; r=urllib.request.urlopen('%HEALTH_URL%',timeout=1); data=r.read(); sys.exit(0 if r.status == 200 and b'ai-report-workbench' in data else 1)" >nul 2>&1
exit /b %ERRORLEVEL%
