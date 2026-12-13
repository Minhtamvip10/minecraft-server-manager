@echo off
rem ==================================================================
rem  ServerStarter - opens the managers of every Server1 server.
rem
rem    ServerStarter.bat                  the menu
rem    ServerStarter.bat "ServerA"        straight to ServerA's programs
rem    ServerStarter.bat "ServerA" 2      opens ServerA's 2nd program (for desktop shortcuts)
rem
rem  This file only finds Python; the menus are in program\starter\server_starter.py.
rem  NOTE: no path is used inside ( ) blocks, because a folder name with ( ) in it
rem  would break them.
rem ==================================================================
setlocal
if not defined S1_TITLE set "S1_TITLE=Server1 - ServerStarter"
title %S1_TITLE%
cd /d "%~dp0"
if not exist "program\starter\server_starter.py" goto missing_program
call :find_python
if not defined PY goto no_python
%PY% "program\starter\server_starter.py" %*
if errorlevel 1 pause
exit /b

:find_python
rem Python 3.10+ by FULL path: where.exe first (it copes with a broken PATH entry,
rem e.g. one with a stray quote, that stops cmd's own search), then the py launcher,
rem then the usual install folders. Every candidate must answer with version 3.10+.
set "PY="
for /f "delims=" %%P in ('"%SystemRoot%\System32\where.exe" python 2^>nul') do if not defined PY call :try_python "%%P"
if defined PY goto :eof
for /f "delims=" %%P in ('"%SystemRoot%\System32\where.exe" py 2^>nul') do if not defined PY call :try_launcher "%%P"
if defined PY goto :eof
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*" "%ProgramFiles%\Python3*") do if not defined PY call :try_python "%%~D\python.exe"
goto :eof

:try_python
if not exist "%~1" goto :eof
"%~1" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set PY="%~1"
goto :eof

:try_launcher
if not exist "%~1" goto :eof
"%~1" -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set PY="%~1" -3
goto :eof

:missing_program
echo.
echo   The program folder is missing next to this file.
echo   Keep ServerStarter.bat in the main Server1 folder, next to "program".
echo.
pause
exit /b 1

:no_python
echo.
echo   Python 3.10 or newer was not found. Server1's programs are written in Python.
echo.
where winget >nul 2>nul
if errorlevel 1 goto python_by_hand
choice /c YN /n /m "  Install Python 3.12 now with winget (Windows Package Manager)? [Y/N] "
if errorlevel 2 goto python_by_hand
winget install --id Python.Python.3.12 -e --source winget
echo.
echo   When the installation has finished, close this window and start this file again.
pause
exit /b 1

:python_by_hand
echo   Install it from https://www.python.org/downloads/windows/
echo   and tick "Add python.exe to PATH" in its installer. Then start this file again.
start "" "https://www.python.org/downloads/windows/"
pause
exit /b 1
