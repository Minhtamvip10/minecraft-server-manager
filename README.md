# Minecraft Server Manager

**A small Windows program for running a Minecraft Java server, plus a Mod Manager for its mods.**
No web panel, no Docker, no database.

## Top priorities

- **Lightweight.** Plain Python with two small packages (`rcon`, `psutil`). No web panel, Docker or database.
- **Data integrity.** Backups are verified, unsafe backups are refused, and the server is never force-killed on its own.
- **Fully customizable.** Change settings in `config.json`, colours in `THEME`, or the commented source itself (MIT license).

![The Server Manager window (demo data)](docs/screenshot.png)

[![Support me on Ko-fi](https://img.shields.io/badge/Ko--fi-Support%20me-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/tamminh150809)

## What it does

**Server Manager**
- Start and gracefully stop the server, which keeps its own console window.
- Verified backups: hourly, after every clean stop, or on demand. Keeps the newest 5.
- Shutdown, start and command timers. CPU and RAM graphs.
- Never force-kills on its own. Closing the manager leaves the server running.

**Mod Manager** (new)
- Search, install, update and remove mods from Modrinth, or CurseForge with your own API key.
- Adds required dependencies and shows the plan before changing anything.
- Changes mods only while the server is stopped. Old files are moved to backups, never deleted.

Works with vanilla, Fabric, Forge and NeoForge servers. The Mod Manager also handles Quilt.

## Quick start

You need Windows 10/11, [Python 3.10+](https://www.python.org/downloads/windows/) (tick *Add python.exe to PATH*)
and Java for your Minecraft version (26.1+: Java 25, 1.20.5 to 1.21.x: 21, 1.18 to 1.20.4: 17).

1. Download the ZIP (*Code* > *Download ZIP*) and extract it. `MC-SERVER` is the package folder.
2. Put your server files in `MC-SERVER\SV\SV1`. A brand-new server needs `eula=true` in `eula.txt`.
3. With the server stopped, set these in `server.properties`. Never forward port 25575 on your router.
   ```
   enable-rcon=true
   rcon.port=25575
   rcon.password=a-long-password-of-your-choice
   ```
4. Double-click `MC-SERVER\manager\Start Manager.bat` and press **1** (Server Manager) or **2** (Mod Manager).

A different jar name or more RAM: edit `java_args` in `manager\config.json`.

## Guides

- [Full guide](MC-SERVER/manager/README.md)
- [One-page summary](MC-SERVER/manager/README(summary)-ForUsers.txt)

Windows only. Backups and timers run only while the Server Manager is open.
Not affiliated with Mojang or Microsoft.

## Support and license

[Buy me a coffee on Ko-fi](https://ko-fi.com/tamminh150809). Thank you!
[MIT license](LICENSE).
