"""
Server1-Installer - the manager environment of one server installation
======================================================================

What this does: builds ONE complete, independent server installation

    <parent>/<Name>/
        server1-installation.json   identity card (UUID, software, origin)
        server/                     the Minecraft server files
        backups/                    the Server Manager's backups of THIS server
        manager/                    config.json + everything the managers write for THIS server

and registers it, so ServerStarter shows it at once.

How (SAFETY - an existing installation is never touched):
    1. everything is built in a hidden staging folder next to the target
       (<parent>/.server1-staging-<Name>-<random>), never in the target itself;
    2. config.json is checked with the managers' own loader (server_manager.load_config)
       and, for modded servers, with the Mod Manager's settings check, BEFORE it counts;
    3. the staging folder is renamed to <Name> in one step. os.rename refuses if <Name>
       appeared meanwhile, so nothing can be overwritten;
    4. the installation is added to ServerRegistry/servers.json (locked, atomic).
    If anything fails before step 3, the staging folder is deleted again.

Every path in config.json is RELATIVE (../server, ../backups, and Java in the Server1
runtime folder), so the installation keeps working when the Server1 folder is moved.
"""

from __future__ import annotations

import os
import secrets
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import server1_common as c
import server_manager as sm
import mod_files as mf

STAGING_TAG = ".server1-staging"          # file inside a staging folder: "this is ours"
STALE_STAGING_S = 12 * 3600               # leftover staging folders older than this are removed


class SetupError(c.Server1Error):
    pass


# ----- staging --------------------------------------------------------------------

def new_staging(parent: Path, name: str) -> Path:
    parent = Path(parent)
    parent.mkdir(parents=True, exist_ok=True)
    staging = parent / f"{c.STAGING_PREFIX}{name}-{uuid.uuid4().hex[:8]}"
    staging.mkdir()
    (staging / STAGING_TAG).write_text(f"created {datetime.now().isoformat()} pid {os.getpid()}\n",
                                       encoding="utf-8")
    for sub in (c.SERVER_SUBDIR, c.MANAGER_SUBDIR, c.BACKUPS_SUBDIR):
        (staging / sub).mkdir()
    return staging


def discard_staging(staging: Path) -> None:
    """Delete a staging folder - only if it really is one of ours."""
    staging = Path(staging)
    if staging.name.startswith(c.STAGING_PREFIX) and (staging / STAGING_TAG).is_file():
        try:
            sm.remove_tree(staging)
        except OSError:
            pass


def cleanup_stale_staging(parent: Path) -> list:
    """Remove staging folders left behind by a crashed installer (older than 12 h)."""
    removed = []
    try:
        for p in Path(parent).iterdir():
            if p.is_dir() and p.name.startswith(c.STAGING_PREFIX) and (p / STAGING_TAG).is_file():
                if time.time() - (p / STAGING_TAG).stat().st_mtime > STALE_STAGING_S:
                    discard_staging(p)
                    removed.append(p.name)
    except OSError:
        pass
    return removed


# ----- server files ------------------------------------------------------------------

def new_rcon_password() -> str:
    return secrets.token_urlsafe(18)


# A NEW server's server.properties starts with the settings people usually change, set to
# Minecraft's own defaults (so nothing changes until the user edits them). The server
# adds every other setting itself on its first start. (min version, key, value)
NEW_SERVER_SETTINGS = (
    ((0, 0, 0), "max-players", "20"),
    ((1, 14, 0), "difficulty", "easy"),      # older versions use numbers here
    ((1, 14, 0), "gamemode", "survival"),
    ((0, 0, 0), "pvp", "true"),
    ((0, 0, 0), "white-list", "false"),
    ((0, 0, 0), "enforce-whitelist", "false"),
    ((0, 0, 0), "online-mode", "true"),
    ((0, 0, 0), "view-distance", "10"),
    ((1, 18, 0), "simulation-distance", "10"),
    ((0, 0, 0), "spawn-protection", "16"),
)


def new_server_settings(minecraft_version: str) -> dict:
    from software import version_tuple
    v = version_tuple(minecraft_version) if minecraft_version else (0, 0, 0)
    return {key: value for since, key, value in NEW_SERVER_SETTINGS if v >= since}


