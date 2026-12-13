@echo off
setlocal

rem wanxiangge web console launcher.
rem ASCII only: cmd.exe reads .bat with OEM codepage, UTF-8 Chinese comments break it.

set "ROOT=%~dp0"
cd /d "%ROOT%"

set "PYEXE=C:\Users\OS\AppData\Local\Programs\Python\Python312\python.exe"
if not exist "%PYEXE%" (
    for %%P in (python.exe) do set "PYEXE=%%~$PATH:P"
)
if not exist "%PYEXE%" (
    echo [ERROR] python.exe not found.
    pause
    exit /b 1
)

"%PYEXE%" "%ROOT%console_web.py"
if errorlevel 1 (
    echo.
    echo [WARN] web console exited with error. See messages above.
    pause
)
exit /b 0
