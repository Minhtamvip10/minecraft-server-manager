#!/usr/bin/env python3
"""
Server1-Installer
=================

Creates, imports and registers Minecraft server installations. Each installation
is ONE server with its OWN manager environment (see environment.py), and it is
added to ServerRegistry/servers.json so ServerStarter.bat lists it at once.

Start it with Server1-Installer.bat (a window, see installer_gui.py), or from
ServerStarter.bat (menu "I"). Without arguments it opens the window; with --console
the same steps run as a text menu. With an action it runs that one action
without questions - for scripts and tests:

    server1_installer.py create   --name ServerA --minecraft 1.20.1 --software fabric [--accept-eula]
    server1_installer.py import   --zip D:/old-server.zip --name ServerB [--minecraft 1.20.1]
    server1_installer.py register --folder D:/MC-SERVER [--name MyOldServer]
    server1_installer.py check    [--fix]
    server1_installer.py software --minecraft 1.21.1

Files: environment.py (the installation), software.py (server software),
java_setup.py (Java), zip_import.py (.zip import), net.py (downloads),
../common/server1_common.py (registry, names, ports).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

HERE = Path(__file__).resolve().parent
PROGRAM = HERE.parent
for _p in (HERE, PROGRAM / "common", PROGRAM / "manager"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import server1_common as c          # noqa: E402
import net                          # noqa: E402
import software                     # noqa: E402
import java_setup                   # noqa: E402
import zip_import                   # noqa: E402
import environment as env           # noqa: E402
import server_manager as sm         # noqa: E402
import mod_files as mf              # noqa: E402

APP = "Server1-Installer"
LINE = "=" * 47


class Cancelled(Exception):
    """The user went back / cancelled. Nothing was changed."""


# =====================================================================
# CONSOLE HELPERS
# =====================================================================

class UI:
    """Questions on the console. In command-line mode (interactive=False) a missing
    answer is an error naming the option to pass, never a guess."""

    def __init__(self, interactive: bool):
        self.interactive = interactive
        # Extra questions with a good automatic answer (e.g. "Ports ... OK?"). The window
        # leaves them out to stay simple; the console menu asks them.
        self.ask_details = interactive

    def say(self, text: str = "") -> None:
        print(text, flush=True)

    def header(self, title: str) -> None:
        self.say()
        self.say(LINE)
        self.say(title.center(len(LINE)).rstrip())
        self.say(LINE)

    def _input(self, prompt: str) -> str:
        try:
            # A byte-order mark can arrive when input is piped in; it is never part of an answer.
            return input(prompt).replace("\ufeff", "")
        except EOFError:
            raise Cancelled() from None

    def ask(self, prompt: str, default: Optional[str] = None, option: str = "",
            check: Optional[Callable[[str], Optional[str]]] = None) -> str:
        if not self.interactive:
            if default is not None:
                return default
            raise c.Server1Error(f"Missing {option or 'an answer'} (command-line mode asks no questions).")
        while True:
            shown = f" [{default}]" if default not in (None, "") else ""
            answer = self._input(f"{prompt}{shown}: ").strip().strip('"')
            if not answer and default is not None:
                answer = default
            if answer.lower() in ("back", "cancel"):
                raise Cancelled()
            problem = check(answer) if check else (None if answer else "Please type something.")
            if problem:
                self.say(f"  ! {problem}")
                continue
            return answer

    def yes_no(self, prompt: str, default: bool, option: str = "", cli_value: Optional[bool] = None) -> bool:
        if not self.interactive:
            if cli_value is not None:
                return cli_value
            return default
        hint = "Y/n" if default else "y/N"
        while True:
            a = self._input(f"{prompt} [{hint}]: ").strip().lower()
            if not a:
                return default
            if a in ("y", "yes", "j", "ja"):
                return True
            if a in ("n", "no", "nein"):
                return False
            self.say("  ! Please answer y or n.")

    def choose(self, title: str, options: list, back_label: str = "Back") -> int:
        """options = [label, ...]; returns the index. 0 = back (raises Cancelled)."""
        while True:
            self.say()
            self.say(title)
            for i, label in enumerate(options, 1):
                self.say(f"  {i:>2}. {label}")
            self.say(f"   0. {back_label}")
            a = self._input("Your choice: ").strip()
            if a == "0":
                raise Cancelled()
            if a.isdigit() and 1 <= int(a) <= len(options):
                return int(a) - 1
            self.say(f"  ! Please type a number from 0 to {len(options)}.")

    def pause(self) -> None:
        if self.interactive:
            try:
                input("\nPress Enter to continue...")
            except EOFError:
                pass

    def progress(self, done: int, total: int, text: str) -> None:
        """One progress line, rewritten in place (the window shows a progress bar instead)."""
        print("\r     " + text + " " * 8, end="", flush=True)

    def progress_end(self) -> None:
        print(flush=True)


class Progress:
    """'45% (12.3 / 54.8 MB)', at most 4 updates per second, shown by the UI."""

    def __init__(self, ui: UI):
        self.ui = ui
        self._last = 0.0
        self._shown = False

    def __call__(self, done: int, total: int) -> None:
        now = time.monotonic()
        if now - self._last < 0.25 and done != total:
            return
        self._last = now
        mb = 1 << 20
        text = (f"{done * 100 // total:3d}% ({done / mb:.1f} / {total / mb:.1f} MB)" if total
                else f"{done / mb:.1f} MB")
        self.ui.progress(done, total, text)
        self._shown = True

    def end(self) -> None:
        if self._shown:
            self.ui.progress_end()
            self._shown = False

    def say(self, text: str = "") -> None:
        """Print a message on its own line, even while a progress line is shown."""
        self.end()
        self.ui.say(text)


# =====================================================================
# SHARED STEPS
# =====================================================================

def ensure_python_packages(ui: UI, auto: bool = False) -> bool:
    """The managers need rcon + psutil (and tkinter). Install what is missing (asks first).
    Already installed packages are never reinstalled."""
    missing, tk_ok = c.missing_python_packages()
    ok = tk_ok
    if not tk_ok:
        ui.say("  ! tkinter (Python's window library) is missing, so the managers can't open their windows.\n"
               "    Run the Python installer again, choose Modify and tick 'tcl/tk and IDLE'.")
    if not missing:
        return ok
    ui.say(f"  The managers need these Python packages, which are not installed: {', '.join(missing)}")
    if not (auto or ui.yes_no("  Install them now with pip?", True, cli_value=auto)):
        return False
    if not c.pip_install_requirements(sys.executable):
        ui.say("  ! pip could not install them. Check your internet connection, then try again.")
        return False
    return ok


def load_registry(root: Path) -> c.Registry:
    reg = c.Registry(root)
    reg.entries()  # raises RegistryError early, before anything is changed
    return reg


def ask_name_and_parent(ui: UI, args, registry: c.Registry, root: Path, default_name: str = "") -> tuple:
    """The name of the new server. Its folder always goes into <Server1>/servers (only the
    command line can choose another parent folder, with --parent, for scripts)."""
    default_parent = c.root_paths(root)["servers"]
    while True:
        name = args.name if getattr(args, "name", None) else ui.ask(
            "Name of the new server (letters, digits, space - _ . ( ))",
            default_name or None, "--name", check=c.name_problem)
        parent_arg = getattr(args, "parent", None)
        parent = (Path(parent_arg) if parent_arg else default_parent).expanduser()
        if not parent.is_absolute():
            parent = (root / parent).resolve()
        problem = c.target_problem(parent, name, registry)
        if problem is None:
            return name, parent
        if not ui.interactive:
            raise c.Server1Error(problem)
        ui.say(f"  ! {problem}")
        args.name = None
        args.parent = None


def pick_ports(ui: UI, args, registry: c.Registry, wanted_game: Optional[int] = None) -> tuple:
    """(game_port, rcon_port), never one another registered server uses or that is busy."""
    taken = c.used_ports(registry)
    listening = c.port_listening

    def free(p: int) -> Optional[str]:
        if not 1024 <= p <= 65535:
            return "Ports must be between 1024 and 65535."
        if p in taken:
            return f"Port {p} is used by another registered server."
        if listening(p):
            return f"Port {p} is in use by a running program right now."
        return None

    game = None
    if getattr(args, "game_port", None):
        problem = free(args.game_port)
        if problem:
            raise c.Server1Error(f"--game-port {args.game_port}: {problem}")
        game = args.game_port
    elif wanted_game and free(wanted_game) is None:
        game = wanted_game
    if game is None:
        game = c.pick_port(c.GAME_PORT_BASE if not wanted_game else min(wanted_game, c.GAME_PORT_BASE), taken)
    if getattr(args, "rcon_port", None):
        problem = free(args.rcon_port) or ("--rcon-port must differ from the game port" if args.rcon_port == game else None)
        if problem:
            raise c.Server1Error(f"--rcon-port {args.rcon_port}: {problem}")
        rcon = args.rcon_port
    else:
        rcon = c.pick_port(c.RCON_PORT_BASE, taken | {game})
    if ui.interactive and ui.ask_details and not ui.yes_no(f"  Ports: game {game}, RCON {rcon}. OK?", True):
        def port_check(s):
            return "Type a number." if not s.isdigit() else free(int(s))
        game = int(ui.ask("  Game port (players connect to this one)", str(game), check=port_check))
        rcon = int(ui.ask("  RCON port (only the manager uses it)", str(rcon),
                          check=lambda s: port_check(s) or ("Must differ from the game port." if s == str(game) else None)))
    return game, rcon


def pick_java(ui: UI, args, root: Path, required: int, sw: str) -> java_setup.JavaInstall:
    """Find a fitting Java, or download one (asks first). Never reinstalls an existing one."""
    runtime = c.root_paths(root)["runtime"]
    if getattr(args, "java", None):
        p = Path(args.java)
        if not p.is_file():
            raise c.Server1Error(f"--java {p}: file not found.")
        j = java_setup.JavaInstall(p.resolve(), java_setup.major_of(p), "--java")
        if not java_setup.is_suitable(j, required, sw):
            ui.say(f"  ! Warning: {j.describe()} does not match the Java {required} this server needs.")
        return j
    ui.say(f"  This server needs Java {required}. Looking for it on this PC...")
    installs = java_setup.find_all(runtime)
    j = java_setup.choose(installs, required, sw)
    if j is not None:
        ui.say(f"  Using {j.describe()}")
        return j
    if installs:
        ui.say("  Found, but not suitable: " + "; ".join(x.describe() for x in installs))
    ok = ui.yes_no(f"  Download Java {required} (Eclipse Temurin JRE, about 50 MB) into the Server1 runtime "
                   "folder now?", True, cli_value=bool(getattr(args, "download_java", False)))
    if not ok:
        raise c.Server1Error(f"Java {required} is needed. Install it (adoptium.net) or allow the download "
                             "(command line: --download-java), then run the installer again.")
    prog = Progress(ui)
    try:
        j = java_setup.download_temurin(required, runtime, prog, prog.say)
    finally:
        prog.end()
    ui.say(f"  Installed {j.describe()}")
    return j


def ask_eula(ui: UI, args, already: bool = False) -> bool:
    if already:
        ui.say("  The Minecraft EULA is already accepted in this server's eula.txt.")
        return True
    if getattr(args, "eula_decided", False):  # answered in the installer window's form
        accepted = bool(getattr(args, "accept_eula", False))
    else:
        ui.say("  A Minecraft server only starts after you accept the Minecraft EULA:")
        ui.say("      https://aka.ms/MinecraftEULA")
        accepted = ui.yes_no("  Do you accept the Minecraft EULA?", False,
                             cli_value=bool(getattr(args, "accept_eula", False)))
    if not accepted:
        ui.say("  OK - eula.txt says eula=false. Set it to true yourself before the first start.")
    return accepted


def ask_ram(ui: UI, args, sw: str, suggested: Optional[int] = None) -> int:
    total = env.total_ram_gb()
    default = suggested or env.suggested_ram_gb(sw, total)
    if getattr(args, "ram", None):
        return int(args.ram)

    def check(s):
        if not s.isdigit() or not 1 <= int(s) <= max(1, total):
            return f"Type a whole number of GB from 1 to {total}."
        return None
    return int(ui.ask(f"  Most RAM the server may use, in GB (this PC has {total} GB)", str(default), "--ram", check))


def resolve_java_required(cat: software.Catalog, mc: str, b: Optional[software.Build] = None) -> int:
    try:
        return cat.java_for(b) if b is not None else cat.java_required(mc)
    except (net.NetError, software.SoftwareError, KeyError, ValueError):
        return java_setup.java_for_minecraft_offline(mc)


def finish_environment(ui: UI, *, staging: Path, target: Path, root: Path, registry: c.Registry, name: str,
                       origin: str, sw: dict, java: java_setup.JavaInstall, java_args: list, ports: tuple,
                       eula: bool, keep_password: bool) -> c.Entry:
    """Steps shared by create and import: ports/RCON/EULA, config.json, checks, marker, register."""
    server_dir, manager_dir = staging / c.SERVER_SUBDIR, staging / c.MANAGER_SUBDIR
    env.configure_server_properties(server_dir, name, ports[0], ports[1], keep_existing_password=keep_password,
                                    minecraft_version=str(sw.get("minecraft_version") or ""))
    env.write_eula(server_dir, eula)
    java_value = env.java_path_for_config(java.path, target / c.MANAGER_SUBDIR, root)
    config = env.build_config(name, java_value, java_args, ports[1], sw)
    c.write_json_atomic(manager_dir / c.CONFIG_NAME, config)
    for w in env.validate_environment(manager_dir, sw):
        ui.say(f"  Note: {w}")
    marker = c.new_marker(name, origin, sw)
    return env.finalize(staging, target, marker, registry, ui.say)


def online_mode_note(server_dir: Path) -> str:
    """What the server's online-mode setting means for who can join. A common surprise:
    players with offline launcher accounts are kicked ("Disconnected") when it is true."""
    value = c.parse_properties(server_dir / "server.properties").get("online-mode", "true").strip().lower()
    if value == "false":
        return ("online-mode=false: anyone can join under ANY name, Microsoft login or not - "
                "turn on white-list=true if others can reach this server.")
    return ("online-mode=true: only players logged in with a Microsoft account that owns Minecraft "
            "can join; offline launcher accounts are disconnected. Set it to false only for "
            "trusted players, together with white-list=true.")


def finish_setup_items(target: Path, eula: bool) -> list:
    """The files to look through before a new server's first start:
    [(title, path, what to check)]. Used by the console menu and the window."""
    server = target / c.SERVER_SUBDIR
    items = [
        ("server.properties", server / "server.properties",
         "The game: motd (the name shown in the server list), max-players, difficulty, gamemode, "
         "pvp, white-list, view-distance. The ports and RCON are already set: leave server-port, "
         "rcon.port and rcon.password as they are.\n" + online_mode_note(server)),
        ("config.json", target / c.MANAGER_SUBDIR / c.CONFIG_NAME,
         "The managers: RAM (-Xms / -Xmx in java_args), backups (keep_backups, backup_interval_min). "
         "Paths, Java and the RCON port are already set. Every setting is explained in "
         "program\\manager\\config.example.json."),
    ]
    if not eula:
        items.append(("eula.txt", server / "eula.txt",
                      "Change eula=false to eula=true to accept the Minecraft EULA "
                      "(https://aka.ms/MinecraftEULA). The server does not start before that."))
    return items


def open_in_editor(path: Path) -> None:
    """Open a settings file in Notepad (.json and .properties have no safe default app)."""
    if os.name == "nt":
        subprocess.Popen(["notepad.exe", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def print_done(ui: UI, entry: c.Entry, target: Path, eula: bool) -> None:
    ui.say()
    ui.say(f"  DONE: '{entry.name}' is installed in {target}")
    ui.say(f"  Software: {c.describe_software(entry.software)}")
    ui.say()
    ui.say("  FINISH THE SETUP before the first start - look through these files:")
    items = finish_setup_items(target, eula)
    for title, path, what in items:
        ui.say(f"   - {title}: {path}")
        ui.say("       " + what.replace("\n", "\n       "))
    ui.say()
    ui.say("  Then open it with ServerStarter.bat -> choose the server -> Server Manager -> 1 Start.")
    if ui.interactive and ui.ask_details and ui.yes_no("  Open these files in Notepad now?", True):
        for _title, path, _what in items:
            open_in_editor(path)


# =====================================================================
# 1. CREATE A NEW SERVER
# =====================================================================

def run_create(ui: UI, args, root: Path) -> Optional[c.Entry]:
    ui.header("CREATE A NEW SERVER")
    registry = load_registry(root)
    name, parent = ask_name_and_parent(ui, args, registry, root)
    cat = software.Catalog()
    try:
        releases = cat.releases()
    except net.NetError as e:
        raise c.Server1Error(f"The Minecraft version list can't be downloaded: {e}") from None
    mc = args.minecraft
    if mc == "latest":
        mc = cat.latest_release()
    if not mc:
        shown = releases[:12]
        options = [f"{v}{'  (newest)' if i == 0 else ''}" for i, v in enumerate(shown)] + ["Another version..."]
        i = ui.choose("Minecraft version:", options)
        mc = shown[i] if i < len(shown) else ui.ask(
            "  Minecraft version (e.g. 1.20.1)",
            check=lambda v: None if v in releases else "Not a Minecraft release version.")
    if mc not in releases:
        raise c.Server1Error(f"Minecraft {mc} is not a release version Mojang publishes.")
    ui.say(f"  Checking which server software offers Minecraft {mc}...")
    errors: dict = {}
    builds = cat.builds_for(mc, errors)
    for key, err in errors.items():
        ui.say(f"  ! {software.TITLES[key]} can't be checked right now: {err}")
    if not builds:
        raise c.Server1Error(f"No server software is available for Minecraft {mc}.")
    if args.software:
        b = next((x for x in builds if x.software == args.software.lower()), None)
        if b is None:
            raise c.Server1Error(f"{args.software} is not available for Minecraft {mc}. Available: "
                                 + ", ".join(x.software for x in builds))
    else:
        labels = [f"{x.label():<34} {software.DESCRIPTIONS[x.software]}" for x in builds]
        b = builds[ui.choose(f"Server software for Minecraft {mc} (only what offers {mc} is listed):", labels)]
    if not b.stable:
        ui.say(f"  Note: {b.label()} is a beta/experimental build. {b.note}".rstrip())
    required = resolve_java_required(cat, mc, b)
    java = pick_java(ui, args, root, required, b.software)
    ram = ask_ram(ui, args, b.software)
    ports = pick_ports(ui, args, registry)
    eula = ask_eula(ui, args)
    target = parent / name
    ui.say()
    ui.say("  Summary")
    ui.say(f"    Folder:    {target}")
    ui.say(f"    Software:  {b.label()} for Minecraft {mc}")
    ui.say(f"    Java:      {java.describe()}")
    ui.say(f"    RAM:       up to {ram} GB")
    ui.say(f"    Ports:     game {ports[0]}, RCON {ports[1]}")
    ui.say(f"    EULA:      {'accepted' if eula else 'NOT accepted (server will not start yet)'}")
    if ui.interactive and not ui.yes_no("  Install now?", True):
        raise Cancelled()
    # SAFETY: the target may have appeared while questions were asked
    problem = c.target_problem(parent, name, registry)
    if problem:
        raise c.Server1Error(problem)
    staging = env.new_staging(parent, name)
    try:
        prog = Progress(ui)
        work = staging / "_work"
        try:
            result = software.install(cat, b, staging / c.SERVER_SUBDIR, java.path, prog, prog.say, work)
        finally:
            prog.end()
        _keep_install_logs(work, staging / c.MANAGER_SUBDIR)
        for n in result.notes:
            ui.say(f"  Note: {n}")
        java_args = env.memory_args(ram) + result.java_tail
        entry = finish_environment(ui, staging=staging, target=target, root=root, registry=registry, name=name,
                                   origin="created", sw=result.software, java=java, java_args=java_args,
                                   ports=ports, eula=eula, keep_password=False)
    except BaseException:
        env.discard_staging(staging)
        raise
    print_done(ui, entry, target, eula)
    return entry


def _keep_install_logs(work: Path, manager_dir: Path) -> None:
    """Keep the official installers' logs (useful if a server won't start), drop the rest."""
    if not work.is_dir():
        return
    for log in work.glob("*.log"):
        try:
            shutil.move(str(log), str(manager_dir / f"install-{log.name}"))
        except OSError:
            pass
    try:
        sm.remove_tree(work)
    except OSError:
        pass


# =====================================================================
# 2. IMPORT A SERVER FROM A .ZIP
# =====================================================================

def choose_zip_in_window() -> Optional[str]:
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(title="Choose the server .zip to import",
                                          filetypes=[("Zip files", "*.zip"), ("All files", "*.*")])
        root.destroy()
        return path or None
    except Exception:
        return None


def run_import(ui: UI, args, root: Path) -> Optional[c.Entry]:
    ui.header("IMPORT A SERVER FROM A .ZIP")
    registry = load_registry(root)
    zip_path = args.zip
    while True:
        if not zip_path:
            typed = ui.ask("Path of the .zip (press Enter to choose it in a window)", "", "--zip",
                           check=lambda s: None)
            zip_path = typed or choose_zip_in_window()
            if not zip_path:
                ui.say("  ! No file chosen.")
                continue
        try:
            plan = zip_import.inspect(Path(zip_path))
            break
        except zip_import.ImportProblem as e:
            if not ui.interactive:
                raise c.Server1Error(str(e)) from None
            ui.say(f"  ! {e}")
            zip_path = None
    ui.say(f"  {Path(zip_path).name}: {len(plan.members)} files, {plan.total_bytes / (1 << 20):.0f} MB.")
    for n in plan.notes:
        ui.say(f"  Note: {n}")
    default_name = "".join(ch if ch.isalnum() or ch in " -_.()" else "-" for ch in Path(zip_path).stem)[:c.NAME_MAX_LEN]
    default_name = default_name.strip(" .-") or "ImportedServer"
    name, parent = ask_name_and_parent(ui, args, registry, root, default_name)
    target = parent / name
    staging = env.new_staging(parent, name)
    try:
        ui.say(f"  Unpacking into a temporary folder next to {target}...")
        prog = Progress(ui)
        try:
            count = zip_import.extract(plan, staging / c.SERVER_SUBDIR, prog)
        finally:
            prog.end()
        ui.say(f"  Unpacked {count} files. Checking what kind of server it is...")
        det = zip_import.detect(staging / c.SERVER_SUBDIR)
        if det.java_tail is None:
            jar = getattr(args, "jar", None)
            if not jar and ui.interactive and det.jar_candidates:
                jar = det.jar_candidates[ui.choose("Which jar starts the server?", det.jar_candidates)]
            if not jar or not (staging / c.SERVER_SUBDIR / jar).is_file():
                raise c.Server1Error("This server can't be imported automatically: " + " ".join(det.problems)
                                     + (" Pass --jar <name> to choose the server jar." if det.jar_candidates else ""))
            det.java_tail = ["-jar", jar, "nogui"]
        mc = args.minecraft or det.minecraft_version
        cat = software.Catalog()
        if not mc:
            mc = ui.ask("  The Minecraft version could not be detected. Which version is it (e.g. 1.20.1)?",
                        None, "--minecraft",
                        check=lambda v: None if software.version_tuple(v) > (0, 0, 0) else "Like 1.20.1.")
        try:
            if mc not in cat.releases():
                ui.say(f"  ! Note: '{mc}' is not a Minecraft release version Mojang lists.")
        except net.NetError:
            pass
        sw_type = det.software or "unknown"
        sw = {"type": sw_type, "minecraft_version": mc}
        ui.say(f"  Detected: {c.describe_software(sw)}"
               + (f"  (from {', '.join(det.evidence[:3])})" if det.evidence else ""))
        ui.say(f"  Start command: java <memory> {' '.join(det.java_tail)}")
        if args.software_type and args.software_type != sw_type:
            sw["type"] = args.software_type
        props = c.parse_properties(staging / c.SERVER_SUBDIR / "server.properties")
        level = props.get("level-name") or "world"
        if not (staging / c.SERVER_SUBDIR / level / "level.dat").is_file():
            ui.say(f"  Note: no world '{level}' in the zip - the server creates a new one on its first start.")
        required = resolve_java_required(cat, mc)
        java = pick_java(ui, args, root, required, sw["type"])
        ram = ask_ram(ui, args, sw["type"], det.max_ram_gb)
        wanted_game = c._int(props.get("server-port"), c.GAME_PORT_BASE)
        ports = pick_ports(ui, args, registry, wanted_game)
        if ports[0] != wanted_game:
            ui.say(f"  Note: the game port changes from {wanted_game} to {ports[0]} (the old one is taken).")
        eula = ask_eula(ui, args, env.eula_accepted(staging / c.SERVER_SUBDIR))
        if ui.interactive and not ui.yes_no(f"  Import as '{name}' into {target} now?", True):
            raise Cancelled()
        problem = c.target_problem(parent, name, registry)
        if problem:
            raise c.Server1Error(problem)
        java_args = env.memory_args(ram) + det.java_tail
        entry = finish_environment(ui, staging=staging, target=target, root=root, registry=registry, name=name,
                                   origin="imported", sw=sw, java=java, java_args=java_args, ports=ports,
                                   eula=eula, keep_password=True)
    except BaseException:
        env.discard_staging(staging)
        raise
    print_done(ui, entry, target, eula)
    return entry


# =====================================================================
# 3. REGISTER AN EXISTING INSTALLATION
# =====================================================================

def find_existing_layout(folder: Path) -> tuple:
    """(install_dir, manager_dir) for a folder that already has a manager config.json."""
    folder = Path(folder).resolve()
    marker = c.read_marker(folder)
    if marker is not None:
        mdir = c.resolve_stored_path(str(marker.get("manager_dir") or c.MANAGER_SUBDIR), folder)
        return folder, mdir
    if (folder / c.MANAGER_SUBDIR / c.CONFIG_NAME).is_file():
        return folder, folder / c.MANAGER_SUBDIR
    if (folder / c.CONFIG_NAME).is_file():
        return folder.parent, folder
    raise c.Server1Error(f"{folder} has no manager\\config.json (and no {c.MARKER_NAME}). Only folders that "
                         "already contain a configured Server1 manager can be registered; use 'Import' for a "
                         "plain server.")


def run_register(ui: UI, args, root: Path) -> Optional[c.Entry]:
    ui.header("REGISTER AN EXISTING INSTALLATION")
    registry = load_registry(root)
    folder = args.folder or ui.ask("Folder of the installation (the one that contains manager\\)", None, "--folder")
    install_dir, manager_dir = find_existing_layout(Path(folder))
    config_path = manager_dir / c.CONFIG_NAME
    try:
        cfg = sm.load_config(config_path)
    except sm.ConfigError as e:
        raise c.Server1Error(f"{config_path} is not usable: {e} Fix it first, then register again.") from None
    entries = registry.entries()
    for e in entries:
        if c.same_path(registry.install_dir(e), install_dir):
            raise c.Server1Error(f"This folder is already registered as '{e.name}'.")
    marker = c.read_marker(install_dir)
    new_identity = False
    if marker is not None and any(e.id == marker["id"] for e in entries):
        owner = next(e for e in entries if e.id == marker["id"])
        ui.say(f"  This folder is a COPY of the registered server '{owner.name}' (same identity).")
        if not ui.yes_no("  Give the copy its own identity and register it as a separate server?", True,
                         cli_value=bool(args.yes)):
            raise Cancelled()
        new_identity = True
    loader, mc, evidence = mf.detect_platform(cfg.server_dir)
    det = zip_import.detect(cfg.server_dir) if cfg.server_dir.is_dir() else zip_import.Detection()
    sw_type = (cfg.mod_loader or loader or det.software or (marker or {}).get("software", {}).get("type") or "unknown")
    mc = cfg.minecraft_version or mc or det.minecraft_version or (marker or {}).get("software", {}).get("minecraft_version", "")
    sw = {"type": sw_type.lower(), "minecraft_version": mc}
    default_name = (marker or {}).get("name") if marker and not new_identity else install_dir.name
    name = args.name or ui.ask("Name to show in ServerStarter", default_name, "--name", check=c.name_problem)
    if any(e.name.lower() == name.lower() for e in entries):
        raise c.Server1Error(f"A server called '{name}' is already registered. Choose another name (--name).")
    # Port clash with a registered server?
    mine = c.ports_of_installation(install_dir) if marker else set()
    props = c.parse_properties(cfg.server_dir / "server.properties")
    mine |= {c._int(props.get("server-port"), c.GAME_PORT_BASE), cfg.rcon_port}
    clash = mine & c.used_ports(registry)
    new_ports = None
    if clash:
        ui.say(f"  ! Port(s) {', '.join(map(str, sorted(clash)))} are also used by another registered server.")
        ui.say("    Servers that share ports can't run at the same time, and each manager would")
        ui.say("    take the other server for its own (it finds its server by the RCON port).")
        if ui.yes_no("  Give this server its own free ports?", True, cli_value=not args.keep_ports):
            new_ports = c.allocate_ports(registry, extra_taken=mine - clash)
        else:
            ui.say("    Ports kept. Change server-port / rcon.port in server.properties and rcon_port in")
            ui.say("    manager\\config.json before both servers run.")
    ui.say(f"  Registering {install_dir} as '{name}' ({c.describe_software(sw)})"
           + (f" with game port {new_ports[0]} and RCON port {new_ports[1]}." if new_ports else "."))
    if ui.interactive and not ui.yes_no(f"  Write {c.MARKER_NAME} into that folder and register it?", True):
        raise Cancelled()
    if new_identity:
        moved = env.set_aside_copied_runtime(manager_dir)
        if moved:
            ui.say(f"  The original's logs and state were moved (not deleted) to {moved}.")
    if new_ports:
        # Only the ports change; every other line of server.properties (and the RCON
        # password, wherever the user keeps it) stays as it is.
        values = {"server-port": str(new_ports[0]), "rcon.port": str(new_ports[1])}
        if props.get("enable-query", "").lower() == "true" and props.get("query.port") in (None, "", props.get("server-port")):
            values["query.port"] = str(new_ports[0])
        c.set_properties(cfg.server_dir / "server.properties", values)
        raw = c.read_json(config_path)
        raw["rcon_port"] = new_ports[1]
        c.write_json_atomic(config_path, raw, keep_backup=True)
    new = c.new_marker(name, "registered", sw, c.portable_path(manager_dir, install_dir, install_dir)
                       if c.is_inside(manager_dir, install_dir) else manager_dir.as_posix())
    if marker is not None and not new_identity:
        new["id"] = marker["id"]
        new["created"] = marker.get("created", new["created"])
        new["origin"] = marker.get("origin", "registered")
    c.write_json_atomic(install_dir / c.MARKER_NAME, new)
    entry = registry.add(install_dir, new)
    ui.say(f"  DONE: '{entry.name}' now appears in ServerStarter.")
    return entry


# =====================================================================
# 4. CHECK DEPENDENCIES
# =====================================================================

def run_check(ui: UI, args, root: Path) -> int:
    ui.header("CHECK DEPENDENCIES")
    problems = 0
    v = sys.version_info
    ui.say(f"  Python {v.major}.{v.minor}.{v.micro}: " + ("OK" if v >= (3, 10) else "TOO OLD (3.10+ needed)"))
    if not ensure_python_packages(ui, auto=bool(args.fix)):
        problems += 1
    else:
        ui.say("  Python packages (rcon, psutil, tkinter): OK")
    registry = load_registry(root)
    runtime = c.root_paths(root)["runtime"]
    installs = None
    cat = software.Catalog()
    for e in registry.entries():
        st = c.check_entry(registry, e)
        if not st.ok:
            ui.say(f"  {e.name}: NOT USABLE - {st.problem}")
            problems += 1
            continue
        try:
            raw = c.read_json(st.config_path)
            cfg = sm.load_config(st.config_path)
        except (sm.ConfigError, ValueError, OSError) as ex:
            ui.say(f"  {e.name}: config.json problem - {ex}")
            problems += 1
            continue
        mc = cfg.minecraft_version or (st.marker.get("software") or {}).get("minecraft_version", "")
        sw = str((st.marker.get("software") or {}).get("type", "")).lower()
        need = resolve_java_required(cat, mc) if mc else None
        have = java_setup.major_of(cfg.java_path) if cfg.java_path.is_file() else None
        j_now = java_setup.JavaInstall(cfg.java_path, have, "config")
        fine = cfg.java_path.is_file() and (need is None or java_setup.is_suitable(j_now, need, sw))
        if fine:
            ui.say(f"  {e.name}: Java {have} OK" + (f" (needs {need})" if need else ""))
            continue
        why = "Java not found" if not cfg.java_path.is_file() else f"Java {have} but Minecraft {mc} needs {need}"
        ui.say(f"  {e.name}: {why} ({cfg.java_path})")
        problems += 1
        if need is None or not (args.fix or ui.yes_no(f"  Fix it (find or download Java {need})?", True,
                                                      cli_value=False)):
            continue
        installs = installs if installs is not None else java_setup.find_all(runtime)
        j = java_setup.choose(installs, need, sw)
        if j is None:
            prog = Progress(ui)
            try:
                j = java_setup.download_temurin(need, runtime, prog, prog.say)
            finally:
                prog.end()
            installs.insert(0, j)
        raw["java_path"] = env.java_path_for_config(j.path, st.manager_dir, root)
        c.write_json_atomic(st.config_path, raw)
        ui.say(f"  {e.name}: now uses {j.describe()}")
        problems -= 1
    ui.say()
    ui.say("  Everything is OK." if problems <= 0 else f"  {problems} problem(s) left (see above).")
    return 0 if problems <= 0 else 1


def run_software(ui: UI, args, root: Path) -> int:
    cat = software.Catalog()
    mc = cat.latest_release() if args.minecraft in (None, "latest") else args.minecraft
    errors: dict = {}
    builds = cat.builds_for(mc, errors)
    out = {"minecraft": mc, "java": resolve_java_required(cat, mc),
           "software": [{"type": b.software, "version": b.version, "stable": b.stable} for b in builds],
           "unreachable": errors}
    print(json.dumps(out, indent=2))
    return 0


# =====================================================================
# MENU + MAIN
# =====================================================================

def wizard(root: Path) -> int:
    ui = UI(interactive=True)
    ui.header("SERVER1 - INSTALLER")
    ui.say(f"  Server1 folder: {root}")
    ensure_python_packages(ui)
    removed = env.cleanup_stale_staging(c.root_paths(root)["servers"])
    if removed:
        ui.say(f"  Removed unfinished installation folder(s) from an interrupted run: {', '.join(removed)}")
    actions = [("Create a new server", run_create), ("Import a server from a .zip file", run_import),
               ("Register an existing installation (already has a manager)", run_register),
               ("Check dependencies (Python packages, Java for every server)", run_check)]
    while True:
        try:
            i = ui.choose("What do you want to do?", [a for a, _ in actions], back_label="Exit")
        except Cancelled:
            return 0
        args = blank_args()
        try:
            actions[i][1](ui, args, root)
        except Cancelled:
            ui.say("  Cancelled. Nothing was changed.")
        except (c.Server1Error, net.NetError, software.SoftwareError, zip_import.ImportProblem) as e:
            ui.say(f"\n  ERROR: {e}\n  Nothing was changed (unfinished files were removed).")
        except KeyboardInterrupt:
            ui.say("\n  Cancelled. Unfinished files were removed.")
        ui.pause()


def blank_args(**values) -> argparse.Namespace:
    """Every option of every action, unset (the menu and the window fill in what they know)."""
    args = argparse.Namespace(name=None, parent=None, minecraft=None, software=None, software_type=None,
                              ram=None, game_port=None, rcon_port=None, accept_eula=False, eula_decided=False,
                              java=None, download_java=False, zip=None, jar=None, folder=None, yes=False,
                              fix=False, keep_ports=False)
    for key, value in values.items():
        setattr(args, key, value)
    return args


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="server1_installer", description=f"{APP}: create, import and register "
                                "Minecraft server installations. Without an action: the window.")
    p.add_argument("--console", action="store_true", help="use the text menu instead of the window")
    sub = p.add_subparsers(dest="action")

    def common(sp):
        sp.add_argument("--name", help="folder name of the new installation")
        sp.add_argument("--parent", help="for scripts: another parent folder (default and normal: <Server1>/servers)")
        sp.add_argument("--ram", type=int, help="most RAM in GB (-Xmx)")
        sp.add_argument("--game-port", type=int, dest="game_port")
        sp.add_argument("--rcon-port", type=int, dest="rcon_port")
        sp.add_argument("--accept-eula", action="store_true", dest="accept_eula",
                        help="I accept the Minecraft EULA (https://aka.ms/MinecraftEULA)")
        sp.add_argument("--java", help="use this java.exe")
        sp.add_argument("--download-java", action="store_true", dest="download_java",
                        help="download Java into the Server1 runtime folder if none fits")

    cr = sub.add_parser("create", help="create a new server")
    common(cr)
    cr.add_argument("--minecraft", required=True, help="e.g. 1.20.1, or latest")
    cr.add_argument("--software", required=True, help=", ".join(software.PROVIDER_ORDER))
    im = sub.add_parser("import", help="import a server from a .zip")
    common(im)
    im.add_argument("--zip", required=True)
    im.add_argument("--minecraft", help="only if it can't be detected")
    im.add_argument("--jar", help="the server jar, only if it can't be detected")
    im.add_argument("--software-type", dest="software_type", help="only if detection is wrong")
    rg = sub.add_parser("register", help="register an existing installation (with manager/config.json)")
    rg.add_argument("--folder", required=True)
    rg.add_argument("--name")
    rg.add_argument("--yes", action="store_true", help="answer yes (e.g. give a copied installation a new identity)")
    rg.add_argument("--keep-ports", action="store_true", dest="keep_ports",
                    help="keep ports that another registered server also uses (default: give it free ones)")
    ck = sub.add_parser("check", help="check Python packages and every server's Java")
    ck.add_argument("--fix", action="store_true", help="install/fix what is missing without asking")
    sw = sub.add_parser("software", help="list the software available for a Minecraft version (JSON)")
    sw.add_argument("--minecraft", default="latest")
    return p


def main(argv: Optional[list] = None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    args = build_parser().parse_args(argv)
    root = c.ROOT_DIR
    if not args.action:
        if not args.console:
            try:
                import installer_gui
            except ImportError as e:  # no tkinter: fall back to the text menu
                print(f"The installer window can't open ({e}); using the text menu.")
            else:
                return installer_gui.run(root)
        try:
            return wizard(root)
        except KeyboardInterrupt:
            return 0
    ui = UI(interactive=False)
    for attr, value in vars(blank_args()).items():
        if not hasattr(args, attr):
            setattr(args, attr, value)
    handlers = {"create": run_create, "import": run_import, "register": run_register,
                "check": run_check, "software": run_software}
    try:
        result = handlers[args.action](ui, args, root)
        return result if isinstance(result, int) else 0
    except (c.Server1Error, net.NetError, software.SoftwareError, zip_import.ImportProblem) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    except Cancelled:
        print("Cancelled. Nothing was changed.", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 3
    except Exception:
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