def configure_server_properties(server_dir: Path, name: str, game_port: int, rcon_port: int,
                                keep_existing_password: bool = True, minecraft_version: str = "") -> None:
    """Ports + RCON for this server. Every other line of an existing file is kept.
    SAFETY: the password is only written into server.properties (config.json keeps
    rcon_password empty, so the managers read it from there)."""
    props_path = Path(server_dir) / "server.properties"
    old = c.parse_properties(props_path)
    password = old.get("rcon.password", "") if keep_existing_password else ""
    values = {"server-port": str(game_port), "enable-rcon": "true", "rcon.port": str(rcon_port),
              "rcon.password": password or new_rcon_password()}
    if not props_path.exists():
        values = {"motd": f"{name} - a Minecraft server", **new_server_settings(minecraft_version), **values}
    if old.get("enable-query", "").lower() == "true" and old.get("query.port") in (None, "", old.get("server-port")):
        values["query.port"] = str(game_port)
    sm.register_secret(values["rcon.password"])
    c.set_properties(props_path, values, header="Minecraft server properties (ports and RCON set by Server1-Installer)")


def write_eula(server_dir: Path, accepted: bool) -> None:
    text = ("#By changing the setting below to TRUE you are indicating your agreement to the Minecraft EULA "
            "(https://aka.ms/MinecraftEULA).\n"
            f"#{datetime.now().strftime('%a %b %d %H:%M:%S %Y')} (written by Server1-Installer)\n"
            f"eula={'true' if accepted else 'false'}\n")
    (Path(server_dir) / "eula.txt").write_text(text, encoding="utf-8")


# Files a manager folder accumulates while it is used. In a COPIED installation they
# describe the ORIGINAL server (its process id, its history), so the copy sets them aside.
COPIED_RUNTIME_FILES = ("server_state.json", "server-files-lock.json", "usage.csv",
                        "manager.log", "mod_manager.log")


def set_aside_copied_runtime(manager_dir: Path) -> Optional[Path]:
    """Move the original's state, logs and usage history out of a copied manager folder
    into manager/copied-from-original-<time>/, so the copy starts with its own history.
    SAFETY: nothing is deleted. Lock files and mod-manager/ (which describes the copied
    mods) stay. Raises Server1Error if a file is in use (a manager has the folder open)."""
    manager_dir = Path(manager_dir)

    def belongs(name: str) -> bool:
        for base in COPIED_RUNTIME_FILES:
            if name == base or (name.startswith(base + ".") and name[len(base) + 1:].isdigit()):
                return True  # also the rotated logs: manager.log.1, .2, ...
        return False

    files = [f for f in manager_dir.iterdir() if f.is_file() and belongs(f.name)]
    if not files:
        return None
    dest = manager_dir / f"copied-from-original-{datetime.now():%Y%m%d-%H%M%S}"
    dest.mkdir()
    for f in files:
        try:
            os.replace(f, dest / f.name)
        except OSError as e:
            raise c.Server1Error(f"{f} is in use ({e}). Close every manager of that folder, then "
                                 "register it again.") from None
    return dest


def eula_accepted(server_dir: Path) -> bool:
    return c.parse_properties(Path(server_dir) / "eula.txt").get("eula", "").lower() == "true"


# ----- config.json -------------------------------------------------------------------

CONFIG_HELP = {
    "about": "Settings of THIS server's managers, written by Server1-Installer. Paths starting with ../ are "
             "relative to this manager folder, so the whole Server1 folder can be moved. Keys starting with _ "
             "are ignored. Every other setting (excluded folders, timeouts...) is explained in "
             "program/manager/config.example.json; you may copy any of them in here.",
    "server_dir": "This server's files (server.properties, world, ...). Default: ../server.",
    "java_path": "The java.exe this server uses (chosen by the installer for this Minecraft version).",
    "java_args": "Everything after java when the server starts. -Xmx = most RAM the server may use.",
    "backups_dir": "Where this server's backups go. Default: ../backups (outside server_dir).",
    "rcon_port": "Must match rcon.port in ../server/server.properties. Each server on this PC has its own.",
    "rcon_password": "Leave empty: the password is read from server.properties.",
    "minecraft_version": "For the Mod Manager. Set by the installer.",
    "mod_loader": "For the Mod Manager: fabric, quilt, forge or neoforge. Empty for Vanilla/Paper/Purpur.",
}


