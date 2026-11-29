@echo off
rem Bouwt dist\TapoDesk\TapoDesk.exe op je eigen pc.
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto :deps

call "%~dp0_find_python.bat"
if errorlevel 1 goto :fail
if exist .venv rmdir /s /q .venv
%PYEXE% -m venv .venv
if errorlevel 1 goto :fail

:deps
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto :fail
".venv\Scripts\python.exe" -m PyInstaller --noconfirm TapoDesk.spec
if errorlevel 1 goto :fail
echo.
echo Klaar: dist\TapoDesk\TapoDesk.exe
pause
exit /b 0

:fail
echo.
echo Er ging iets mis, zie de meldingen hierboven.
pause
exit /b 1
