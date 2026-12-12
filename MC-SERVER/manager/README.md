# Minecraft Server Manager

A small Windows program that **starts, stops, backs up, monitors and schedules** a
Minecraft Java server. Keeping your world safe is its top priority.

- The **Minecraft server keeps its own console window**. You can type commands and read
  the log there, as usual.
- The **manager is a separate window** with status, buttons, CPU/RAM graphs and
  messages.
- **Closing the manager never stops the server.**
- A second program, the **Mod Manager**, finds, installs, updates and removes mods. It
  changes mods only while the server is stopped and no backup is running. See
  [Mod Manager](#13-mod-manager).

Works with vanilla, Fabric, Forge and NeoForge servers.

**Contents**
1. [What you need](#1-what-you-need)
2. [Install](#2-install)
3. [First-time setup](#3-first-time-setup)
4. [Everyday use](#4-everyday-use)
5. [Backups](#5-backups)
6. [Restore a backup](#6-restore-a-backup)
7. [Troubleshooting](#7-troubleshooting)
8. [How it protects your world](#8-how-it-protects-your-world)
9. [Files](#9-files)
10. [Giving the manager to someone else](#10-giving-the-manager-to-someone-else)
11. [Test checklist](#11-test-checklist)
12. [Changing the program](#12-changing-the-program)
13. [Mod Manager](#13-mod-manager)

---

## 1. What you need

- **Windows 10 or 11.**
- **Python 3.10 or newer.**
- **Java** that fits your Minecraft version:
  - Minecraft 1.18 – 1.20.4 → Java 17
  - Minecraft 1.20.5 – 1.21.x → Java 21
  - Minecraft 26.1 and newer → **Java 25**
  - A newer Java than needed is fine for older versions; an older one is not (the server
    window opens and closes at once). If several Javas are installed, the manager picks the
    newest it can find. To choose one yourself, put its full path in `java_path`.
- **A Minecraft server folder** that already starts and runs on its own.
- **Free disk space** for backups: about 2× the size of the server folder, plus 1 GB.

## 2. Install

1. **Install Python** from <https://www.python.org/downloads/windows/>. In the installer:
   - tick **"Add python.exe to PATH"**;
   - leave **"tcl/tk and IDLE"** ticked. The window needs it.
2. **Put the package folder anywhere you like**, for example `D:\MC-SERVER`. Keep
   `manager\`, `SV\SV1\` and `backups\` together, because `config.json` finds the server
   and the backups relative to the manager folder. Inside `manager\` you need:
   - `server_manager.py`
   - `config.json` (and `config.example.json`, which explains every setting)
   - `mod_manager.py`, `mod_api.py`, `mod_files.py`, `mod_deps.py` (the Mod Manager)
   - `requirements.txt`
   - `Start Manager.bat`
   - `README.md` and `README(summary)-ForUsers.txt`
3. **Install the two helper packages.** `Start Manager.bat` does this by itself the first time
   it runs. To do it by hand, open **CMD** and run:

   ```
   cd /d C:\MinecraftManager
   pip install -r requirements.txt
   ```

   Use your own folder in the `cd` line. This installs `rcon`, which talks to the server,
   and `psutil`, which checks processes and measures CPU/RAM.

## 3. First-time setup

### 3.1 Check `config.json`

The manager is meant to be used as a **package folder**:

```
MC-SERVER\
  manager\   server_manager.py, Start Manager.bat, config.json ...
  SV\SV1\    your server files (server.jar, server.properties, world ...)
  backups\   created and filled by the manager
```

`config.json` already points to `../SV/SV1` and `../backups` (paths starting with `../` are
measured from the manager folder), and `"java_path": "java"` means "find Java by itself".
So **if you put your server files in `SV\SV1`, you can usually leave `config.json` alone.**

If your server lives somewhere else, or you need other settings, open `config.json` in
Notepad (`config.example.json` has every setting with explanations) and change these lines:

| Setting | What to put there | Example |
|---|---|---|
| `server_dir` | The server folder: the one with `server.properties` and the server jar | `"C:/MinecraftServer"` |
| `java_path` | `"java"` (found automatically) or the full path of `java.exe` | `"C:/Program Files/Java/jdk-17/bin/java.exe"` |
| `java_args` | The arguments that start your server, as a list | `["-Xms4G", "-Xmx6G", "-jar", "server.jar", "nogui"]` |
| `backups_dir` | Where backups go. It must be **outside** `server_dir`. | `"C:/MinecraftServer-backups"` |
| `backup_zip_name` | The name of the zip in each backup | `"server-backup.zip"` |

- **Paths:** write `/` (`C:/MinecraftServer`) or `\\` (`C:\\MinecraftServer`).
  A single `\` is an error, and the manager tells you the line number if you make it.
- **Finding `java.exe`:** open CMD and run `where java`. If several paths are listed,
  pick the Java version that fits your Minecraft version.
- **`java_args`:** copy everything after `java` from the `.bat` file you used to start the
  server. Each word becomes one item in quotes:
  - `java -Xmx6G -jar server.jar nogui`
    → `["-Xmx6G", "-jar", "server.jar", "nogui"]`
  - **Forge / NeoForge** usually start with `@user_jvm_args.txt @libraries/.../win_args.txt`.
    Copy those parts exactly, for example `["@user_jvm_args.txt", "@libraries/net/neoforged/neoforge/21.1.1/win_args.txt", "nogui"]`.
  - `-Xmx` is the most RAM the server may use. Leave 2–4 GB for Windows.
- **Everything else** can stay as it is. Every setting is explained under `"_help"` in
  `config.example.json`.
- Leave **`rcon_password` empty.** The manager reads the password from
  `server.properties`, so it's kept in one place.

### 3.2 Turn on RCON in `server.properties`

**First, a brand-new server needs one start by hand:** a new server jar creates
`eula.txt` with `eula=false` and stops at once. Press **1 Start** once (the server window
opens and closes), open `SV\SV1\eula.txt`, change it to `eula=true` and save. Press
**1 Start** again, wait for "Done" in the server window, then stop it (type `stop` there).
Now `server.properties` exists.

RCON lets the manager send commands like `stop`, `save-all` and `list` to the server.
**With the server stopped**, open `server.properties` and make sure these lines are there:

```
enable-rcon=true
rcon.port=25575
rcon.password=CHOOSE-A-LONG-PASSWORD
```

- **The password:** pick a long one and don't share it. Anyone who can reach the RCON port and
  knows the password can run any command on your server.
- RCON listens on **all network connections** of this PC (there is no "local only" setting
  in `server.properties`), so the password is your protection. Windows Firewall asks about
  Java the first time: allow **Private** networks only, or press Cancel if nobody else
  needs to join.
- **NEVER forward port 25575 on your router.**
- If you change `rcon.port`, also change `rcon_port` in `config.json`.
- **Optional:** `white-list=true` and `enforce-whitelist=true` allow only whitelisted
  players to join. See [Players and the whitelist](#players-and-the-whitelist).

### 3.3 First start

1. Double-click **`Start Manager.bat`** and press **1** (Server Manager). Pressing **2**
   opens the [Mod Manager](#13-mod-manager) instead.
2. Read **Messages** at the bottom of the window. The manager checks `config.json` and
   `server.properties` and lists any problem it finds.
3. Press **1 Start**. A separate console window opens with the server log. The manager
   shows **STARTING**, and then **RUNNING** when the server answers RCON.
4. Press **4 Backup now**. Messages should then say "Backup <date_time> done (… MB, … files, verified)".

If something goes wrong, see [Troubleshooting](#7-troubleshooting).

### 3.4 Desktop shortcut (optional)

Right-click `Start Manager.bat` → **Show more options** (Windows 11) → **Send to** →
**Desktop (create shortcut)**.

To skip the 1/2 menu, right-click the shortcut → **Properties** and add ` 1` (Server
Manager) or ` 2` (Mod Manager) at the end of **Target**, after the closing quote.

### 3.5 Several servers

**One package folder manages exactly one server.** For a second server, copy the whole
package folder (for example `MC-SERVER` → `MC-SERVER2`) and put the second server's files in
the copy's `SV\SV1`. Each package has its own window, log, backups and lock, so they can run
at the same time.

**Before you copy:** stop the server and close the manager (a world copied while it runs
can be inconsistent). **After you copy,** delete these files inside the copy's `manager\`
folder if they exist: `server_state.json`, `manager.lock`, `manager.log`, `usage.csv`,
`mod_manager.log`, `mod_manager.lock`, `server-files.lock`, `server-files-lock.json` and the
`mod-manager` folder. They belong to the original. If you copy a package that contains the first server's world, also
replace it with the second server's files.

Two servers on one PC must not share ports. In the copy, change:

| Where | Setting | First server | Second server |
|---|---|---|---|
| `server.properties` | `server-port` | `25565` | `25566` |
| `server.properties` | `rcon.port` | `25575` | `25576` |
| `manager\config.json` | `rcon_port` | `25575` | `25576` |

Also give each server its own `rcon.password`. The window title shows the folder that
contains `manager\`, so you can tell the managers apart. If a port is already in use when
you press Start, **Start refuses** and names the port.

## 4. Everyday use

### The buttons

Number keys 1–7 press the buttons too.

| Button | What it does |
|---|---|
| **1 Start** | Starts the server in its own console window. |
| **2 Stop...** | **Graceful stop** (use this): the server saves and shuts down, then a backup is made automatically.<br>**Force kill**: only for a frozen server. You must type `KILL`. Anything since the last save can be lost. |
| **3 Timers...** | After a number of minutes: **shut down** the server, **send a command**, or **start** the server. See [Timers](#timers). |
| **4 Backup now** | Makes a backup right away, but only if it's safe. |
| **5 Backups...** | Lists your backups, the progress of a running backup, and the last error. Has an **Open folder** button. |
| **7 RCON command...** | Sends one command to the server and shows the reply. `stop`, `save-off` and `save-on` are blocked here, because the manager controls those. |
| **6 Exit** | Closes the manager. **The server keeps running.** If a backup is running, the manager finishes it first. |

### Server states

| State | Meaning |
|---|---|
| **STOPPED** | Not running. |
| **STARTING** | Java is running, but the server isn't ready yet. Large modpacks can take minutes. |
| **RUNNING** | Ready. RCON answers. |
| **STOPPING** | `stop` was sent, and the server is saving and closing. |
| **FAILED** | The server ended without being asked: it crashed, or its console window was closed. Look at `logs\latest.log` and `crash-reports\` in the server folder. |

### Players and the whitelist

The manager doesn't manage players. Do it by hand, either in the server console or with
**7 RCON command...**:

| Task | Command |
|---|---|
| Who is online | `list` |
| Kick someone | `kick <name> <reason>` |
| Add to the whitelist | `whitelist add <name>` |
| Remove from the whitelist | `whitelist remove <name>` |
| Show the whitelist | `whitelist list` |

### Timers

- **Shut down** after N minutes. Players get warnings in the chat 10 min, 5 min, 1 min,
  30 s and 10 s before. A backup is made after the shutdown.
- **Send a command** after N minutes, for example `say Restart soon!`. Up to 10 at a time.
- **Start the server** after N minutes. This also works while the server is stopped.
  - **Scheduled restart:** shut down in 10 + start in 15. The start must be later than the
    shutdown.
  - If the backup after the shutdown is still copying, the start waits for it.
  - If the server is already running, the start timer does nothing.
- **Shutdown and command timers** need a running server and are cancelled when it stops.
- **All timers** need the manager window to stay open.

### Usage graphs

- **Java CPU %:** 100% means all CPU cores are busy, the same as Task Manager.
- **Java RAM:** usually a little above your `-Xmx`, because Java also uses memory outside
  its heap.
- **`usage.csv`:** a row is added every 5 minutes. It opens in Excel.

**Remember:** hourly backups and timers only work while the manager
window is open. The server itself doesn't need the manager.

## 5. Backups

### When backups are made

| Type | When |
|---|---|
| **hourly** | Every 60 minutes while the server is RUNNING. Change it with `backup_interval_min`. If one fails, it's tried again after 5 minutes, then 10, 20, 40 … (never longer than the normal interval). The series starts over when the server is started again. |
| **post-shutdown** | After every *clean* stop: the Stop button, a shutdown timer, or `stop` typed in the server console. Never after a crash or force kill, because the files may be half-written. |
| **manual** | **4 Backup now**, whenever it's safe. |

The newest **5** backups are kept (`keep_backups`). An old backup is deleted only after a
new one has been checked.

### Where backups go

```
<backups_dir>\
   2026-12-11_17-05-00\
      server-backup.zip      <- the whole server folder
      backup-info.json       <- time, type, size, verified
```

- **Included:** the whole server folder: worlds, player data, mods, configs, datapacks,
  `server.properties`, and the whitelist, ops and ban lists.
- **Left out:** `logs`, `crash-reports`, `cache` and `.fabric`, plus temporary files.
  Change this with `exclude_dirs` and `exclude_files`.

### How a backup stays safe

- **Server running:**
  - The manager turns world saving off, forces a full save, and waits until the server
    confirms "Saved the game".
  - It copies the files, then **always** turns saving back on.
  - Saving is off only while the files copy, usually a few seconds.
- **Server stopped:** the files are copied directly.
- **Unclear situation:** if the manager can't be sure, it **refuses with an error instead
  of copying**. Examples: the server is starting or stopping, RCON doesn't answer, or an
  unknown Java process is using the folder.
- **Server started from outside during a copy:** if someone starts the server some
  other way (for example with an old `.bat` file) while a stopped server is being backed
  up, the manager cancels that backup. It checks every few seconds between files and once
  more after the last file.
- **Checked before it counts:**
  - The zip is made in the background and then read back, testing every file.
  - Only then does it become a real backup.
  - If anything fails, the unfinished backup is deleted and your older backups are untouched.

**A red banner "WORLD SAVING IS STILL OFF"** means saving couldn't be turned back on.
Press **Retry save-on**, or type `save-on` in the server console. Don't ignore it.

## 6. Restore a backup

1. **Copy the backup you want OUT of the backups folder first**, for example to your
   Desktop.
   - Why: stopping the server makes a new backup, and the oldest backup is then deleted to
     keep only 5. That could be the very backup you want.
2. **Stop** the server with **2 Stop... → Graceful stop**. Wait for **STOPPED**, then
   **wait until Messages says the backup after the stop is done.**
   - Renaming the folder while that backup still copies would fail.
3. Rename your server folder, for example `MinecraftServer` → `MinecraftServer-old`.
   Keep it until you're sure the restore worked.
4. Create a new, empty folder with the original name.
5. Right-click the zip you copied in step 1 → **Extract All...** → extract into the new
   empty folder.
   - The server jar, `server.properties` and the world folder must sit **directly** in it,
     not one folder deeper.
6. **Start** the server with the manager, join, and check the world.
7. When everything is fine, delete the `-old` folder and the copy from step 1.

## 7. Troubleshooting

| What you see | What to do |
|---|---|
| Double-clicking `Start Manager.bat` does nothing | Open CMD in the manager folder and run `python server_manager.py`. The error is shown there. Usually Python isn't installed, or "Add to PATH" wasn't ticked. |
| "Missing ... rcon / psutil" | Run `pip install -r requirements.txt` in the manager folder. |
| "config.json ... line N" | A typo in `config.json`, often a single `\` in a path. Use `/`. |
| "backups_dir ... must be a folder outside server_dir" | Backups can't go inside the server folder, or they would back up themselves. Use a separate folder, e.g. `C:/MinecraftServer-backups`. |
| "Java not found" | Fix `java_path`. Run `where java` in CMD to find it. |
| Stays **STARTING**, "RCON not answering" | RCON isn't on, or the port or password differs. Check [3.2](#32-turn-on-rcon-in-serverproperties). The server must be restarted after changing `server.properties`. |
| "PASSWORD REJECTED" | `rcon.password` in `server.properties` doesn't match. Leave `rcon_password` empty in `config.json`. |
| "already open" | The manager is already running. Look in the taskbar. |
| "A server is already running from this folder" | A server is still running, maybe started by hand. The manager won't start a second copy. Stop the other one first. |
| A backup is refused | Read the message. It names the reason: not enough disk space, the server is starting or stopping, RCON isn't answering, and so on. Nothing was copied, and old backups are untouched. |
| Red banner **WORLD SAVING IS STILL OFF** | Press **Retry save-on**, or type `save-on` in the server console. |
| **FAILED** state | The server crashed or its window was closed. Check `logs\latest.log` and `crash-reports\`. No automatic backup is made, on purpose. |
| "Not starting: the Mod Manager ... is changing the server files" | Mods are being installed or removed. Wait until the Mod Manager says it's done, then press **1 Start** again. |
| "Backup refused: the Mod Manager ... is changing the server files" | A backup waits up to 2 minutes for a mod change to finish, then gives up without copying anything. Run the backup again afterwards. |
| Something else | `manager.log` in the manager folder records everything the manager did. The RCON password is shown as `****`. The Mod Manager writes `mod_manager.log`. |

## 8. How it protects your world

- **No copying while the server writes.** A running server is copied only after a
  confirmed full save, with saving paused. Start is blocked while a stopped server's files
  are copied, and Stop waits until the copy is done.
- **Saving is always turned back on.** If that fails, a red banner stays until it's on.
- **The manager never kills the server on its own.** It stops through RCON `stop`. The only
  kill is **Force kill**, with `KILL` typed by you.
- **No half-finished backups.** A backup counts only after it's checked, and old ones are
  deleted only after that.
- **No second server and no second manager.** Before starting, the manager looks for a
  running server from the same folder. If it can't tell, it refuses.
- **Typed commands are checked.** `stop`, `save-off` and `save-on` are blocked outside the
  Stop button, even inside `execute ... run`. Commands wait while a backup copies files.
- **Closing the manager is safe.** The server has its own window and keeps running. A
  running backup finishes first.
- **The server window can't be closed by a misclick.** While the server runs, the X button
  of its window is greyed out. Stop it with **2 Stop**, by typing `stop` in that window, or
  with Ctrl+C there (the server saves first). The window closes by itself once the server
  has stopped. To turn this off, set `LOCK_SERVER_WINDOW_CLOSE = False` in SECTION 1.
- **Mod changes never overlap a start or a backup.** Both programs share one Windows file
  lock (`server-files.lock`). Starting the server, every backup copy, and every mod change
  must hold it, so only one of them can run at a time. Windows releases the lock by itself
  if a program crashes, so it can't get stuck.

## 9. Files

**In the manager folder:**

| File | What it is |
|---|---|
| `server_manager.py` | The program |
| `mod_manager.py` | The Mod Manager window |
| `mod_api.py`, `mod_files.py`, `mod_deps.py` | Mod Manager parts: Modrinth/CurseForge, safe file changes, dependency and compatibility checks |
| `Start Manager.bat` | Opens either program (menu 1/2) without a console window |
| `config.json` | Your settings (ready for the package layout) |
| `config.example.json` | Example settings with explanations (`"_help"`) |
| `requirements.txt` | The packages to install with pip |
| `README.md`, `README(summary)-ForUsers.txt` | This guide and a quick-start page |
| `manager.log` (+ `.1` `.2` `.3`) | *Created by the program.* What the manager did, max 1 MB each. |
| `usage.csv` | *Created by the program.* CPU/RAM history. |
| `server_state.json`, `manager.lock` | *Created by the program.* Used to reconnect to a running server and to allow only one manager. Don't delete them while the manager is open. |
| `server-files.lock`, `server-files-lock.json` | *Created by both programs.* The shared lock for server files, and a note saying who holds it. Safe to leave; never delete them while either program is open. |
| `mod_manager.log`, `mod_manager.lock` | *Created by the Mod Manager.* Its log, and the "only one Mod Manager" lock. |
| `mod-manager\` | *Created by the Mod Manager* (setting `mod_data_dir`). `backups\` = every mod file it replaced or removed, `staging\` = downloads being checked, `cache\` = online lookups, `installed.json` = where each installed mod came from, `journal.json` = only exists while a mod change is being written. |

**In the backups folder:** one folder per backup, containing the zip and
`backup-info.json`. Folders starting with `.tmp-` are unfinished. The manager removes them
itself.

## 10. Giving the manager to someone else

**Send the whole package folder** (`MC-SERVER`), without your server and world:

- `manager\` with `server_manager.py`, `mod_manager.py`, `mod_api.py`, `mod_files.py`,
  `mod_deps.py`, `Start Manager.bat`, `config.json`,
  `config.example.json`, `requirements.txt`, `README.md`, `README(summary)-ForUsers.txt`
- an **empty** `SV\SV1`
- an **empty** `backups`

**Don't send:** `manager.log`, `usage.csv`, `server_state.json`, `manager.lock`,
`mod_manager.log`, `mod_manager.lock`, `server-files.lock`, `server-files-lock.json` and the
`mod-manager` folder (these are created on each PC), and never your server folder, world or backups.

`config.json` only holds relative paths and no password, so it is safe to share, unless
you put your CurseForge API key in it (`curseforge_api_key`): then empty that line first. They need
**Python and Java**, put their server in `SV\SV1`, add the 3 RCON lines
([3.2](#32-turn-on-rcon-in-serverproperties)) and double-click `Start Manager.bat`. The first run installs the two
helper packages by itself. The RCON password stays only in their `server.properties`.

## 11. Test checklist

Do this once after setup:

- [ ] Open the manager. **Messages** shows no warnings about `config.json` or `server.properties`.
- [ ] **1 Start.** The server console opens, and the manager shows STARTING, then RUNNING.
- [ ] **7 RCON command...** → `say hello`. It appears in the game.
- [ ] **4 Backup now** while you're in the game. Messages says "… done (… verified)", and the backup
      is in `backups_dir`.
- [ ] Close the manager with **6 Exit**. The server keeps running. Open the manager again;
      it says "Re-attached to the running server".
- [ ] Open the manager a second time. You get "already open".
- [ ] **3 Timers...** → shut down in 2 minutes + start in 3 minutes. You see the chat
      warnings, the server stops, a backup is made, and the server starts again.
- [ ] Type `stop` in the server console. The manager shows STOPPED (not FAILED) and makes
      a backup.

Mod Manager (with the server stopped, after a backup):

- [ ] `Start Manager.bat` → **2**. The status line is green, and **Minecraft** and
      **Loader** show your server's version and loader.
- [ ] **Installed mods** lists your mods. Press **Identify online**; most get a **Source**.
- [ ] Start the server with the Server Manager. The Mod Manager turns red and **Remove** /
      **Install** stay disabled. Stop the server again.
- [ ] **Browse & install** → search a small server-side mod → pick a version →
      **Install selected version...** → read the plan → **Install**. Start the server and
      press **Check server log...**.
- [ ] Remove that mod again. It appears in **Open mod backups**.

## 12. Changing the program

- **Settings:** change `config.json`, then close and reopen the manager.
- **Colours:** in `server_manager.py`, search for `THEME = {`. Each colour has a comment
  saying what it's for.
- **The code:** `server_manager.py` is split into numbered **SECTIONS**. Search for
  `SECTION`. Each one starts with *What this does* and *Safe to change* notes. Lines marked
  `SAFETY:` explain a protection, so think twice before changing those.

| Section | Contents |
|---|---|
| 1 | Imports & constants |
| 2 | Config |
| 3 | Logging |
| 4 | Event queue, shared server-files lock |
| 5 | RCON |
| 6 | Server process |
| 7 | Backups |
| 8 | Timers |
| 9 | CPU/RAM |
| 10 | Window |
| 11 | Startup |

The Mod Manager is split by job: `mod_api.py` (Modrinth and CurseForge), `mod_files.py`
(reading jars and the safe file changes), `mod_deps.py` (dependencies and compatibility)
and `mod_manager.py` (the window). It reuses the config, logging, theme and server
detection from `server_manager.py`.

## 13. Mod Manager

Open it with `Start Manager.bat` → **2**. It reads the same `config.json` and can be open
at the same time as the Server Manager.

### When it can change mods

Installing, updating and removing work only when **all** of these are true. Otherwise the
buttons are greyed out and the red status line says why.

- **The server is stopped**, not running, starting or stopping. The Mod Manager asks the
  Server Manager's state file and also looks for a Java process running from the server
  folder. **If it can't tell, it refuses.**
- **Nothing else is using the server files:** no backup copy, no server start, and no other
  mod change. This is the shared lock described in
  [How it protects your world](#8-how-it-protects-your-world).
- **The paths in `config.json` are valid.**

It checks the server again right before it writes anything. If a server shows up during
a change, the change is undone.

### Installed mods

- Lists every `.jar` directly in the mods folder, with name, version, loader, Minecraft
  versions, source and a **Check**. Subfolders and `.disabled` files are left alone.
- **Identify online** looks up each file's checksum on Modrinth (and on CurseForge if you
  have a key). This is how it knows exactly which mod and version a file is.
- **Remove selected...** *moves* the files to `mod-manager\backups\<date>-remove`. It never
  deletes them. It warns you if other installed mods need them.
- **Check server log...** scans `logs\latest.log` and the newest crash report for known
  mod loading errors. Use it after the first start with new mods.

### Browse & install

1. Pick **Modrinth** or **CurseForge**, type a search, and press Enter.
2. Select a mod. Only versions for your loader and Minecraft version are listed.
3. Select a version and press **Install selected version...**.
4. The Mod Manager downloads the mod and every **required** dependency to
   `mod-manager\staging`. It checks each download's size and checksum and that the jar
   is valid, then reads its metadata. Nothing is in the mods folder yet.
5. A plan window shows each file: **install**, **UPDATE / REPLACE**, **keep installed**
   or **MISSING**.
   - Replacing a file needs the **Replace** box ticked. The old file goes to
     `mod-manager\backups`.
   - Warnings need the **I have read the warnings** box ticked.
   - **Install** stays disabled when something is incompatible, or when a required
     dependency can't be found. In that case it tells you what's missing instead of
     guessing.
6. **Install** writes the whole plan as one change. If anything fails, every file is put
   back as it was.

Optional dependencies are listed but never installed automatically.

### What the Check column means

| Check | Meaning |
|---|---|
| **Compatible (metadata)** | The loader, Minecraft version and dependencies in the mod's own metadata match this server. **Not a guarantee.** Start the server and use **Check server log**. |
| **Potentially incompatible** | Something doesn't match cleanly. Examples: an installed dependency outside the asked version range, a beta or alpha version, a Fabric mod on Quilt, or an online listing for other Minecraft versions. Read the text. |
| **Unknown** | Not enough information to decide, for example no metadata or a version rule it can't read. |
| **Incompatible** | Wrong loader or Minecraft version, a client-only mod, a missing required mod, the same mod installed twice, or a mod that declares a conflict with one you have. |

### If something was interrupted

If the PC or the program stops in the middle of a mod change, the next start shows
**Interrupted mod change found** and a **Recover...** button. With the server stopped,
Recover puts every file the change touched back as it was, using the backups it made
first. Files it can't positively identify are not deleted.

### Settings in `config.json`

All are optional. Empty means "use the default".

| Setting | Default | What it is |
|---|---|---|
| `mods_dir` | `<server_dir>/mods` | The mods folder. Must be inside `server_dir`. |
| `mod_data_dir` | `mod-manager` next to `config.json` | Downloads, mod backups, cache. Not inside the mods folder or `backups_dir`. |
| `minecraft_version` | detected | For example `"1.20.1"`. Set it if detection fails. |
| `mod_loader` | detected | `"fabric"`, `"quilt"`, `"forge"` or `"neoforge"`. |
| `curseforge_api_key` | CurseForge off | Your own key from <https://console.curseforge.com>. You can also set the `CURSEFORGE_API_KEY` environment variable instead. The key is shown as `****` in the logs. |

### Limits

- The checks read the mods' metadata. They can't find every conflict, because some only
  show up when the server runs. Always start the server once and use **Check server log**.
- A server started by hand (its own `.bat`) is detected only if it's a Java process
  running from the server folder.
- Mod backups are never deleted automatically. Clear old folders in
  `mod-manager\backups` yourself.
- Some CurseForge authors block downloads by other programs. Those mods are marked
  Incompatible with a note to download them from the website.
