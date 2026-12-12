MINECRAFT SERVER MANAGER - ONE-PAGE SUMMARY
(Full guide: README.md. This page only has the important parts.)

WHAT IT IS
- Starts, stops, backs up, monitors and schedules a Minecraft Java server on Windows.
- The server keeps its own console window. The manager is a separate window.
- Closing the manager NEVER stops the server.
- While the server runs, its window's X button is greyed out (no misclick kills).

QUICK START (about 5 minutes)
This folder is one complete package: ONE package = ONE server.
  MC-SERVER\
    manager\   the program (this file is in here)
    SV\SV1\    <- put your server files here (server.jar, world, mods...)
    backups\   backups appear here by themselves
1. Install Python 3.10+ (tick "Add python.exe to PATH") and Java (Minecraft 26.1 and
   newer needs Java 25, 1.20.5-1.21.x needs 21, 1.18-1.20.4 needs 17). Once per PC.
2. Copy your server files into SV\SV1 (server.jar directly inside it). Brand-new
   server: press 1 Start once (it closes at once), open SV\SV1\eula.txt, set
   eula=true, press 1 Start again, wait for "Done", type stop in the server window.
3. Open server.properties (server stopped) and set these 3 lines:
     enable-rcon=true
     rcon.port=25575
     rcon.password=<a long password>
   RCON answers on all connections of this PC, so the password protects it.
   NEVER forward port 25575 on your router.
4. Double-click "Start Manager.bat" in the manager folder. The first time it
   installs two small helper packages by itself. Read "Messages" in the window.
5. Press 1 Start, then 4 Backup now.
Not the same jar name, or want more RAM? Open manager\config.json in Notepad:
  java_args   change server.jar, and -Xmx4G (the most RAM the server may use).
  Nothing else needs changing. Use / in paths, never a single \ .

A SECOND SERVER ON THE SAME PC
- Stop the server and close the manager, then copy the whole folder
  (MC-SERVER -> MC-SERVER2). In the copy delete manager\server_state.json,
  manager.lock, manager.log and usage.csv. Each package manages its own server.
- In the copy, give the server its own ports so they do not clash:
    server.properties:  server-port=25566   and   rcon.port=25576
    manager\config.json: "rcon_port": 25576
- The window title shows the folder name, so you can tell the managers apart.
- If a port is already used, Start refuses and tells you which one.

BUTTONS (number keys work too)
1 Start           Starts the server in its own window.
2 Stop...         Graceful stop (use this). Force kill only for a frozen server -
                  you must type KILL, unsaved progress can be lost.
3 Timers...       After N minutes: shut down, send a command, or start the server.
                  Shut down in 10 + start in 15 = scheduled restart.
4 Backup now      Backs up now, only if it is safe.
5 Backups...      Lists backups, progress and the last error.
7 RCON command... Sends one command. stop, save-off, save-on are blocked.
6 Exit            Closes the manager. The server keeps running.

Hourly backups and timers only work while the manager is open.

PLAYERS (by hand, in the server window or with 7 RCON command...)
  list                      who is online
  kick <name> <reason>      kick someone
  whitelist add <name>      add to the whitelist
  whitelist remove <name>   remove from the whitelist
  whitelist list            show the whitelist

BACKUPS
- Where:  <backups_dir>\<date_time>\<backup zip>
- When:   hourly while running, after every clean stop, and button 4.
          Never after a crash or force kill.
- The newest 5 are kept. Old ones are deleted only after a new one is verified.
- If the manager can't prove a backup is safe, it refuses with an error.

RED BANNER "WORLD SAVING IS STILL OFF"
- Press "Retry save-on" or type save-on in the server window. Don't ignore it.

RESTORE A BACKUP
1. FIRST copy the backup you want out of the backups folder (e.g. to Desktop).
   Stopping makes a new backup and deletes the oldest - maybe the one you want.
2. Stop the server (Graceful stop). Wait for STOPPED AND for the backup after
   the stop to finish (see Messages).
3. Rename the server folder to <name>-old (keep it until the restore works).
4. Make a new empty folder with the old name and extract the copied zip into it.
   server.properties and the world must sit directly inside it.
5. Start the server and check. Then delete <name>-old.

SERVER STATES
STOPPED  not running       STARTING  starting up      RUNNING  ready
STOPPING stop was sent     FAILED    crashed or its window was closed
                                     (see logs\latest.log and crash-reports\)

PROBLEMS?
- Nothing opens: run  python server_manager.py  in CMD to see the error.
- Stays STARTING / RCON not answering: check the RCON lines in server.properties,
  then restart the server.
- PASSWORD REJECTED: rcon.password doesn't match; leave rcon_password empty.
- Everything the manager did is in manager.log (the password shows as ****).

GIVING IT TO SOMEONE ELSE
- Send the whole package folder, WITHOUT your server and world: the manager folder
  (server_manager.py, Start Manager.bat, config.json, config.example.json,
  requirements.txt, README.md, this file), an empty SV\SV1 and an empty backups.
- Don't send manager.log, usage.csv, server_state.json, manager.lock.
- config.json holds only relative paths and no password, so it is safe to share.

COLOURS
- In server_manager.py search for  THEME = {  and change the #rrggbb values.
