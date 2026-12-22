@echo off
rem Lansator HddList (Python + PySide6/Qt 6) - fara fereastra de consola.
setlocal
set "SCRIPT=%~dp0HddList.pyw"

python -c "import PySide6" >nul 2>nul
if not %errorlevel%==0 (
    echo Dependenta lipsa: PySide6.
    echo Instaleaza o data cu:  python -m pip install PySide6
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
