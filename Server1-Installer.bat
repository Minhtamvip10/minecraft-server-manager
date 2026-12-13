@echo off
rem ==================================================================
rem  Server1-Installer - create a new server, import one from a .zip,
rem  register an existing installation, or check dependencies.
rem  Every new server appears in ServerStarter.bat at once.
rem
rem  It opens the installer window (program\installer\installer_gui.py) after
rem  the same Python check as ServerStarter.bat. For the text menu instead run:
rem    python program\installer\server1_installer.py --console
rem ==================================================================
setlocal
set "S1_TITLE=Server1 - Installer"
call "%~dp0ServerStarter.bat" --installer
