#!/usr/bin/env python3
"""
ServerStarter
=============

The menu behind ServerStarter.bat: lists every registered server installation
(ServerRegistry/servers.json) and opens its managers.

    ServerStarter.bat                      -> menu
    ServerStarter.bat ServerA              -> straight to ServerA's menu
    ServerStarter.bat ServerA 2            -> opens ServerA's 2nd program at once (for shortcuts)
    ServerStarter.bat --list               -> the server list as JSON (scripts/tests)
    Server1-Installer.bat                  -> this file with --installer: runs the installer

How a manager is opened (SAFETY - it must only ever work on ITS server):
    * the installation must be in its registered folder AND carry the same UUID in
      its server1-installation.json (a different server moved into that folder is
      refused);
    * its manager/config.json must be readable, its server folder must exist, and no
      other registered installation may use the same server folder;
    * then program/manager/<manager>.py is started with pythonw (no console window),
      with --config <that installation>/manager/config.json and the manager folder as
      working directory. Everything the manager writes (log, locks, state, backups)
      is decided by that config.json, so it can't touch another server.

Server list upkeep (nothing is ever lost):
    * a registered server whose folder was renamed/moved is found again by its UUID;
    * a server that can't be found is shown as MISSING and can't be opened; only you
      can remove it from the list ("Forget"), and its files are never deleted;
    * installations found in the servers folder that are not registered can be added.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
PROGRAM = HERE.parent
if str(PROGRAM / "common") not in sys.path:
    sys.path.insert(0, str(PROGRAM / "common"))

import server1_common as c  # noqa: E402

LINE = "=" * 35
CLOSE_AFTER_LAUNCH_S = 5


class Back(Exception):
    pass


class Quit(Exception):
    pass


# =====================================================================
# WHAT CAN BE OPENED
# =====================================================================

class ServerView:
    """One registered installation, checked and ready for the menu."""

    def __init__(self, registry: c.Registry, entry: c.Entry):
        self.entry = entry
        self.status = c.check_entry(registry, entry)
        self.config: Optional[dict] = None
        self.server_dir: Optional[Path] = None
        self.problem = self.status.problem
        if self.status.ok:
            try:
                cfg = c.read_json(self.status.config_path)
                if not isinstance(cfg, dict) or not isinstance(cfg.get("server_dir"), str):
                    raise ValueError("server_dir is missing")
                self.config = cfg
                self.server_dir = c.resolve_stored_path(cfg["server_dir"], self.status.manager_dir)
                if not self.server_dir.is_dir():
                    self.problem = f"its server folder does not exist ({self.server_dir})"
            except (OSError, ValueError) as e:
                self.problem = f"manager/config.json can't be read ({e})"

    @property
    def name(self) -> str:
        return self.entry.name

    @property
    def usable(self) -> bool:
        return self.status.ok and not self.problem

    def software(self) -> str:
        sw = (self.status.marker or {}).get("software") or self.entry.software
        return c.describe_software(sw)

    def managers(self) -> list:
        """[(label, script path)] of the managers that exist AND make sense for this server."""
        out = []
        for label, script, needs_loader in c.MANAGERS:
            path = c.MANAGER_PROGRAM_DIR / script
            if not path.is_file():
                continue
            if needs_loader and not c.has_mod_loader(self.config, self.status.marker):
                continue
            out.append((label, path))
        return out

    def to_json(self) -> dict:
        return {"id": self.entry.id, "name": self.name, "path": str(self.status.install_dir),
                "usable": self.usable, "problem": self.problem, "software": self.software(),
                "config": str(self.status.config_path) if self.status.config_path else None,
                "server_dir": str(self.server_dir) if self.server_dir else None,
                "managers": [label for label, _ in self.managers()] if self.usable else []}


def load_views(registry: c.Registry) -> list:
    views = [ServerView(registry, e) for e in registry.entries()]
    # SAFETY: two installations must never share one server folder.
    for v in views:
        if v.usable:
            for o in views:
                if o is not v and o.server_dir is not None and c.same_path(o.server_dir, v.server_dir):
                    v.problem = f"uses the same server folder as '{o.name}' ({v.server_dir})"
    return views


def pythonw_command() -> list:
    """The windowless Python next to the one running this menu (same version, same packages)."""
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return [str(w)] if w.is_file() else [str(exe)]


def launch(view: ServerView, script: Path, dry_run: bool = False) -> dict:
    """Open one manager for one server. Returns what was started (for --dry-run / logs)."""
    cmd = pythonw_command() + [str(script), "--config", str(view.status.config_path)]
    cwd = str(view.status.manager_dir)
    info = {"server": view.name, "id": view.entry.id, "command": cmd, "cwd": cwd}
    if dry_run:
        return info
    windowless = Path(cmd[0]).name.lower() == "pythonw.exe"
    flags = 0
    if os.name == "nt":
        flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP if windowless
                 else subprocess.CREATE_NEW_CONSOLE)
    p = subprocess.Popen(cmd, cwd=cwd, creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL if windowless else None,
                         stderr=subprocess.DEVNULL if windowless else None)
    info["pid"] = p.pid
    return info


# =====================================================================
# MENUS
# =====================================================================

class Starter:
    def __init__(self, root: Path, dry_run: bool = False, interactive: Optional[bool] = None):
        self.root = root
        self.registry = c.Registry(root)
        self.dry_run = dry_run
        self.tty = sys.stdin.isatty() if interactive is None else interactive

    # ----- console helpers -------------------------------------------------------
    def say(self, text: str = "") -> None:
        print(text, flush=True)

    def header(self, title: str) -> None:
        self.say()
        self.say(LINE)
        self.say(title.center(len(LINE)).rstrip())
        self.say(LINE)

    def read(self, prompt: str = "Your choice: ") -> str:
        try:
            # A byte-order mark can arrive when input is piped in; it is never part of an answer.
            return input(prompt).replace("\ufeff", "").strip()
        except EOFError:
            raise Quit() from None

    def wait_or_back(self, seconds: int) -> bool:
        """After a launch: True = go back to the menu, False = close this window.
        Interactive console: a key within `seconds` goes back, otherwise close."""
        if not self.tty:
            return True
        if os.name != "nt":
            return self.read(f"Press Enter for the menu, or type 0 to close: ") != "0"
        import msvcrt
        self.say(f"This window closes in {seconds} s. Press any key to go back to the menu instead.")
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if msvcrt.kbhit():
                msvcrt.getwch()
                return True
            time.sleep(0.05)
        return False

    # ----- main menu --------------------------------------------------------------
    def reconcile(self) -> Optional[dict]:
        try:
            result = c.reconcile(self.registry)
        except c.Server1Error as e:
            self.say(f"\n  ERROR: {e}")
            return None
        for old, new in result["relinked"]:
            self.say(f"  Note: '{old}' was found in a new place and the list was updated: "
                     f"{self.registry.install_dir(new)}")
        for d, e in result["copies"]:
            self.say(f"  Note: {d} is a COPY of '{e.name}'. To use it as its own server, register it with "
                     "Server1-Installer (option 3); it then gets its own identity.")
        return result

    def main_menu(self) -> int:
        while True:
            result = self.reconcile()
            views = []
            if result is not None:
                try:
                    views = load_views(self.registry)
                except c.Server1Error as e:
                    self.say(f"\n  ERROR: {e}")
                    result = None
            found = self.named_found(result["unregistered"]) if result else []
            self.header("SERVER1 - STARTER")
            if not views:
                self.say("\nNo servers yet. Choose I to create or import one.")
            else:
                self.say("\nSelect a server:\n")
                width = max(len(v.name) for v in views)
                for i, v in enumerate(views, 1):
                    tag = v.software() if v.usable else f"[NOT AVAILABLE: {v.problem}]"
                    self.say(f"{i:>2}. {v.name:<{width}}   {tag}")
            if found:
                self.say("\nFound in the servers folder, but not in the list:")
                for d, m in found:
                    self.say(f"    - {m['name']}  ({d})")
                self.say(" A. Add them to the list")
            self.say("\n I. Install or import a server (Server1-Installer)")
            self.say(" R. Refresh the list")
            self.say(" 0. Exit\n")
            choice = self.read().lower()
            if choice == "0":
                return 0
            if choice == "r" or choice == "":
                continue
            if choice == "i":
                self.run_installer()
                continue
            if choice == "a" and found:
                self.add_found(found)
                continue
            if choice.isdigit() and 1 <= int(choice) <= len(views):
                try:
                    if self.server_menu(views[int(choice) - 1]) == "closed":
                        return 0
                except Back:
                    pass
                continue
            self.say(f"  ! '{choice}' is not one of the choices. Type a number from the list, I, R or 0.")

    def named_found(self, found: list) -> list:
        """(folder, marker) pairs whose marker carries the name the server is added under:
        the folder's current name (as when a moved server is re-linked), unless that name
        is invalid or already registered - then the name stored in its marker."""
        taken = {e.name.lower() for e in self.registry.entries()}
        named = []
        for d, m in found:
            m = dict(m)
            if not c.name_problem(d.name) and d.name.lower() not in taken:
                m["name"] = d.name
            m["name"] = str(m.get("name") or d.name)
            taken.add(m["name"].lower())
            named.append((d, m))
        return named

    def add_found(self, found: list) -> None:
        for d, m in found:
            name = m["name"]
            try:
                self.registry.add(d, m)
                self.say(f"  Added '{name}'.")
            except c.Server1Error as e:
                self.say(f"  ! '{name}' was not added: {e}")

    def run_installer(self) -> None:
        script = PROGRAM / "installer" / "server1_installer.py"
        if not script.is_file():
            self.say("  ! Server1-Installer is missing (program/installer/server1_installer.py).")
            return
        self.say("  The Server1-Installer window is open. Close it to come back to this menu.")
        subprocess.call([sys.executable, str(script)], cwd=str(self.root))

    # ----- one server --------------------------------------------------------------
    def server_menu(self, view: ServerView, pick: Optional[str] = None) -> Optional[str]:
        """Returns "closed" if the starter should exit after a launch."""
        while True:
            view = ServerView(self.registry, view.entry)  # re-check every time (files may have changed)
            for o in load_views(self.registry):
                if o.entry.id == view.entry.id:
                    view = o
            self.header(f"{view.name} - MANAGER")
            if not view.usable:
                self.say(f"\nThis server can't be opened: {view.problem}.")
                self.say(f"Registered folder: {view.status.install_dir}\n")
                self.say(" F. Forget this server (remove it from the list - no files are deleted)")
                self.say(" 0. Back\n")
                if pick is not None:
                    return None
                choice = self.read().lower()
                if choice == "0":
                    raise Back()
                if choice == "f":
                    self.forget(view)
                    raise Back()
                self.say(f"  ! '{choice}' is not one of the choices.")
                continue
            managers = view.managers()
            self.say(f"\n{view.software()}  -  {view.status.install_dir}")
            self.say("\nSelect a program:\n")
            for i, (label, _) in enumerate(managers, 1):
                self.say(f"{i:>2}. {label}")
            if not managers:
                self.say("    (no manager program found in program/manager)")
            self.say("\n O. Open the server folder")
            self.say(" 0. Back\n")
            choice = pick if pick is not None else self.read().lower()
            pick = None
            if choice == "0":
                raise Back()
            if choice == "o":
                self.open_folder(view)
                continue
            if choice.isdigit() and 1 <= int(choice) <= len(managers):
                label, script = managers[int(choice) - 1]
                info = launch(view, script, self.dry_run)
                if self.dry_run:
                    self.say("DRY-RUN " + json.dumps(info))
                else:
                    self.say(f"\nOpened the {label} for {view.name}.")
                if not self.wait_or_back(CLOSE_AFTER_LAUNCH_S):
                    return "closed"
                continue
            self.say(f"  ! '{choice}' is not one of the choices. Type a number from the list, O or 0.")

    def open_folder(self, view: ServerView) -> None:
        if self.dry_run or os.name != "nt":
            self.say(f"  Folder: {view.status.install_dir}")
            return
        try:
            os.startfile(str(view.status.install_dir))  # type: ignore[attr-defined]
        except OSError as e:
            self.say(f"  ! Could not open the folder: {e}")

    def forget(self, view: ServerView) -> None:
        self.say(f"\n'{view.name}' will be removed from the list. Its folder ({view.status.install_dir}) is NOT")
        self.say("deleted; you can add it again later with Server1-Installer (option 3).")
        typed = self.read(f"Type the name '{view.name}' to confirm (anything else cancels): ")
        if typed != view.name:
            self.say("  Cancelled. The server stays in the list.")
            return
        try:
            self.registry.remove(view.entry.id)
            self.say(f"  '{view.name}' was removed from the list.")
        except c.Server1Error as e:
            self.say(f"  ! {e}")

    # ----- direct start (shortcut arguments) ------------------------------------------
    def direct(self, server: str, program: Optional[str]) -> int:
        if self.reconcile() is None:
            return 2
        views = load_views(self.registry)
        view = None
        if server.isdigit() and 1 <= int(server) <= len(views):
            view = views[int(server) - 1]
        else:
            view = next((v for v in views if v.name.lower() == server.lower()), None)
        if view is None:
            self.say(f"  ! No registered server called '{server}'. Registered: "
                     + (", ".join(v.name for v in views) or "none"))
            return 2
        if program is None:
            try:
                return 0 if self.server_menu(view) == "closed" else self.main_menu()
            except Back:
                return self.main_menu()
        if not view.usable:
            self.say(f"  ! '{view.name}' can't be opened: {view.problem}.")
            return 2
        managers = view.managers()
        idx = None
        if program.isdigit() and 1 <= int(program) <= len(managers):
            idx = int(program) - 1
        else:
            idx = next((i for i, (label, _) in enumerate(managers)
                        if label.lower().startswith(program.lower())), None)
        if idx is None:
            self.say(f"  ! '{program}' is not available for {view.name}. Available: "
                     + ", ".join(f"{i}={label}" for i, (label, _) in enumerate(managers, 1)))
            return 2
        info = launch(view, managers[idx][1], self.dry_run)
        self.say(("DRY-RUN " + json.dumps(info)) if self.dry_run else f"Opened the {managers[idx][0]} for {view.name}.")
        return 0


def check_packages() -> None:
    missing, tk_ok = c.missing_python_packages()
    if not tk_ok:
        print("  ! tkinter (Python's window library) is missing: the managers can't open their windows.\n"
              "    Run the Python installer again, choose Modify and tick 'tcl/tk and IDLE'.")
    if missing:
        print(f"  First run: installing the Python packages the managers need ({', '.join(missing)})...")
        if not c.pip_install_requirements(sys.executable):
            print("  ! Installing failed. Check your internet connection and run ServerStarter.bat again.")


def main(argv: Optional[list] = None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    p = argparse.ArgumentParser(prog="ServerStarter", description="Open the managers of every Server1 server.")
    p.add_argument("server", nargs="?", help="server name or number (skips the server list)")
    p.add_argument("program", nargs="?", help="program number or name, e.g. 1 or mod (skips the program list)")
    p.add_argument("--list", action="store_true", help="print the server list as JSON and exit")
    p.add_argument("--dry-run", action="store_true", dest="dry_run",
                   help="show what would be started instead of starting it")
    p.add_argument("--installer", action="store_true",
                   help="run Server1-Installer (used by Server1-Installer.bat)")
    args = p.parse_args(argv)
    starter = Starter(c.ROOT_DIR, dry_run=args.dry_run)
    try:
        if args.list:
            with contextlib.redirect_stdout(sys.stderr):  # notes must not mix into the JSON
                starter.reconcile()
            print(json.dumps([v.to_json() for v in load_views(starter.registry)], indent=2))
            return 0
        if not args.dry_run:
            check_packages()
        if args.installer:
            starter.run_installer()
            return 0
        if args.server:
            return starter.direct(args.server, args.program)
        return starter.main_menu()
    except (Quit, KeyboardInterrupt):
        return 0
    except c.Server1Error as e:
        print(f"ERROR: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
