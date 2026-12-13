# Server1 – Minecraft server installer, starter and managers

**Top priorities: lightweight, data integrity, fully customizable.**

- **Lightweight.** Plain Python with two small packages (`rcon`, `psutil`). No web panel, Docker or database.
- **Data integrity.** Backups are verified, unsafe backups are refused, and a server is never force-killed on its own.
- **Fully customizable.** Settings in each server's `config.json`, colours in `THEME`, and commented source code (MIT license).

![Server1-Installer (left) and the Server Manager (right), shown with demo data](docs/server1-windows.png)

[![Support me on Ko-fi](https://img.shields.io/badge/Ko--fi-Support%20me-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/tamminh150809)

Server1 sets up and runs **any number of Minecraft Java servers** on one Windows PC. Each
server is fully independent: its own folder, settings, logs, backups and ports.

- **Server1-Installer** creates a new server (Vanilla, Paper, Purpur, Fabric, Quilt, Forge
  or NeoForge), imports a server from a `.zip`, or adds a server folder you already have.
  It downloads only from the official sources, finds or installs the right Java, and
  configures everything. You never edit paths by hand.
- **ServerStarter** lists every server and opens its programs.
- The **Server Manager** starts, stops, backs up, monitors and schedules one server.
  Keeping your world safe is its top priority. The Minecraft server keeps its own console
  window, and **closing the manager never stops the server**.
- The **Mod Manager** finds, installs, updates and removes mods of a modded server
  (Fabric, Quilt, Forge, NeoForge). It changes mods only while the server is stopped and no
  backup is running.

**Contents**
1. [What you need](#1-what-you-need)
2. [Quick start](#2-quick-start)
3. [The Server1 folder](#3-the-server1-folder)
4. [Server1-Installer](#4-server1-installer)
5. [ServerStarter](#5-serverstarter)
6. [Several servers](#6-several-servers)
7. [Moving, copying and sharing](#7-moving-copying-and-sharing)
8. [Everyday use of the Server Manager](#8-everyday-use-of-the-server-manager)
9. [Backups](#9-backups)
10. [Restore a backup](#10-restore-a-backup)
11. [Troubleshooting](#11-troubleshooting)
12. [How it protects your world](#12-how-it-protects-your-world)
13. [Files](#13-files)
14. [Mod Manager](#14-mod-manager)
15. [Test checklist](#15-test-checklist)
16. [Changing the program](#16-changing-the-program)

---

## 1. What you need

- **Windows 10 or 11.**
- **Python 3.10 or newer** from <https://www.python.org/downloads/windows/>. In its installer,
  tick **"Add python.exe to PATH"** and leave **"tcl/tk and IDLE"** ticked (the windows need
  it). If Python is missing, `ServerStarter.bat` offers to install it for you.
- **Java** is handled by Server1-Installer. It uses a fitting Java that is already installed,
  or (after asking) downloads Eclipse Temurin into Server1's own `runtime` folder. For
  reference: Minecraft 1.18–1.20.4 → Java 17, 1.20.5–1.21.x → Java 21, 26.1 and newer → Java 25.
- **An internet connection** for creating servers (downloads) and for the Mod Manager.
- **Free disk space**: the server itself, plus about 2× its size for backups, plus 1 GB.

The two Python packages the managers need (`rcon`, `psutil`) are installed automatically the
first time you run `ServerStarter.bat`.

## 2. Quick start

1. Put the `Server1` folder anywhere, for example `D:\Server1`.
2. Double-click **`Server1-Installer.bat`**. Its window opens on **Create**: type a name, pick
   the Minecraft version and the server software, set the RAM, tick the Minecraft EULA and
   press **Create server**. (Or use the **Import** tab for a zipped server.)
3. **Finish the setup.** When the server is ready, a window lists its settings files. Open
   **server.properties** (the game: name in the server list, players, difficulty, game mode...)
   and **config.json** (RAM, backups), change what you like, save, and press **Done**.
4. Double-click **`ServerStarter.bat`**, pick your server, then **Server Manager**.
5. In the Server Manager press **1 Start**. The server opens in its own console window. The
   manager shows **STARTING**, then **RUNNING**.
6. Press **4 Backup now** once to check that backups work.

If you didn't accept the EULA in the installer, the server stops at once on the first start:
open the server folder (ServerStarter → your server → **O**), open `server\eula.txt`, change it
to `eula=true`, save, and press **1 Start** again.

## 3. The Server1 folder

```
Server1\
  ServerStarter.bat          open the programs of any server
  Server1-Installer.bat      create / import / add servers
  README.md, README (summary).txt
  program\                   the programs, shared by all servers (nothing of yours is stored here)
    manager\                 Server Manager + Mod Manager (+ config.example.json)
    installer\               Server1-Installer
    starter\                 ServerStarter
    common\                  shared code of the installer and the starter
  servers\                   your servers (the installer's default place)
    <name>\                  ONE server = one folder
      server\                the Minecraft server: server.properties, world, mods, ...
      manager\               this server's config.json, logs, state, Mod Manager data
      backups\               this server's backups
      server1-installation.json   this installation's identity (don't edit or delete)
  ServerRegistry\servers.json     the server list (kept up to date automatically)
  runtime\                   Java downloaded by the installer (only if it was needed)
```

- Every program reads **only** the `config.json` of the server it was opened for, and writes
  its logs, locks and state **only** next to that file. Two servers never share a file.
- Paths inside Server1 are stored **relative**, so the whole folder can be moved or renamed
  (see [7](#7-moving-copying-and-sharing)).
- `program\` holds only program files. Don't put servers or settings there.

## 4. Server1-Installer

Double-click `Server1-Installer.bat` (or ServerStarter → **I**). A window opens with four tabs:

| Tab | What it does |
|---|---|
| **Create** | Downloads and sets up a brand-new server. |
| **Import** | Turns a zipped server folder into a Server1 server. |
| **Add existing** | Adds a folder that already has a `manager\config.json` (an older package, a copy, or a server you removed from the list). |
| **Check** | Checks Python, the Python packages, and the Java of every server, and offers to fix what is missing. |

New servers always go into **`Server1\servers\`**: the installer doesn't ask where. A step
asks its remaining questions in small windows (for example *Download Java?* or the summary
with *Install now?*); **No** or closing such a window cancels. The bar and the log at the
bottom show what it is doing.

Prefer a text menu? `python program\installer\server1_installer.py --console` asks the same
questions in the console (menu options 1–4 = the four tabs; typing `back` cancels).

**The installer never overwrites anything:**
it refuses a name or folder that already exists, builds every new server in a temporary
folder and moves it into place only when it is complete. If anything fails, the unfinished
files are removed and nothing is registered.

### 4.1 Create a new server

1. **Name** – the folder name in `servers\`, for example `Survival` or `Creative 2`. Letters
   A–Z, digits, spaces and `- _ . ( )`. A name already used (also with other upper/lower case)
   is shown in red and **Create server** stays grey.
2. **Minecraft version** – the newest releases are listed; **Another version...** accepts any
   release version.
3. **Server software** – only the software that really offers this Minecraft version is shown:

   | Software | For |
   |---|---|
   | Vanilla | the official Mojang server, no mods or plugins |
   | Paper | fast server with Bukkit/Spigot plugins (no mods) |
   | Purpur | Paper fork with extra settings, plugins (no mods) |
   | Fabric | lightweight mod loader (Fabric mods) |
   | Quilt | Fabric-compatible mod loader (Quilt and most Fabric mods) |
   | Forge | classic mod loader (Forge mods) |
   | NeoForge | modern Forge successor (NeoForge mods) |

4. **Java** – the installer reads which Java this Minecraft version needs (from Mojang), then
   looks in Server1's `runtime` folder, `JAVA_HOME`, `PATH` and the usual install folders. If
   none fits, it asks to download **Eclipse Temurin** (about 50 MB) into `runtime\`.
5. **RAM** – the most memory the server may use (`-Xmx`). The suggestion leaves room for Windows.
6. **Ports** – chosen for you: the first game port and RCON port that no other registered
   server uses and nothing on the PC is listening on (25565 / 25575 for the first server, then
   25566 / 25576 ...).
7. **Minecraft EULA** – <https://aka.ms/MinecraftEULA>. Not ticked by default; the server then
   waits until you set `eula=true` yourself.
8. A **summary** is shown; **Install now?** starts the download.
9. **Finish the setup** – a window lists the files to look through before the first start,
   each with an **Open** button (Notepad):
   - `server\server.properties` – the game: `motd` (the name in the server list),
     `max-players`, `difficulty`, `gamemode`, `pvp`, `white-list`, `view-distance`. A new server's
     file already contains these, set to Minecraft's defaults. Leave `server-port`, `rcon.port`
     and `rcon.password` as they are.

     **`online-mode` – who can join.** `true` (the default): only players logged in with a
     **Microsoft account that owns Minecraft** can join. Players with an *offline* launcher
     account (for example an Offline account in Prism Launcher) are disconnected, and the
     server log shows only `<name> lost connection: Disconnected`. `false`: anyone can join
     under any name, including yours, so set it only for trusted players and turn on
     `white-list=true` (then `/whitelist add <name>`) if others can reach the server.
   - `manager\config.json` – RAM (`-Xms`/`-Xmx` in `java_args`) and backups (`keep_backups`,
     `backup_interval_min`); see *Settings* in [8](#8-everyday-use-of-the-server-manager).
   - `server\eula.txt` – only if you didn't accept the EULA.

   The text menu and the command line print the same list.

What the installer sets up for you:
- the server software, downloaded from the official source and checked against its published
  checksum (Mojang, PaperMC, PurpurMC, FabricMC, QuiltMC, MinecraftForge, NeoForged);
  Forge/NeoForge/Quilt run their official installer;
- `server.properties` with the ports and **RCON turned on with a random password** (the
  password is stored only in `server.properties`; `config.json` keeps `rcon_password` empty);
- `manager\config.json` with relative paths (`../server`, `../backups`), the Java path, the
  start arguments, the RCON port, the Minecraft version and the mod loader;
- the entry in the server list, so ServerStarter shows the server at once.

### 4.2 Import a server from a .zip

1. Choose the zip (**Browse...**, or paste its path).
2. Check the name: it is suggested from the zip's file name.
3. Press **Import server**. The installer asks for the RAM (the old start script's setting
   is suggested) and shows what it detected before **Import as ...?**.
4. **Finish the setup** as after creating a server.

The installer then:
- **checks the zip first**: it refuses damaged or encrypted zips, paths that would write outside
  the target folder, modpack exports (`.mrpack` / CurseForge client packs: use the *server pack*
  zip instead), zips with no server in them, and zips with more than one server;
- finds the server inside the zip, even one folder deep, and imports only that folder;
- checks there is enough disk space, then unpacks into a temporary folder;
- **detects** the software, Minecraft version and start command (Vanilla, Paper/Purpur and other
  Paper forks, Fabric, Quilt, Forge, NeoForge, including `run.bat` / `@user_jvm_args.txt`
  servers) and the RAM setting of the old start script. If something can't be detected, it asks
  (command line: `--jar`, `--minecraft`, `--software-type`);
- keeps the server's own game port if it is free, otherwise gives it a free one, and keeps its
  RCON password (or creates one);
- leaves the server's EULA setting as it is (it asks only if it isn't accepted yet).

### 4.3 Register an existing installation

Point it at a folder that contains `manager\config.json` (for example an older
`MC-SERVER` package with `manager\`, `SV\SV1` and `backups\`). It checks the config, detects the
software, asks for the display name and adds it to the list. The folder itself is not moved.

- **A copy** of a registered server (same identity) gets a **new identity**, so both can be used.
  The original's logs, usage history and state in the copy's `manager\` folder are **moved** (not
  deleted) into `manager\copied-from-original-<date>`.
- If its ports are already used by another registered server, it offers **free ports** and
  writes them into `server.properties` and `config.json` (command line: kept only with
  `--keep-ports`). Two servers on the same ports can't run together, and each manager would
  take the other's server for its own.

### 4.4 Check dependencies

Shows whether Python, `rcon`, `psutil` and `tkinter` are fine, and whether every server's Java
exists and fits its Minecraft version. It asks before installing packages or fixing a Java path.

### 4.5 Command line (optional)

Everything also works without questions, for scripts:

```
python program\installer\server1_installer.py create --name Survival --minecraft 1.21.1 --software fabric --ram 6
python program\installer\server1_installer.py import --zip "C:\Downloads\MyServer.zip" --name "My Server"
python program\installer\server1_installer.py register --folder "D:\Old\MC-SERVER"
python program\installer\server1_installer.py check --fix
python program\installer\server1_installer.py software --minecraft 1.21.1
```

More options: `--parent`, `--game-port`, `--rcon-port`, `--java`, `--download-java`,
`--accept-eula` (only if you accept the Minecraft EULA). `--help` lists them all. Exit code
0 = done, 2 = error (nothing changed), 3 = cancelled.

## 5. ServerStarter

Double-click **`ServerStarter.bat`**:

```
===================================
         SERVER1 - STARTER
===================================
Select a server:

 1. Survival              Fabric 1.21.1
 2. Creative              Paper 1.21.1

 I. Install or import a server (Server1-Installer)
 R. Refresh the list
 0. Exit
```

Pick a server, then a program:

```
===================================
         Survival - MANAGER
===================================
 1. Server Manager
 2. Mod Manager

 O. Open the server folder
 0. Back
```

- Only programs that fit the server are listed: the **Mod Manager** appears only for Fabric,
  Quilt, Forge and NeoForge servers.
- The program opens **without a console window**, for that server only (its own
  `config.json`, working folder = its own `manager\` folder). The window title names the server.
- The starter window then closes after 5 seconds. **Press any key** to go back to the menu
  instead, for example to open another server's manager.
- The list is checked every time it is shown:
  - a server folder that was **renamed or moved** (inside `servers\` or next to another
    registered server) is found again by its identity and the list is updated;
  - a server that **can't be found** is shown as `[NOT AVAILABLE: ...]` and is never started.
    Its menu offers **F. Forget**: it removes the entry from the list after you type its exact
    name. **No files are deleted.**
  - server folders in `servers\` that are **not in the list** (for example after you removed one
    by mistake) are shown with **A. Add them**;
  - a **copy** of a registered server is pointed out; add it with the installer (**Add existing**).

**Desktop shortcut to one server:** right-click `ServerStarter.bat` → **Show more options** →
**Send to** → **Desktop (create shortcut)**. In the shortcut's **Properties**, add the server
and program at the end of **Target**, after the closing quote, for example ` Survival 1`
(Server Manager) or ` "Creative 2" 2` (Mod Manager). Numbers from the menu work too.

`ServerStarter.bat --list` prints the server list as JSON.

## 6. Several servers

Each server is a separate installation. Nothing is shared between them except the program
files in `program\`:

| Per server (in `servers\<name>\`) | Shared |
|---|---|
| server files, world, mods | the program files in `program\` |
| `config.json`, logs, state, locks, CPU/RAM history | the server list `ServerRegistry\servers.json` |
| backups | Java downloaded into `runtime\` (read-only use) |
| game port and RCON port, RCON password | |

- You can run several servers and their managers **at the same time**. Each manager watches
  only its own server (it finds it by its own folder and its own RCON port).
- The installer gives every server **its own ports**. Players connect to `your-address:port`
  (the game port, shown in the summary and in `server.properties` as `server-port`). If you
  change a port by hand, change `server-port` / `rcon.port` in `server.properties` and
  `rcon_port` in `manager\config.json`, and keep them different from your other servers. If a
  port is already in use when you press Start, **Start refuses** and names the port.
- Updating Server1 (a newer `program\` folder) updates the programs of all servers at once.

## 7. Moving, copying and sharing

- **Move or rename the whole `Server1` folder** whenever you like (stop the servers and close
  the managers first). Everything inside it is stored relative to it and keeps working.
- **Rename or move one server folder** within `servers\`: ServerStarter finds it again by itself.
  Moved somewhere else: use Server1-Installer → **Add existing** on its new place (the old entry
  then shows NOT AVAILABLE; use **F. Forget** on it).
- **Servers outside the Server1 folder** (added with **Add existing**, or made with
  `--parent` on the command line) are stored with their full path. They keep working when only the Server1 folder moves.
- **Another PC:** copy the whole `Server1` folder, then run Server1-Installer → **Check**
  there. It fixes Java paths that don't exist on that PC.
- **Copying a server:** stop it first, copy its folder inside `servers\`, then add the copy
  (**Add existing**). It gets its own identity, its own ports and a clean history.
- **Giving a server to someone:** stop it, zip its `server` folder (or the whole server folder),
  and let them import the zip with their Server1-Installer.
- **Sharing Server1 itself:** share the `Server1` folder **without** `servers\` (except the
  placeholder text file), `ServerRegistry\` and `runtime\`. `config.json` files hold no
  passwords, but they can hold your CurseForge API key (`curseforge_api_key`).

## 8. Everyday use of the Server Manager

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

`white-list=true` and `enforce-whitelist=true` in `server.properties` allow only whitelisted
players to join.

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

**Remember:** hourly backups and timers only work while the manager window is open. The
server itself doesn't need the manager.

### RCON and its password

RCON lets the manager send commands like `stop`, `save-all` and `list` to the server. The
installer turns it on and sets a random password in `server.properties`.

- RCON listens on **all network connections** of this PC (there is no "local only" setting in
  `server.properties`), so the password is your protection. Windows Firewall asks about Java
  the first time: allow **Private** networks only, or press Cancel if nobody else needs to join.
- **NEVER forward the RCON port on your router.** Only the game port needs forwarding.
- Leave `rcon_password` in `config.json` **empty**. The manager reads the password from
  `server.properties`, so it's kept in one place.

### Settings

Each server's settings are in `servers\<name>\manager\config.json` (ServerStarter → server →
**O** opens the folder). The installer fills it in; `program\manager\config.example.json`
explains every setting under `"_help"`, and any of them may be added to a server's
`config.json`. Change it only while that server's managers are closed, then reopen them.

- **Paths:** write `/` (`C:/MinecraftServer`) or `\\` (`C:\\MinecraftServer`). A single `\` is
  an error, and the manager tells you the line number. Paths starting with `../` are measured
  from the `manager` folder.
- **`java_args`:** everything after `java` in the start command, one word per item, for example
  `["-Xms2G", "-Xmx6G", "-jar", "server.jar", "nogui"]`. Forge/NeoForge use
  `["@user_jvm_args.txt", "@libraries/.../win_args.txt", "nogui"]`. `-Xmx` is the most RAM the
  server may use. Leave 2–4 GB for Windows.

## 9. Backups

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
servers\<name>\backups\
   2026-12-11_17-05-00\
      <name>-backup.zip      <- the whole server folder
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
- **Server started from outside during a copy:** if someone starts the server some other way
  while a stopped server is being backed up, the manager cancels that backup. It checks every
  few seconds between files and once more after the last file.
- **Checked before it counts:**
  - The zip is made in the background and then read back, testing every file.
  - Only then does it become a real backup.
  - If anything fails, the unfinished backup is deleted and your older backups are untouched.

**A red banner "WORLD SAVING IS STILL OFF"** means saving couldn't be turned back on.
Press **Retry save-on**, or type `save-on` in the server console. Don't ignore it.

## 10. Restore a backup

1. **Copy the backup you want OUT of the backups folder first**, for example to your
   Desktop.
   - Why: stopping the server makes a new backup, and the oldest backup is then deleted to
     keep only 5. That could be the very backup you want.
2. **Stop** the server with **2 Stop... → Graceful stop**. Wait for **STOPPED**, then
   **wait until Messages says the backup after the stop is done.**
   - Renaming the folder while that backup still copies would fail.
3. Close the manager. Rename the server's `server` folder, for example `server` → `server-old`.
   Keep it until you're sure the restore worked.
4. Create a new, empty folder called `server` in the same place.
5. Right-click the zip you copied in step 1 → **Extract All...** → extract into the new
   empty folder.
   - The server jar, `server.properties` and the world folder must sit **directly** in it,
     not one folder deeper.
6. Open the manager, **Start** the server, join, and check the world.
7. When everything is fine, delete the `-old` folder and the copy from step 1.

## 11. Troubleshooting

| What you see | What to do |
|---|---|
| "Python 3.10 or newer was not found" | Install Python (ServerStarter offers it) with "Add python.exe to PATH" ticked, then open `ServerStarter.bat` again. |
| A manager says "no config.json at ..." | It was opened directly from `program\manager`. Open it with `ServerStarter.bat`. |
| Joining fails with **"Incompatible client! Please use X"** although your game is version X | A mod is changing the version your client reports. With **ViaFabricPlus**: in Multiplayer, click its version button (top left) and choose your game's own version. |
| You are **disconnected while joining**; the server log shows only `<name> lost connection: Disconnected` | The server has `online-mode=true` and you use an **offline** launcher account. Play with a Microsoft account, or set `online-mode=false` in `server.properties` (only for trusted players; see 4.1 step 9). |
| "Missing ... rcon / psutil" | Open `ServerStarter.bat`: it installs them. Or Server1-Installer → **Check**. |
| A server shows **[NOT AVAILABLE: ...]** | Its folder was deleted, or moved where Server1 doesn't look. Move it back into `servers\`, or add it at its new place (installer → **Add existing**), then **F. Forget** the old entry. |
| "... is a COPY of ..." | Add the copy (installer → **Add existing**) so it gets its own identity and ports. |
| "The server list ... can't be read" | `ServerRegistry\servers.json` is damaged. It was not changed. Close every Server1 program and rename `servers.json.bak` (the previous version) to `servers.json`. |
| "Java not found" or the server window closes at once | Server1-Installer → **Check** finds or downloads a fitting Java and fixes `java_path`. |
| The server stops at once on the first start | The EULA isn't accepted: set `eula=true` in `server\eula.txt` (see [2](#2-quick-start)). |
| "config.json ... line N" | A typo in that server's `config.json`, often a single `\` in a path. Use `/`. |
| "backups_dir ... must be a folder outside server_dir" | Backups can't go inside the server folder, or they would back up themselves. |
| Stays **STARTING**, "RCON not answering" | RCON is off, or the port or password differs. Check `enable-rcon=true`, `rcon.port` (= `rcon_port` in `config.json`) and `rcon.password` in `server.properties`. Restart the server after changing it. |
| "PASSWORD REJECTED" | `rcon.password` in `server.properties` doesn't match. Leave `rcon_password` empty in `config.json`. |
| "already open" | That server's manager is already running. Look in the taskbar (the title names the server). |
| "A server is already running from this folder" | A server is still running, maybe started by hand. The manager won't start a second copy. Stop the other one first. |
| Start refuses because a port is in use | Another program or server uses it. Give this server other ports (see [6](#6-several-servers)). |
| A backup is refused | Read the message. It names the reason: not enough disk space, the server is starting or stopping, RCON isn't answering, and so on. Nothing was copied, and old backups are untouched. |
| Red banner **WORLD SAVING IS STILL OFF** | Press **Retry save-on**, or type `save-on` in the server console. |
| **FAILED** state | The server crashed or its window was closed. Check `logs\latest.log` and `crash-reports\`. No automatic backup is made, on purpose. |
| "Not starting: the Mod Manager ... is changing the server files" | Mods are being installed or removed. Wait until the Mod Manager says it's done, then press **1 Start** again. |
| "Backup refused: the Mod Manager ... is changing the server files" | A backup waits up to 2 minutes for a mod change to finish, then gives up without copying anything. Run the backup again afterwards. |
| An installation failed | Read the message: nothing was changed and no unfinished folder is left. Logs of Forge/NeoForge/Quilt installers are kept in that server's `manager\install-*.log` when the install succeeds. |
| Something else | `manager.log` in the server's `manager` folder records everything the manager did. The RCON password is shown as `****`. The Mod Manager writes `mod_manager.log`. |

## 12. How it protects your world

- **No copying while the server writes.** A running server is copied only after a
  confirmed full save, with saving paused. Start is blocked while a stopped server's files
  are copied, and Stop waits until the copy is done.
- **Saving is always turned back on.** If that fails, a red banner stays until it's on.
- **The manager never kills the server on its own.** It stops through RCON `stop`. The only
  kill is **Force kill**, with `KILL` typed by you.
- **No half-finished backups.** A backup counts only after it's checked, and old ones are
  deleted only after that.
- **No second server and no second manager.** Before starting, the manager looks for a
  running server from the same folder. If it can't tell, it refuses. Each server allows one
  Server Manager and one Mod Manager.
- **Typed commands are checked.** `stop`, `save-off` and `save-on` are blocked outside the
  Stop button, even inside `execute ... run`. Commands wait while a backup copies files.
- **Closing the manager is safe.** The server has its own window and keeps running. A
  running backup finishes first.
- **The server window can't be closed by a misclick.** While the server runs, the X button
  of its window is greyed out. Stop it with **2 Stop**, by typing `stop` in that window, or
  with Ctrl+C there (the server saves first). The window closes by itself once the server
  has stopped. To turn this off, set `LOCK_SERVER_WINDOW_CLOSE = False` in SECTION 1 of
  `server_manager.py`.
- **Mod changes never overlap a start or a backup.** Both programs share one Windows file
  lock (`server-files.lock`). Starting the server, every backup copy, and every mod change
  must hold it, so only one of them can run at a time. Windows releases the lock by itself
  if a program crashes, so it can't get stuck.
- **Servers never touch each other.** Each server's programs use only that server's folder,
  `config.json` and ports. The starter refuses to open two list entries that point at the
  same server folder, and never opens a server whose identity doesn't match the list.
- **The installer and the starter never delete your files.** They never overwrite an existing
  folder, write the server list atomically (with a `.bak` of the previous version), and
  "Forget" only removes a list entry.

## 13. Files

**In the Server1 folder:**

| File | What it is |
|---|---|
| `ServerStarter.bat` | Opens the programs of any server (menu, or a server and program as arguments) |
| `Server1-Installer.bat` | Creates, imports and registers servers |
| `program\manager\server_manager.py` | The Server Manager |
| `program\manager\mod_manager.py` | The Mod Manager window |
| `program\manager\mod_api.py`, `mod_files.py`, `mod_deps.py` | Mod Manager parts: Modrinth/CurseForge, safe file changes, dependency and compatibility checks |
| `program\manager\config.example.json` | Every setting with explanations (`"_help"`) |
| `program\manager\requirements.txt` | The Python packages the managers need |
| `program\installer\*.py` | Server1-Installer (see [16](#16-changing-the-program)) |
| `program\starter\server_starter.py` | ServerStarter |
| `program\common\server1_common.py` | The server list, identities, paths and ports, used by the installer and the starter |
| `ServerRegistry\servers.json` (+ `.bak`, `.lock`) | *Created automatically.* The server list, its previous version, and its lock |
| `runtime\temurin-<N>-jre\` | *Created by the installer if needed.* A Java downloaded for your servers |

**In each server's folder (`servers\<name>\`):**

| File | What it is |
|---|---|
| `server1-installation.json` | The installation's identity (a unique id). Don't edit or delete it. |
| `server\` | The Minecraft server |
| `backups\` | Its backups: one folder per backup with the zip and `backup-info.json`. Folders starting with `.tmp-` are unfinished; the manager removes them itself. |
| `manager\config.json` | This server's settings |
| `manager\manager.log` (+ `.1` `.2` `.3`) | *Created by the Server Manager.* What it did, max 1 MB each. |
| `manager\usage.csv` | *Created by the Server Manager.* CPU/RAM history. |
| `manager\server_state.json`, `manager.lock` | *Created by the Server Manager.* Used to reconnect to a running server and to allow only one manager. Don't delete them while the manager is open. |
| `manager\server-files.lock`, `server-files-lock.json` | *Created by both managers.* The shared lock for server files, and a note saying who holds it. Never delete them while either program is open. |
| `manager\mod_manager.log`, `mod_manager.lock` | *Created by the Mod Manager.* Its log, and the "only one Mod Manager" lock. |
| `manager\mod-manager\` | *Created by the Mod Manager* (setting `mod_data_dir`). `backups\` = every mod file it replaced or removed, `staging\` = downloads being checked, `cache\` = online lookups, `installed.json` = where each installed mod came from, `journal.json` = only exists while a mod change is being written. |
| `manager\install-*.log` | *Created by the installer* for Forge, NeoForge and Quilt: the official installer's output. |

## 14. Mod Manager

Open it with ServerStarter → your server → **Mod Manager** (listed for Fabric, Quilt, Forge and
NeoForge servers). It reads the same `config.json` as the Server Manager and can be open at the
same time.

### When it can change mods

Installing, updating and removing work only when **all** of these are true. Otherwise the
buttons are greyed out and the red status line says why.

- **The server is stopped**, not running, starting or stopping. The Mod Manager asks the
  Server Manager's state file and also looks for a Java process running from the server
  folder. **If it can't tell, it refuses.**
- **Nothing else is using the server files:** no backup copy, no server start, and no other
  mod change. This is the shared lock described in
  [How it protects your world](#12-how-it-protects-your-world).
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

All are optional. Empty means "use the default". The installer already fills in
`minecraft_version` and `mod_loader`.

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

## 15. Test checklist

Do this once after setting up a server:

- [ ] ServerStarter lists the server without `[NOT AVAILABLE]`.
- [ ] Open the Server Manager. **Messages** shows no warnings about `config.json` or
      `server.properties`, and the title names your server.
- [ ] **1 Start.** The server console opens, and the manager shows STARTING, then RUNNING.
- [ ] **7 RCON command...** → `say hello`. It appears in the game.
- [ ] **4 Backup now** while you're in the game. Messages says "… done (… verified)", and the
      backup is in the server's `backups` folder.
- [ ] Close the manager with **6 Exit**. The server keeps running. Open the manager again;
      it says "Re-attached to the running server".
- [ ] Open the same server's manager a second time. You get "already open".
- [ ] **3 Timers...** → shut down in 2 minutes + start in 3 minutes. You see the chat
      warnings, the server stops, a backup is made, and the server starts again.
- [ ] Type `stop` in the server console. The manager shows STOPPED (not FAILED) and makes
      a backup.
- [ ] With two servers: start both. Each manager shows only its own server.

Mod Manager (modded server, stopped, after a backup):

- [ ] ServerStarter → server → **Mod Manager**. The status line is green, and **Minecraft** and
      **Loader** show your server's version and loader.
- [ ] **Installed mods** lists your mods. Press **Identify online**; most get a **Source**.
- [ ] Start the server with the Server Manager. The Mod Manager turns red and **Remove** /
      **Install** stay disabled. Stop the server again.
- [ ] **Browse & install** → search a small server-side mod → pick a version →
      **Install selected version...** → read the plan → **Install**. Start the server and
      press **Check server log...**.
- [ ] Remove that mod again. It appears in **Open mod backups**.

## 16. Changing the program

- **Settings:** change the server's `config.json`, then close and reopen its managers.
- **Colours:** in `server_manager.py`, search for `THEME = {`. Each colour has a comment
  saying what it's for.
- **The Server Manager:** `server_manager.py` is split into numbered **SECTIONS**. Search for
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

- **The Mod Manager** is split by job: `mod_api.py` (Modrinth and CurseForge), `mod_files.py`
  (reading jars and the safe file changes), `mod_deps.py` (dependencies and compatibility)
  and `mod_manager.py` (the window). It reuses the config, logging, theme and server
  detection from `server_manager.py`.
- **The managers are stand-alone:** they need only `--config <path to a config.json>` and
  never read the server list. Every file they write goes next to that `config.json`.
- **Server1-Installer** (`program\installer\`):

| File | Job |
|---|---|
| `server1_installer.py` | The steps create / import / register / check, the text menu (`--console`) and the command line |
| `installer_gui.py` | The installer window: a form per tab; runs the steps above and shows their questions as small windows |
| `software.py` | The software catalog (official APIs) and installing each kind of server |
| `zip_import.py` | Checking, unpacking and detecting a zipped server |
| `java_setup.py` | Finding a fitting Java, or downloading Eclipse Temurin |
| `environment.py` | Writing `server.properties`, `eula.txt`, `config.json`; the temporary build folder and the final move into place |
| `net.py` | HTTPS downloads with checksum checks |

- **ServerStarter** (`program\starter\server_starter.py`) and the shared code
  (`program\common\server1_common.py`: the server list, identities, folder names, ports) are
  used by both the installer and the starter. The `.bat` files only find Python and call them.

## Support and license

If this saved you time or a world, you can [buy me a coffee on Ko-fi](https://ko-fi.com/tamminh150809). Thank you!
[MIT license](LICENSE).
