SERVER1 - QUICK START  (the full guide is README.md)
=====================================================

WHAT IT IS
  Server1 installs and runs any number of Minecraft Java servers on one Windows PC.
  Every server has its own folder, settings, logs, backups and ports.

YOU NEED
  - Windows 10 or 11
  - Python 3.10 or newer (python.org; tick "Add python.exe to PATH" and keep
    "tcl/tk and IDLE"). ServerStarter.bat offers to install it if it is missing.
  - Java is found or downloaded by Server1-Installer.

START
  1. Double-click Server1-Installer.bat (a window with 4 tabs):
       Create       = a new server (Vanilla, Paper, Purpur, Fabric, Quilt, Forge, NeoForge)
       Import       = a server from a .zip file
       Add existing = an older package or a copy (already has manager\config.json)
       Check        = Python packages, Java of every server
     New servers always go into servers\.
     FINISH THE SETUP: when the server is ready, open its server.properties (the game)
     and config.json (RAM, backups) from the window that appears, change what you like, save.
     online-mode=true (default) = only Microsoft accounts can join; OFFLINE launcher accounts
     are disconnected. online-mode=false = anyone, under any name: use white-list=true then.
  2. Double-click ServerStarter.bat -> pick a server -> pick a program:
       Server Manager  = start, stop, backups, timers, CPU/RAM
       Mod Manager     = install/update/remove mods (modded servers only)
  3. In the Server Manager press 1 Start.
     If the EULA was not accepted in the installer: set eula=true in
     servers\<name>\server\eula.txt first (see https://aka.ms/MinecraftEULA).

THE FOLDERS
  ServerStarter.bat, Server1-Installer.bat   double-click these
  program\         the programs (shared by all servers - don't put files here)
  servers\<name>\  one server: server\ (Minecraft), manager\ (its config.json and logs),
                   backups\
  ServerRegistry\  the server list (automatic)
  runtime\         Java downloaded by the installer (only if needed)

GOOD TO KNOW
  - Closing a manager never stops its server. Stop with 2 Stop -> Graceful stop.
  - Backups: every hour while running, after every clean stop, and with 4 Backup now.
    The newest 5 are kept in servers\<name>\backups.
  - Several servers can run at the same time; each has its own ports
    (players connect to the game port = server-port in server.properties).
  - Never forward the RCON port on your router.
  - The whole Server1 folder can be moved or renamed. On another PC run
    Server1-Installer -> Check once.
  - Renamed a server folder? ServerStarter finds it again by itself.
  - Shortcut to one server: add the server and program after ServerStarter.bat,
    e.g.  ServerStarter.bat Survival 1

PROBLEMS
  - Read the message: it names the cause. Each server writes manager.log and
    mod_manager.log in servers\<name>\manager.
  - Server shows [NOT AVAILABLE]: its folder was moved or deleted. Move it back into
    servers\, or add it again (installer -> Add existing), then Forget the old entry.
  - Everything else: README.md, section 11 Troubleshooting.
