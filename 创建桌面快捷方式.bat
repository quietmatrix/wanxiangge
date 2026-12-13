@echo off
setlocal
set "ROOT=%~dp0"
cd /d "%ROOT%"
set "PYEXE=C:\Users\OS\AppData\Local\Programs\Python\Python312\python.exe"
if not exist "%PYEXE%" (
    for %%P in (python.exe) do set "PYEXE=%%~$PATH:P"
)
"%PYEXE%" "%ROOT%make_shortcut.py" %*
if errorlevel 1 pause
exit /b 0
