@echo off
rem Lansator HddList Qt (PySide6) - varianta paralela cu cea Tkinter.
setlocal
set "SCRIPT=%~dp0HddListQt.pyw"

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

echo pythonw nu a fost gasit in PATH.
pause
