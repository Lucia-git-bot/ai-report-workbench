@echo off
setlocal
title AI Report Workbench

cd /d "%~dp0"
set "PYTHON_EXE=%CD%\.venv\Scripts\python.exe"
set "LAUNCHER=%CD%\scripts\start_web.py"

if not exist "%PYTHON_EXE%" (
    echo [ERROR] Virtual environment Python was not found:
    echo         %PYTHON_EXE%
    echo Create the environment and install requirements first.
    echo.
    pause
    exit /b 1
)

if not exist "%LAUNCHER%" (
    echo [ERROR] Web launcher was not found:
    echo         %LAUNCHER%
    echo.
    pause
    exit /b 1
)

"%PYTHON_EXE%" "%LAUNCHER%" %*
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] The web server stopped with exit code %EXIT_CODE%.
    echo Check the messages above.
    echo.
    pause
)

endlocal & exit /b %EXIT_CODE%
