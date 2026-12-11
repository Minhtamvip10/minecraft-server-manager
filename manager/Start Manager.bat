@echo off
rem Opens the Minecraft Server Manager window (no extra console window).
rem First run: checks Python and installs the two helper packages if they are missing.
cd /d "%~dp0"

set "PYCON="
python -c "import sys" >nul 2>nul
if not errorlevel 1 set "PYCON=python"
if not defined PYCON (
    py -3 -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PYCON=py -3"
)
if not defined PYCON (
    echo Python is not installed, or it is not on PATH.
    echo Install Python 3.10 or newer from https://www.python.org/downloads/windows/
    echo and tick "Add python.exe to PATH" in the installer. Then run this file again.
    start "" "https://www.python.org/downloads/windows/"
    pause
    exit /b 1
)

%PYCON% -c "import tkinter" >nul 2>nul
if errorlevel 1 (
    echo Python is installed, but its window library - tkinter - is missing.
    echo Run the Python installer again, choose Modify, and tick "tcl/tk and IDLE".
    pause
    exit /b 1
)

%PYCON% -c "import rcon, psutil" >nul 2>nul
if errorlevel 1 (
    echo First run: installing the two helper packages - rcon and psutil...
    %PYCON% -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Installing failed. Read the messages above, fix the problem, then run this file again.
        pause
        exit /b 1
    )
)

rem Open the window with the SAME Python that was checked above.
if "%PYCON%"=="python" (
    set "PYW=pythonw"
) else (
    set "PYW=pyw -3"
)
for /f "tokens=1" %%A in ("%PYW%") do set "PYWEXE=%%A"
where %PYWEXE% >nul 2>nul
if errorlevel 1 (
    rem no windowless launcher found: run with a console so errors stay visible
    %PYCON% "%~dp0server_manager.py"
    pause
    exit /b
)
start "" %PYW% "%~dp0server_manager.py"