def java_path_for_config(java: Path, final_manager_dir: Path, root: Path) -> str:
    """Relative if Java is inside the Server1 folder (its runtime), absolute otherwise."""
    return c.portable_path(Path(java), final_manager_dir, root)


def build_config(name: str, java_value: str, java_args: list, rcon_port: int, software: dict) -> dict:
    loader = str(software.get("type", "")).lower()
    return {
        "_help": CONFIG_HELP,
        "server_dir": f"../{c.SERVER_SUBDIR}",
        "java_path": java_value,
        "java_args": java_args,
        "backups_dir": f"../{c.BACKUPS_SUBDIR}",
        "backup_zip_name": f"{name}-backup.zip".replace(" ", "_"),
        "keep_backups": 5,
        "backup_interval_min": 60,
        "rcon_port": rcon_port,
        "rcon_password": "",
        "minecraft_version": str(software.get("minecraft_version") or ""),
        "mod_loader": loader if loader in c.MOD_LOADERS else "",
    }


def validate_environment(manager_dir: Path, software: dict) -> list:
    """Load config.json exactly like the managers do. Returns warnings; raises SetupError
    if the Server Manager would refuse the config."""
    try:
        cfg = sm.load_config(Path(manager_dir) / c.CONFIG_NAME)
    except sm.ConfigError as e:
        raise SetupError(f"The new config.json is not accepted by the Server Manager: {e}") from None
    warnings = []
    problem = sm.java_problem(cfg)
    if problem:
        warnings.append(problem)
    if str(software.get("type", "")).lower() in c.MOD_LOADERS:
        s = mf.build_settings(cfg)
        if s.problems:
            raise SetupError("The Mod Manager would refuse this setup: " + " ".join(s.problems))
        warnings += s.install_problems
    return warnings


def memory_args(max_gb: int) -> list:
    max_gb = max(1, int(max_gb))
    return [f"-Xms{min(2, max_gb)}G", f"-Xmx{max_gb}G"]


def total_ram_gb() -> int:
    try:
        import ctypes

        class MEMSTAT(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
        st = MEMSTAT()
        st.dwLength = ctypes.sizeof(MEMSTAT)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return max(1, round(st.ullTotalPhys / (1 << 30)))
    except Exception:
        pass
    return 8


def suggested_ram_gb(software: str, total: Optional[int] = None) -> int:
    total = total or total_ram_gb()
    base = 2 if total < 8 else 4 if total < 16 else 6
    if software in ("forge", "neoforge"):
        base += 2
    return max(1, min(base, total - 3)) if total > 4 else 1


# ----- finishing ---------------------------------------------------------------------

def finalize(staging: Path, target: Path, marker: dict, registry: c.Registry,
             log: Callable[[str], None] = print) -> c.Entry:
    """Rename staging -> target (never overwrites) and register it."""
    staging, target = Path(staging), Path(target)
    try:
        (staging / STAGING_TAG).unlink()
    except OSError:
        pass
    c.write_json_atomic(staging / c.MARKER_NAME, marker)
    try:
        os.rename(staging, target)     # SAFETY: fails if target exists - nothing is overwritten
    except FileExistsError:
        (staging / STAGING_TAG).write_text("rename refused\n", encoding="utf-8")
        raise SetupError(f"{target} appeared while the server was being installed. Nothing was overwritten; "
                         "choose another name.") from None
    except OSError as e:
        (staging / STAGING_TAG).write_text("rename failed\n", encoding="utf-8")
        raise SetupError(f"Could not move the finished installation to {target}: {e}. "
                         "Close any program or Explorer window that is open in that folder and try again.") from None
    try:
        return registry.add(target, marker)
    except c.Server1Error as e:
        raise SetupError(f"The server was installed in {target}, but it could not be added to the server list: "
                         f"{e} Run Server1-Installer > 'Register an existing installation' for that folder."
                         ) from None
