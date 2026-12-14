@echo off
rem Installs Snowfall for the current Windows user. No admin rights needed.
setlocal EnableExtensions
title Snowfall installer
cd /d "%~dp0"
set "PREFIX=%LOCALAPPDATA%\Snowfall"
set "VPY=%PREFIX%\venv\Scripts\python.exe"
set "EXE=%PREFIX%\venv\Scripts\snowfall.exe"

set "WHL="
for %%W in ("%~dp0snowfall-*.whl") do set "WHL=%%~fW"
if not defined WHL (
    echo ERROR: snowfall-*.whl is missing. Extract the whole zip first, then run install.bat from that folder.
    goto :fail
)
for %%W in ("%WHL%") do for /f "tokens=2 delims=-" %%V in ("%%~nW") do set "VER=%%V"

echo ==^> Looking for Python
set "PY="
call :trypy py -3
if not defined PY call :trypy python
if not defined PY for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if not defined PY call :trypy "%%~fD\python.exe"
if not defined PY for /d %%D in ("%ProgramFiles%\Python3*") do if not defined PY call :trypy "%%~fD\python.exe"
if defined PY goto :havepy

echo Python 3 is not installed. Snowfall needs it.
where winget >nul 2>&1
if errorlevel 1 goto :nopy
choice /C YN /M "Install Python 3.12 now with winget"
if errorlevel 2 goto :nopy
winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if not defined PY call :trypy "%%~fD\python.exe"
if defined PY goto :havepy
:nopy
echo.
echo Please install Python 3 from https://www.python.org/downloads/
echo then run install.bat again.
goto :fail

:havepy
echo     using %PY%

if not exist "%EXE%" goto :notrunning
echo ==^> Closing Snowfall if it's running
start "" /wait "%EXE%" --quit
timeout /t 2 /nobreak >nul
:notrunning

if exist "%VPY%" goto :havevenv
echo ==^> Creating a Python environment in %PREFIX%
%PY% -m venv "%PREFIX%\venv"
if errorlevel 1 goto :fail
:havevenv

echo ==^> Installing PySide6 (Qt for Python), about 150 MB, needed only once
"%VPY%" -m pip install --quiet --disable-pip-version-check --upgrade pip
"%VPY%" -m pip install --quiet --disable-pip-version-check --upgrade PySide6-Essentials
if errorlevel 1 goto :pipfail
echo ==^> Installing Snowfall %VER%
"%VPY%" -m pip install --quiet --disable-pip-version-check --force-reinstall --no-deps "%WHL%"
if errorlevel 1 goto :pipfail

echo.
choice /C YN /M "Start Snowfall automatically when you sign in"
if errorlevel 2 (set "AUTO=no-autostart") else (set "AUTO=autostart")
cd /d "%PREFIX%"
"%VPY%" -m snowfall --make-shortcuts %AUTO%
if errorlevel 1 echo Could not create the Start menu shortcut. You can start Snowfall with: "%EXE%"

start "" "%EXE%"
echo.
echo Installed Snowfall %VER% and started it.
echo Click the snowflake in the system tray (bottom right, maybe under the ^^ arrow) for settings.
echo Open "Snowfall" from the Start menu again at any time to get the settings window.
echo.
pause
exit /b 0

:pipfail
echo.
echo ERROR: installing packages failed. Check your internet connection.
echo If it says no matching version of PySide6 was found, your Python is too new or too old:
echo install Python 3.12 from https://www.python.org/downloads/ and run install.bat again.
:fail
echo.
pause
exit /b 1

:trypy
%* -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>&1
if not errorlevel 1 set "PY=%*"
exit /b 0
