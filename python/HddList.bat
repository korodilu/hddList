@echo off
rem Lansator HddList (Python/Tkinter + ttkbootstrap) - fara fereastra de consola.
setlocal
set "SCRIPT=%~dp0HddList.pyw"

rem verifica dependenta ttkbootstrap (o singura data afiseaza instructiuni)
python -c "import ttkbootstrap" >nul 2>nul
if not %errorlevel%==0 (
    echo Dependenta lipsa: ttkbootstrap.
    echo Instaleaza o data cu:  python -m pip install ttkbootstrap
    pause
    exit /b 1
)

where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%SCRIPT%"
    exit /b 0
)

if exist "%LOCALAPPDATA%\Programs\Python\Python314\pythonw.exe" (
    start "" "%LOCALAPPDATA%\Programs\Python\Python314\pythonw.exe" "%SCRIPT%"
    exit /b 0
)
if exist "%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe" (
    start "" "%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe" "%SCRIPT%"
    exit /b 0
)

echo pythonw nu a fost gasit in PATH. Instaleaza Python (python.org) sau
echo ajusteaza HddList.bat cu calea catre pythonw.exe.
pause
