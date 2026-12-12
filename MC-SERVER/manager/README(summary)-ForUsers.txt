MINECRAFT SERVER MANAGER - SUMMARY
(Full guide: README.md)

SETUP (once)
1. Install Python 3.10+ (tick "Add python.exe to PATH") and Java
   (Minecraft 26.1+: Java 25, 1.20.5-1.21.x: 21, 1.18-1.20.4: 17).
2. Put your server files in MC-SERVER\SV\SV1 (server.jar directly inside).
   New server: start it once, set eula=true in eula.txt.
3. Server stopped, set in server.properties:
     enable-rcon=true
     rcon.port=25575
     rcon.password=<a long password>
   NEVER forward port 25575 on your router.
4. Double-click manager\Start Manager.bat: 1 = Server Manager, 2 = Mod Manager.
   Other jar name or more RAM: edit java_args in manager\config.json.

SERVER MANAGER (number keys work)
1 Start   2 Stop   3 Timers   4 Backup now   5 Backups
6 Exit (the server keeps running)   7 RCON command
- Stop = graceful stop. Force kill needs you to type KILL and can lose progress.
- Backups: hourly while running, after a clean stop, or button 4. Newest 5 kept.
- Hourly backups and timers work only while the manager is open.
- Red banner "WORLD SAVING IS STILL OFF": press Retry save-on.

MOD MANAGER
- Works only while the server is stopped.
- Shows a plan before installing. Required dependencies are added.
- Old mods are moved to mod-manager\backups, never deleted.
- After changes, start the server, then press "Check server log...".
- Change interrupted by a crash: press Recover.
- CurseForge needs your own key (curseforge_api_key in config.json).

RESTORE A BACKUP
1. Copy the backup zip OUT of the backups folder first.
2. Stop the server and wait for the after-stop backup to finish.
3. Rename SV\SV1 to SV1-old.
4. Make a new empty SV1 and extract the zip into it.
5. Start and check. Then delete SV1-old.

PROBLEMS
- Read "Messages" in the window, or manager.log / mod_manager.log.
- Nothing opens: run python server_manager.py in CMD to see the error.
- Stuck on STARTING: check the RCON lines, then restart the server.

A SECOND SERVER
- Stop the server, close the manager, then copy the whole folder.
- In the copy, delete manager\server_state.json, the .lock and .log files,
  usage.csv and the mod-manager folder.
- Use different ports: server-port and rcon.port in server.properties,
  and rcon_port in manager\config.json.

SHARING
- Send the MC-SERVER folder without your server, world, backups, logs or the
  mod-manager folder. Remove any CurseForge key from config.json first.
