@echo off
rem Start TapoDesk vanuit de broncode (eerste keer: installeert de benodigdheden).
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" goto :start

call "%~dp0_find_python.bat"
if errorlevel 1 goto :fail
if exist .venv rmdir /s /q .venv
echo Virtuele omgeving maken...
%PYEXE% -m venv .venv
if errorlevel 1 goto :fail
echo Benodigdheden installeren, dit duurt de eerste keer een paar minuten...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :fail

:start
start "" ".venv\Scripts\pythonw.exe" -m tapodesk
exit /b 0

:fail
echo.
echo Er ging iets mis, zie de meldingen hierboven.
pause
exit /b 1
