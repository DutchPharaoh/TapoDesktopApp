@echo off
rem Zoekt Python 3.11+ en zet het commando in PYEXE (wordt aangeroepen door run.bat/build.bat).
set "PYEXE="
py -3.12 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PYEXE=py -3.12"
if defined PYEXE goto :found
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if not errorlevel 1 set "PYEXE=py -3"
if defined PYEXE goto :found
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if not errorlevel 1 set "PYEXE=python"
if defined PYEXE goto :found

echo.
echo  Python 3.11 of nieuwer is niet gevonden op deze pc.
echo.
echo  Installeer Python 3.12 op een van deze manieren en start dit bestand daarna opnieuw:
echo    1. Via winget, in een nieuw opdrachtvenster:
echo         winget install -e --id Python.Python.3.12
echo    2. Of download hem van https://www.python.org/downloads/windows/
echo       en vink tijdens de installatie "Add python.exe to PATH" aan.
echo.
echo  Sluit daarna dit venster en start run.bat opnieuw.
echo.
exit /b 1

:found
echo Python gevonden: %PYEXE%
exit /b 0
