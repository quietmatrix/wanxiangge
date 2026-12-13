@echo off
setlocal

rem wanxiangge control panel launcher.
rem Kept in ASCII on purpose: cmd.exe reads .bat with the OEM codepage
rem (GBK on this machine), so UTF-8 Chinese comments get mangled and
rem break the script.

set "ROOT=%~dp0"
cd /d "%ROOT%"

set "PYW=C:\Users\OS\AppData\Local\Programs\Python\Python312\pythonw.exe"
set "PYEXE=C:\Users\OS\AppData\Local\Programs\Python\Python312\python.exe"

if not exist "%PYW%" (
    for %%P in (pythonw.exe) do set "PYW=%%~$PATH:P"
    for %%P in (python.exe) do set "PYEXE=%%~$PATH:P"
)

if not exist "%PYW%" (
    echo [ERROR] pythonw.exe not found.
    echo Install Python 3.10+ with tkinter, or edit the path in this file.
    pause
    exit /b 1
)

if not exist "%ROOT%panel.pyw" (
    echo [ERROR] panel.pyw not found next to this script.
    pause
    exit /b 1
)

start "" "%PYW%" "%ROOT%panel.pyw"

rem Give it a moment; if it died, rerun with a console so errors are visible.
rem (ping instead of timeout: timeout refuses to run when stdout is redirected)
ping -n 4 127.0.0.1 >nul
tasklist /fi "imagename eq pythonw.exe" 2>nul | find /i "pythonw.exe" >nul
if errorlevel 1 (
    echo [WARN] Panel did not start. Running with console to show errors:
    echo.
    "%PYEXE%" "%ROOT%panel.pyw"
    echo.
    pause
)
exit /b 0
