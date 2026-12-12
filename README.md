# Minecraft Server Manager

**A lightweight, simple manager for your Minecraft Java server on Windows.**
Start it, stop it safely, back it up automatically, schedule restarts and watch CPU and RAM,
all from one small window. One Python file. No web panel, no Docker, no database.

![The manager window (demo data)](docs/screenshot.png)

*The real window, shown with demo data.*

[![Support me on Ko-fi](https://img.shields.io/badge/Ko--fi-Support%20me-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/tamminh150809)

## Why you might like it

- **Lightweight.** One Python file plus two small packages (`rcon`, `psutil`). Nothing runs in
  the background except the window you opened.
- **Your server keeps its own console window.** Type commands and read the log as always.
  The manager is a separate window, and **closing it never stops the server.**
- **Backups that put your world first.** It turns saving off, flushes the world to disk,
  copies a snapshot, turns saving back on, zips it and **verifies the zip** before it counts.
  If it can't prove a backup is safe, it refuses and tells you why. It never backs up blindly.
  - hourly while the server is running, automatically after every clean stop, or on demand
  - keeps the newest 5 (you can change that); an old backup is deleted only after a new one is verified
- **No misclick kills.** While the server runs, the X button of its window is greyed out.
- **Safe stopping.** *Stop* sends a normal `stop` command. A force kill exists for a frozen
  server, but only after you type `KILL`, and the manager never kills anything on its own.
- **Timers.** Shut down after N minutes (with in-game warnings), send a command later,
  or start the server later. A shutdown timer plus a start timer is a scheduled restart.
- **CPU and RAM graphs** for the server and the PC, with a `usage.csv` history.
- **Dark theme**, big readable status, number keys for every button.
- **Works with** vanilla, Fabric, Forge and NeoForge servers.
- **One folder = one server.** Copy the whole folder for a second server. You can send the
  folder to a friend and they can be running in a few minutes.
- **Your RCON password stays in `server.properties`.** By default the manager keeps no copy
  of it, and it shows as `****` in the log.

## Quick start (about 5 minutes)

You need **Windows 10/11**, **Python 3.10+** ([python.org](https://www.python.org/downloads/windows/),
tick *Add python.exe to PATH*) and **Java** for your Minecraft version
(26.1 and newer: Java 25 · 1.20.5 to 1.21.x: Java 21 · 1.18 to 1.20.4: Java 17).

1. **Download this repository as a ZIP** (green *Code* button → *Download ZIP*) and extract it
   anywhere. You get this layout:
   ```
   minecraft-server-manager\
     manager\    the program
     SV\SV1\     <- put your server files here (server.jar, world, mods...)
     backups\    backups appear here by themselves
   ```
2. **Put your server in `SV\SV1`** (the jar directly inside it). For a brand-new server,
   press **1 Start** once, then set `eula=true` in `eula.txt` and start again. Details are in the guide.
3. **Turn on RCON** in `server.properties` (server stopped):
   ```
   enable-rcon=true
   rcon.port=25575
   rcon.password=a-long-password-of-your-choice
   ```
   **Never forward port 25575 on your router.**
4. **Double-click `manager\Start Manager.bat`.** The first run installs the two helper
   packages for you. Press **1 Start**, then **4 Backup now**.

Different jar name or more RAM? Open `manager\config.json` in Notepad and change `java_args`.
Nothing else needs changing. Java is found automatically.

## More

- **Full guide:** [`manager/README.md`](manager/README.md): every button, backups, restoring a
  backup, timers, troubleshooting, several servers on one PC.
- **One-page version:** [`manager/README(summary)-ForUsers.txt`](manager/README(summary)-ForUsers.txt)
- **Tests:** `cd manager`, `pip install pytest`, `pytest` (the suite runs without a real Minecraft server).

## Good to know

- Windows only. Hourly backups and timers work only while the manager window is open.
- The manager does not edit your server files, `server.properties` or `config.json`.
- Not affiliated with Mojang or Microsoft. Minecraft is a trademark of Mojang Synergies AB.

## Support

If this saved you time or a world, you can [buy me a coffee on Ko-fi](https://ko-fi.com/tamminh150809). Thank you!

## License

[MIT](LICENSE). Use it, change it, share it.
