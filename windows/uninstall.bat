@echo off
rem Removes everything install.bat created.
setlocal EnableExtensions
set "PREFIX=%LOCALAPPDATA%\Snowfall"
set "EXE=%PREFIX%\venv\Scripts\snowfall.exe"
if exist "%EXE%" start "" /wait "%EXE%" --quit
timeout /t 2 /nobreak >nul
cd /d "%TEMP%"
if exist "%PREFIX%" rmdir /s /q "%PREFIX%"
del /q "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Snowfall.lnk" 2>nul
del /q "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Snowfall.lnk" 2>nul
del /q "%APPDATA%\snowfall.json" 2>nul
echo Snowfall removed.
pause
