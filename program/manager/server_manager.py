#!/usr/bin/env python3
"""
Minecraft Server Manager
============================

A GUI tool (tkinter) that starts, stops, monitors, backs up and schedules
actions for a Minecraft server on Windows.

    * The Minecraft server runs in its OWN CMD window (Window A).
      You type Minecraft commands there and see all server logs there.
    * This program is Window B: status, buttons, graphs and messages only.
    * Closing this program NEVER stops the server.

Priority order (from the original requirements):
    1. World and server data integrity
    2. Reliable server process management
    3. Reliable backup and recovery
    4. RCON functionality
    5. Scheduling
    6. User interface and convenience

HOW TO READ THIS FILE
---------------------
The file is split into numbered SECTIONS. Each one starts with a banner like

    # =====================================================================
    # ===== SECTION 7: BACKUP SYSTEM =====
    # =====================================================================

followed by "What this does" and "Safe to change" notes. Search for
"SECTION" to jump between them.

    SECTION 1  Imports & constants
    SECTION 2  Config (config.json + server.properties)
    SECTION 3  Logging (manager.log, password hiding)
    SECTION 4  Shared state, locks & the event queue
    SECTION 5  RCON client
    SECTION 6  Server process (start, detect, stop, monitor)
    SECTION 7  Backup system
    SECTION 8  Scheduler (shutdown / command timers)
    SECTION 9  Resource monitor (CPU / RAM / usage.csv)
    SECTION 10 GUI (main window + dialogs)
    SECTION 11 Startup & main()

Lines marked "SAFETY:" explain a data-protection mechanism. Think twice
before changing those.
"""

# =====================================================================
# ===== SECTION 1: IMPORTS & CONSTANTS =====
# =====================================================================
# What this does: loads Python modules and defines fixed values used
#                 everywhere else.
# Safe to change: the constants marked "tunable". Leave the imports alone.

from __future__ import annotations

import csv
import fnmatch
import json
import logging
import logging.handlers
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import zipfile
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Callable, Optional

# Third-party libraries. If one is missing, main() shows a friendly popup
# telling you to run:  pip install -r requirements.txt
MISSING_DEPENDENCIES: list[str] = []
try:
    import psutil  # process checks + CPU/RAM numbers
except ImportError:  # pragma: no cover - only on a broken install
    psutil = None  # type: ignore[assignment]
    MISSING_DEPENDENCIES.append("psutil")
try:
    from rcon.source import Client as _RconLibClient  # Minecraft RCON protocol
    from rcon.exceptions import WrongPassword as _RconWrongPassword
except ImportError:  # pragma: no cover - only on a broken install
    _RconLibClient = None  # type: ignore[assignment]
    MISSING_DEPENDENCIES.append("rcon")

IS_WINDOWS = os.name == "nt"

# What this does: while the server runs, its window's X (close) button is greyed out,
#                 so a misclick can't kill the server. Stop it with 2 Stop, by typing
#                 stop in the server window, or Ctrl+C there (Minecraft saves first).
# Safe to change: set to False to keep the X button working.
LOCK_SERVER_WINDOW_CLOSE = True

APP_TITLE = "Minecraft Server Manager"
LOGGER_NAME = "sv1"

# File names created next to config.json (in the manager folder).
LOG_FILE_NAME = "manager.log"
USAGE_CSV_NAME = "usage.csv"
STATE_FILE_NAME = "server_state.json"
BACKUP_INFO_NAME = "backup-info.json"

# Backup folder names look like 2026-12-11_17-05-00 (sorts correctly, safe on Windows).
TIMESTAMP_FORMAT = "%Y-%m-%d_%H-%M-%S"
TIMESTAMP_RE = re.compile(r"^\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d$")
TMP_PREFIX = ".tmp-"  # a backup folder is "in progress" while it has this prefix

DISK_MARGIN_BYTES = 1 << 30  # tunable: extra free space required for a backup (1 GB)
TIMER_MIN_MINUTES = 1
TIMER_MAX_MINUTES = 1440  # 24 hours


# =====================================================================
# ===== SECTION 2: CONFIG =====
# =====================================================================
# What this does: reads config.json into a Config object, reads
#                 server.properties, and checks it for common mistakes.
# Safe to change: the DEFAULTS below (or better: set the value in config.json).

class ManagerError(Exception):
    """An error with a message meant for the user (shown as-is in the GUI)."""


class ConfigError(ManagerError):
    """config.json is missing, broken or incomplete."""


@dataclass
class Config:
    # --- paths ---
    manager_dir: Path
    server_dir: Path
    java_path: Path
    backups_dir: Path
    java_args: list = field(default_factory=lambda: ["-Xms4G", "-Xmx7G", "-jar", "server.jar", "nogui"])
    # --- backups ---
    backup_zip_name: str = "server-backup.zip"
    keep_backups: int = 5
    backup_interval_min: int = 60
    exclude_dirs: list = field(default_factory=lambda: [
        "logs", "crash-reports", "cache", ".cache", "$RECYCLE.BIN", ".Trash*", ".fabric"])
    exclude_files: list = field(default_factory=lambda: [
        "session.lock", "*.tmp", "Thumbs.db", "desktop.ini"])
    zip_level: int = 6
    save_flush_timeout_s: float = 120.0
    # --- RCON ---
    rcon_host: str = "127.0.0.1"
    rcon_port: int = 25575
    rcon_password: str = ""
    rcon_timeout_s: float = 5.0
    # --- process ---
    startup_timeout_s: int = 600
    stop_timeout_s: int = 300
    process_names: list = field(default_factory=lambda: ["java.exe", "javaw.exe", "java"])
    # --- scheduler & usage ---
    shutdown_warnings_s: list = field(default_factory=lambda: [600, 300, 60, 30, 10])
    max_command_timers: int = 10
    usage_sample_s: float = 2.0
    usage_csv_min: int = 5
    # --- Mod Manager (mod_manager.py). All optional: empty = default / auto-detect ---
    mods_dir: Optional[Path] = None      # empty -> <server_dir>/mods
    mod_data_dir: Optional[Path] = None  # empty -> <manager folder>/mod-manager
    minecraft_version: str = ""          # empty -> detected from the server folder
    mod_loader: str = ""                 # empty -> detected (fabric, forge, neoforge, quilt)
    curseforge_api_key: str = ""         # empty -> CurseForge off (or env CURSEFORGE_API_KEY)
    # --- read from server.properties (not from config.json) ---
    level_name: str = "world"


REQUIRED_KEYS = ("server_dir", "java_path", "backups_dir")
# Type/range rules for config.json values: key -> (kind, minimum, maximum)
_INT_RULES = {"keep_backups": (1, 1000), "backup_interval_min": (1, 100000), "zip_level": (0, 9),
              "rcon_port": (1, 65535), "startup_timeout_s": (1, 86400), "stop_timeout_s": (1, 86400),
              "max_command_timers": (1, 1000), "usage_csv_min": (1, 100000)}
_NUMBER_KEYS = ("save_flush_timeout_s", "rcon_timeout_s", "usage_sample_s")
_STR_KEYS = ("backup_zip_name", "rcon_host", "rcon_password",
             "minecraft_version", "mod_loader", "curseforge_api_key")
_STR_LIST_KEYS = ("java_args", "exclude_dirs", "exclude_files", "process_names")
PATH_KEYS = ("server_dir", "java_path", "backups_dir")
OPTIONAL_PATH_KEYS = ("mods_dir", "mod_data_dir")  # "" (or missing) = use the default
MOD_DATA_DIR_DEFAULT = "mod-manager"
_CONFIG_FIELDS = {f for f in Config.__dataclass_fields__} - {"manager_dir", "level_name"}


def _resolve_path(value: str, base: Path) -> Path:
    """Absolute paths stay as they are; relative ones are relative to config.json.

    A Windows drive path like "D:/MC-SERVER" counts as absolute on every OS
    (this keeps the tests honest when they run on Linux).
    """
    p = Path(value)
    if p.is_absolute() or PureWindowsPath(value).is_absolute():
        return p
    return (base / p).resolve()


# What this does: lets java_path in config.json be just "java" (no full path), so a
#                 package can be copied to any PC. Java is then looked for in
#                 JAVA_HOME, then PATH, then the usual install folders.
# Safe to change: the folder names in _JAVA_VENDOR_FOLDERS (add your Java vendor).
_JAVA_VENDOR_FOLDERS = ("Java", "Eclipse Adoptium", "Microsoft", "Zulu", "Amazon Corretto", "BellSoft")


def common_java_locations() -> list:
    """Java installs in the usual Windows folders, newest folder name first."""
    found: list = []
    for var in ("ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(var)
        if not root:
            continue
        for vendor in _JAVA_VENDOR_FOLDERS:
            hits = Path(root, vendor).glob("*/bin/java.exe")
            found.extend(sorted(hits, key=lambda p: p.parent.parent.name, reverse=True))
    return found


def _major_from_text(text: str) -> Optional[int]:
    """17 from "17.0.2" / "jdk-17.0.2"; 8 from "1.8.0_361" / "jre1.8.0_361"; None if no digits."""
    m = re.search(r"(\d+)(?:\.(\d+))?", text)
    if not m:
        return None
    major = int(m.group(1))
    if major == 1 and m.group(2):
        major = int(m.group(2))
    return major


def java_major(java_exe: Path) -> Optional[int]:
    """Java major version of <home>/bin/java.exe: from <home>/release, else from the folder name."""
    home = Path(java_exe).parent.parent
    try:
        for line in (home / "release").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("JAVA_VERSION"):
                found = _major_from_text(line.partition("=")[2].strip().strip('"'))
                if found is not None:
                    return found
    except OSError:
        pass
    return _major_from_text(home.name)


def resolve_java(value: str, base: Path) -> Path:
    """A full or relative path is used as written. A bare name ("java") is searched for.

    Every Java found (JAVA_HOME, PATH, the usual install folders) is a candidate;
    the NEWEST known version wins, so an old Java 8 never beats Java 21/25.
    If nothing is found the bare name is returned, so the normal "Java not found"
    message (see java_problem) appears instead of a crash.
    """
    p = Path(value)
    is_bare = not (p.is_absolute() or PureWindowsPath(value).is_absolute()
                   or "/" in value or "\\" in value)
    if not is_bare:
        return _resolve_path(value, base)
    names = [value] if Path(value).suffix else [value + ".exe", value]
    candidates: list = []
    home = os.environ.get("JAVA_HOME")
    if home:
        for name in names:
            candidate = Path(home) / "bin" / name
            if candidate.is_file():
                candidates.append(candidate)
                break
    on_path = shutil.which(value)
    if on_path:
        candidates.append(Path(on_path))
    candidates.extend(Path(c) for c in common_java_locations() if Path(c).is_file())
    if not candidates:
        return p
    # unknown version counts as 17 (usable); ties keep the order above
    return max(candidates, key=lambda c: java_major(c) or 17)


def java_problem(cfg: "Config") -> Optional[str]:
    """None if Java exists, otherwise a readable message."""
    if cfg.java_path.is_file():
        return None
    if len(cfg.java_path.parts) == 1:  # still the bare name: nothing was found
        return ("Java was not found on this PC. Install Java (25 for Minecraft 26.1 and newer, 21 for "
                "1.20.5 to 1.21.x, 17 for 1.18 to 1.20.4) from adoptium.net, then close and reopen "
                "the manager. Or put the full path of java.exe in java_path in config.json.")
    return f"Java not found at {cfg.java_path}. Fix java_path in config.json."


def java_warning(cfg: "Config") -> Optional[str]:
    """A hint (not an error) when the Java in use is older than 17."""
    if not cfg.java_path.is_file():
        return None
    major = java_major(cfg.java_path)
    if major is not None and major < 17:
        return (f"The Java in use is Java {major} ({cfg.java_path}). Minecraft 1.18 and newer needs "
                "Java 17 or newer (26.1 and newer needs 25). If the server window closes at once, "
                "install a newer Java and set java_path in config.json.")
    return None


def installation_name(config_path: Path) -> str:
    """The server installation this config belongs to: the folder that contains the
    manager folder (servers/<Name>/manager/config.json -> <Name>)."""
    return Path(config_path).resolve().parent.parent.name


def window_title(cfg: "Config", app_title: str = APP_TITLE) -> str:
    """Window title with the server installation's name (e.g. "... - ServerA"), so the
    managers of several servers can be told apart."""
    name = cfg.manager_dir.parent.name
    return f"{app_title} - {name}" if name else app_title


def missing_packages_text(missing: list) -> str:
    """What to tell the user when rcon/psutil are not installed."""
    req = Path(__file__).resolve().parent / "requirements.txt"
    return (f"Missing Python package(s): {', '.join(missing)}.\n\n"
            "Start the managers with ServerStarter.bat: it installs them by itself.\n"
            f"Or open CMD and run:\n    python -m pip install -r \"{req}\"")


def config_missing_text(config_path: Path, app_title: str = APP_TITLE) -> str:
    """The manager was started without a usable config.json (e.g. double-clicked
    inside the shared program folder)."""
    return (f"{app_title}: no config.json at\n{config_path}\n\n"
            "Open the managers with ServerStarter.bat (in the main Server1 folder). It starts them "
            "with the config.json of the server you pick. A new server is set up with "
            "Server1-Installer.bat.")


def server_files_problem(cfg: "Config") -> Optional[str]:
    """None if the server folder looks usable, otherwise a readable message."""
    if not cfg.server_dir.is_dir():
        return (f"Server folder not found: {cfg.server_dir}. Put your server files there "
                "(or fix server_dir in config.json).")
    try:
        empty = next(cfg.server_dir.iterdir(), None) is None
    except OSError:
        empty = False
    if empty:
        return f"The server folder is empty: {cfg.server_dir}. Put your server files (server.jar, ...) in it."
    args = list(cfg.java_args)
    if "-jar" in args and args.index("-jar") + 1 < len(args):
        jar = args[args.index("-jar") + 1]
        if not (cfg.server_dir / jar).is_file():
            return (f"{jar} not found in {cfg.server_dir}. Put the server jar there, or change "
                    "the name after -jar in java_args in config.json.")
    return None


def _validate_types(data: dict) -> None:
    """SAFETY: reject wrong value types early (e.g. "5" instead of 5), so a typo
    can't silently break rotation or hourly backups later."""
    def bad(key: str, what: str):
        raise ConfigError(f"config.json: '{key}' must be {what} (got {data[key]!r}).")

    def is_int(v) -> bool:
        return isinstance(v, int) and not isinstance(v, bool)

    for key, (lo, hi) in _INT_RULES.items():
        if key in data and not (is_int(data[key]) and lo <= data[key] <= hi):
            bad(key, f"a whole number from {lo} to {hi}, without quotes")
    for key in _NUMBER_KEYS:
        if key in data and not ((is_int(data[key]) or isinstance(data[key], float)) and data[key] > 0):
            bad(key, "a number above 0, without quotes")
    for key in _STR_KEYS:
        if key in data and not isinstance(data[key], str):
            bad(key, "text in quotes")
    for key in _STR_LIST_KEYS:
        if key in data and not (isinstance(data[key], list) and all(isinstance(x, str) for x in data[key])):
            bad(key, 'a list of texts, like ["a", "b"]')
    w = data.get("shutdown_warnings_s")
    if w is not None and not (isinstance(w, list) and all(is_int(x) and x > 0 for x in w)):
        bad("shutdown_warnings_s", "a list of whole numbers of seconds, like [600, 60, 10]")
    for key in PATH_KEYS + OPTIONAL_PATH_KEYS:
        if key in data and not isinstance(data[key], str):
            bad(key, "a path in quotes")
        # "D:\backups\new" is valid JSON, but \b and \n become invisible control
        # characters. Refuse them instead of failing later with "folder not found".
        if key in data and any(ord(ch) < 32 for ch in data[key]):
            raise ConfigError(f"config.json: '{key}' contains a backslash code such as \\n or \\b. "
                              'Write Windows paths with / (e.g. "C:/MinecraftServer") or \\\\.')


def parse_properties(path: Path) -> dict:
    """Read a Java .properties file (server.properties) into a dict."""
    props: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return props
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "!")) or "=" not in line:
            continue
        key, _, value = line.partition("=")
        props[key.strip()] = value.strip()
    return props


def _path_inside(path: Path, folder: Path) -> bool:
    """True if path is folder itself or somewhere below it (Windows: any letter case)."""
    p = PurePath(os.path.normcase(os.path.normpath(str(path))))
    f = PurePath(os.path.normcase(os.path.normpath(str(folder))))
    return p == f or f in p.parents


def load_config(path: Path) -> Config:
    """Load config.json. Raises ConfigError with a readable message."""
    path = Path(path)
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError as e:
        raise ConfigError(f"Cannot read config file {path}: {e}") from None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ConfigError(
            f"config.json has a mistake on line {e.lineno}, column {e.colno}: {e.msg}.\n"
            'Tip: Windows paths in JSON need / or \\\\ (e.g. "C:/MinecraftServer").'
        ) from None
    if not isinstance(data, dict):
        raise ConfigError("config.json must contain one { ... } object.")

    # Keys starting with "_" are comments/help text and are ignored.
    data = {k: v for k, v in data.items() if not k.startswith("_")}
    missing = [k for k in REQUIRED_KEYS if not data.get(k)]
    if missing:
        raise ConfigError(f"config.json is missing required setting(s): {', '.join(missing)}")
    unknown = sorted(set(data) - _CONFIG_FIELDS)
    if unknown:
        raise ConfigError(f"config.json has unknown setting(s): {', '.join(unknown)}")
    _validate_types(data)

    base = path.parent.resolve()
    kwargs = dict(data)
    for key in PATH_KEYS:
        kwargs[key] = (resolve_java if key == "java_path" else _resolve_path)(str(data[key]), base)
    # Mod Manager paths: an empty value means "use the default". They are only
    # resolved here; mod_manager.py checks them before it changes anything.
    kwargs["mods_dir"] = (_resolve_path(data["mods_dir"], base) if data.get("mods_dir")
                          else kwargs["server_dir"] / "mods")
    kwargs["mod_data_dir"] = _resolve_path(data.get("mod_data_dir") or MOD_DATA_DIR_DEFAULT, base)
    try:
        cfg = Config(manager_dir=base, **kwargs)
    except TypeError as e:
        raise ConfigError(f"config.json has an invalid setting: {e}") from None
    # SAFETY: a backups folder inside the server folder would be backed up into
    # itself (every backup containing all older ones, the copy reading what it writes).
    if _path_inside(cfg.backups_dir, cfg.server_dir) or _path_inside(cfg.server_dir, cfg.backups_dir):
        raise ConfigError(f"backups_dir ({cfg.backups_dir}) must be a folder outside server_dir "
                          f"({cfg.server_dir}), and not a folder that contains it. "
                          "Example: server in C:/MinecraftServer, backups in C:/MinecraftServer-backups.")

    # The RCON password lives in ONE place: if config.json leaves it empty,
    # it is read from server.properties.
    props = parse_properties(cfg.server_dir / "server.properties")
    if not cfg.rcon_password:
        cfg.rcon_password = props.get("rcon.password", "")
    cfg.level_name = props.get("level-name", "") or "world"
    # SAFETY: every secret is registered so the log filter can hide it.
    for secret in (cfg.rcon_password, props.get("rcon.password", ""), props.get("r.password", ""),
                   cfg.curseforge_api_key):
        register_secret(secret)
    return cfg


EULA_URL = "https://aka.ms/MinecraftEULA"


def eula_state(server_dir: Path) -> Optional[bool]:
    """True/False = what eula.txt says; None = no eula.txt yet (the first start creates it)."""
    path = Path(server_dir) / "eula.txt"
    if not path.is_file():
        return None
    return parse_properties(path).get("eula", "").strip().lower() == "true"


def eula_text(server_dir: Path) -> str:
    return (f"The Minecraft EULA is not accepted for this server, so it stops right after starting. "
            f"Read it at {EULA_URL}. To accept it, open {Path(server_dir) / 'eula.txt'}, "
            "change eula=false to eula=true, save, and press 1 Start again.")


def check_server_properties(props: dict, cfg: Config) -> list:
    """Return human-readable warnings about server.properties.

    SAFETY: messages name the setting, never its value (no passwords).
    """
    warnings: list[str] = []
    has_password = bool(props.get("rcon.password"))
    if "r.password" in props and not has_password:
        warnings.append("server.properties has a setting called 'r.password'. Rename it to "
                        "'rcon.password' (and choose a new password), otherwise RCON stays off.")
    elif not has_password:
        warnings.append("server.properties has no 'rcon.password'. RCON will not start without one.")
    if props.get("enable-rcon", "").lower() != "true":
        warnings.append("server.properties: 'enable-rcon' is not true. Set enable-rcon=true.")
    if "conhide-online-players" in props:
        warnings.append("server.properties: 'conhide-online-players' looks mistyped. "
                        "It should be 'hide-online-players'.")
    port = props.get("rcon.port")
    if port and port != str(cfg.rcon_port):
        warnings.append(f"server.properties uses rcon.port={port} but config.json uses "
                        f"rcon_port={cfg.rcon_port}. Make them the same.")
    return warnings


# =====================================================================
# ===== SECTION 3: LOGGING =====
# =====================================================================
# What this does: writes everything that happens to manager.log
#                 (max 1 MB per file, 3 old files kept).
# Safe to change: the size/count numbers in setup_logging().

_SECRETS: set = set()
_SECRETS_LOCK = threading.Lock()


def register_secret(secret: str) -> None:
    """Remember a secret so it is replaced by **** in every log line."""
    if secret:
        with _SECRETS_LOCK:
            _SECRETS.add(secret)


class RedactFilter(logging.Filter):
    """SAFETY: replaces any registered secret (the RCON password) with ****."""

    def filter(self, record: logging.LogRecord) -> bool:
        with _SECRETS_LOCK:
            secrets = list(_SECRETS)
        if secrets:
            msg = record.getMessage()
            for s in secrets:
                msg = msg.replace(s, "****")
            record.msg, record.args = msg, None
        return True


def setup_logging(log_path: Path) -> logging.Logger:
    """Create the 'sv1' logger writing to log_path. Safe to call twice."""
    log = logging.getLogger(LOGGER_NAME)
    log.setLevel(logging.INFO)
    log.propagate = False
    for h in list(log.handlers):
        log.removeHandler(h)
        h.close()
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    handler.addFilter(RedactFilter())
    log.addHandler(handler)
    return log


def get_log() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


# =====================================================================
# ===== SECTION 4: SHARED STATE, LOCKS & EVENT QUEUE =====
# =====================================================================
# What this does: the EventBus is the ONLY way background threads talk
#                 to the GUI. Threads call events.post(...); the GUI reads
#                 them with events.drain() every 200 ms.
#
# Locks used in this program (each lives in the class that owns it):
#   ServerController._lock  - server state, process handle, start/stop
#   BackupManager._lock     - only one backup at a time
#   BackupManager.copy_phase- set while files are being copied
#   RconClient._lock        - one RCON command at a time
#   Scheduler._lock         - the timer list
#   ServerFilesLock         - SHARED with the Mod Manager (another program):
#                             server start, backup copy, mod install/remove
#
# SAFETY: background threads never touch tkinter widgets directly;
#         tkinter is not thread-safe and would crash or freeze.
# Safe to change: nothing here needs changing.

FILES_LOCK_NAME = "server-files.lock"           # the lock itself (next to config.json)
FILES_LOCK_INFO_NAME = "server-files-lock.json"  # who holds it - only used for messages


class ServerFilesLock:
    """SAFETY: ONE lock for every operation that must not overlap with a change
    to the server's files, shared by the Server Manager AND the Mod Manager:

        Server Manager: starting the server, a backup copying the files
        Mod Manager:    installing, replacing or removing mod files

    It is an operating-system file lock (msvcrt on Windows, flock elsewhere)
    on <manager folder>/server-files.lock, so it also works between the two
    programs, not only between threads. The OS releases it when the process
    that holds it ends - even after a crash or a kill - so it can never stay
    "stuck", and nothing ever has to guess that a lock is stale.

    server-files-lock.json only says WHO holds the lock, for messages. It is
    never used to decide whether the lock is free (an old file left by a crash
    is ignored once its process is gone, see holder()).
    """

    POLL_S = 0.1

    def __init__(self, folder: Path, app: str):
        self.path = Path(folder) / FILES_LOCK_NAME
        self.info_path = Path(folder) / FILES_LOCK_INFO_NAME
        self.app = app
        self._thread_lock = threading.Lock()  # threads of THIS program
        self._handle = None

    def acquire(self, operation: str, timeout: float = 0.0) -> bool:
        """Take the lock, waiting up to timeout seconds. True if taken."""
        deadline = time.monotonic() + max(timeout, 0.0)
        got = (self._thread_lock.acquire(timeout=timeout) if timeout > 0
               else self._thread_lock.acquire(blocking=False))
        if not got:
            return False
        try:
            while True:
                handle = self._try_os_lock()
                if handle is not None:
                    self._handle = handle
                    self._write_info(operation)
                    return True
                if time.monotonic() >= deadline:
                    self._thread_lock.release()
                    return False
                time.sleep(self.POLL_S)
        except BaseException:
            self._thread_lock.release()
            raise

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            info = _read_state_file(self.info_path)
            if info and info.get("pid") == os.getpid():
                self.info_path.unlink()
        except OSError:
            pass
        _os_unlock(handle)
        self._thread_lock.release()

    def held(self) -> bool:
        """True while THIS object holds the lock."""
        return self._handle is not None

    def is_free(self) -> bool:
        """Check by taking and releasing the lock at once. Never waits and writes
        nothing (the info file is left alone), so a check is invisible to others."""
        if not self._thread_lock.acquire(blocking=False):
            return False
        try:
            handle = self._try_os_lock()
            if handle is None:
                return False
            _os_unlock(handle)
            return True
        finally:
            self._thread_lock.release()

    def holder(self) -> Optional[dict]:
        """Who holds the lock (from the info file), or None if unknown/nobody.
        The entry is only believed if that process is still alive (same PID and
        start time), so a file left behind by a crash is ignored."""
        info = _read_state_file(self.info_path)
        if psutil is None or not isinstance(info, dict) or not info.get("pid"):
            return None
        try:
            p = psutil.Process(int(info["pid"]))
            if abs(p.create_time() - float(info.get("create_time", 0))) > 2:
                return None
        except (psutil.Error, ValueError, TypeError, AttributeError):
            return None
        return info

    def describe_holder(self) -> str:
        """'the Mod Manager (installing mods, PID 1234, since 18:05:01)' or a fallback."""
        info = self.holder()
        if info is None:
            return "another program"
        since = info.get("since", "")
        return (f"the {info.get('app', 'other program')} ({info.get('operation', 'busy')}, "
                f"PID {info.get('pid')}{', since ' + since if since else ''})")

    def _try_os_lock(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            f = open(self.path, "a+b")
        except OSError:
            return None
        try:
            if IS_WINDOWS:
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError:
            f.close()
            return None

    def _write_info(self, operation: str) -> None:
        try:
            create_time = psutil.Process(os.getpid()).create_time() if psutil else 0.0
        except psutil.Error:
            create_time = 0.0
        data = {"app": self.app, "operation": operation, "pid": os.getpid(),
                "create_time": create_time, "since": datetime.now().strftime("%H:%M:%S")}
        tmp = self.info_path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, self.info_path)
        except OSError:
            pass  # only used for messages


def _os_unlock(handle) -> None:
    try:
        if IS_WINDOWS:
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    handle.close()

@dataclass
class Event:
    time: datetime
    kind: str          # info | warn | error | state | progress | timers | saving_off
    message: str
    data: dict


class EventBus:
    """Thread-safe queue of events for the GUI (also written to the log)."""

    _LEVELS = {"error": logging.ERROR, "warn": logging.WARNING}

    def __init__(self) -> None:
        self._q: "queue.Queue[Event]" = queue.Queue()

    def post(self, kind: str, message: str = "", **data) -> None:
        if message:
            get_log().log(self._LEVELS.get(kind, logging.INFO), message)
        self._q.put(Event(datetime.now(), kind, message, data))

    def drain(self) -> list:
        out = []
        while True:
            try:
                out.append(self._q.get_nowait())
            except queue.Empty:
                return out


# =====================================================================
# ===== SECTION 5: RCON CLIENT =====
# =====================================================================
# What this does: sends commands to the server through RCON (the same as
#                 typing them in the server console, but from this program).
#                 Every command opens a short connection and closes it again.
# Safe to change: nothing usually; timeouts are set in config.json.
#
# Library notes (rcon 2.4.x): rcon.source.Client(host, port, *, timeout=,
# passwd=, frag_threshold=). We pass a huge frag_threshold to switch OFF the
# library's "fragment detection", because Minecraft does not answer the empty
# probe packet it sends (it would hang). Long replies are cut at 4096 bytes.

# SAFETY: these commands are reserved for the manager itself.
#   stop     -> use the Stop button / a shutdown timer, so the post-shutdown
#               backup runs and the manager knows the stop was intended.
#   save-off -> could leave world saving switched off.
#   save-on  -> controlled by the backup system.
BLOCKED_COMMANDS = ("stop", "save-off", "save-on")


def is_blocked_command(cmd: str) -> bool:
    """True if cmd runs one of BLOCKED_COMMANDS (any case, '/' allowed), also
    when hidden inside 'execute ... run stop'."""
    words = [w.lower() for w in cmd.strip().lstrip("/").split()]
    if not words:
        return False
    if words[0] in BLOCKED_COMMANDS:
        return True
    return any(prev == "run" and w.lstrip("/") in BLOCKED_COMMANDS for prev, w in zip(words, words[1:]))


class RconError(ManagerError):
    """RCON could not be reached or the command failed."""


class RconAuthError(RconError):
    """The server rejected the RCON password."""


class RconClient:
    def __init__(self, host: str, port: int, password: str, timeout: float):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._password = password  # SAFETY: never printed or logged
        register_secret(password)
        self._lock = threading.Lock()  # one command at a time
        self.last_ok: Optional[bool] = None  # result of the last command (for the status display)
        self.auth_failed = False             # True after the server rejected the password

    def command(self, cmd: str, timeout: Optional[float] = None,
                lock_timeout: Optional[float] = None) -> str:
        """Run one command and return the server's reply text.

        lock_timeout: give up (RconError "busy") if another command is still running
        after this many seconds. None = wait as long as it takes.
        Raises RconAuthError (wrong password) or RconError (anything else).
        """
        wait = self.timeout if timeout is None else timeout
        if not self._lock.acquire(timeout=-1 if lock_timeout is None else lock_timeout):
            raise RconError("RCON is busy with another command right now.")
        try:
            try:
                with _RconLibClient(self.host, self.port, passwd=self._password,
                                    timeout=wait, frag_threshold=1 << 30) as client:
                    reply = client.run(cmd)
                self.last_ok = True
                self.auth_failed = False
                return reply
            except _RconWrongPassword:
                self.last_ok = False
                self.auth_failed = True
                raise RconAuthError(
                    "RCON password rejected. Check rcon.password in server.properties "
                    "(and rcon_password in config.json, if you set it there).") from None
            except Exception as e:  # socket errors, timeouts, broken replies
                self.last_ok = False
                raise RconError(f"RCON failed at {self.host}:{self.port} "
                                f"({type(e).__name__}: {e or 'no reply'})") from None
        finally:
            self._lock.release()

    def ping(self) -> bool:
        """True if the server answers a harmless 'list' command. Never raises."""
        try:
            self.command("list")
            return True
        except RconError:
            return False


# =====================================================================
# ===== SECTION 6: SERVER PROCESS =====
# =====================================================================
# What this does: starts the server in its own CMD window, finds a server
#                 that is already running, watches it every second, and
#                 stops it gracefully through RCON.
# Safe to change: messages. Be careful with everything else.
#
# SAFETY - THE KILL RULE:
#   The server process is killed in exactly ONE place: force_kill(), and only
#   after you typed KILL in the Stop dialog. Nothing else in this program
#   (timers, errors, closing the window, timeouts) ever kills the server.
#
# Server states:
#   STOPPED  - no server process is running
#   STARTING - the java process exists but RCON does not answer yet
#   RUNNING  - RCON answers, the server is ready
#   STOPPING - 'stop' was sent, waiting for java to exit
#   FAILED   - the process ended without being asked to (crash / window closed)

class ServerState(Enum):
    STOPPED = "STOPPED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    STOPPING = "STOPPING"
    FAILED = "FAILED"


class Detect(Enum):
    NONE = "none"        # no server found
    FOUND = "found"      # a server is running
    UNKNOWN = "unknown"  # can't tell (a java process we are not allowed to inspect)


def _same_path(a: str, b: Path) -> bool:
    try:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(str(b)))
    except (OSError, ValueError):
        return False


def _read_state_file(state_file: Path) -> Optional[dict]:
    try:
        return json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def port_listening(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    """True if something already accepts connections on host:port."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def port_clash_problem(cfg: "Config", props: dict, listening: Optional[Callable] = None) -> Optional[str]:
    """None, or a message if the server's game port or RCON port is already taken.

    What this does: stops a second copy of the package (or any other program) from
                    fighting over a port. Only called when OUR server is not running.
    SAFETY: the message names the setting and the port, never a password.
    """
    check = listening or port_listening
    try:
        game_port = int(props.get("server-port") or 25565)
    except ValueError:
        game_port = 25565
    host = props.get("server-ip") or "127.0.0.1"
    if check(game_port, host):
        return (f"Port {game_port} (server-port in server.properties) is already in use by another "
                "program or server. Two servers cannot share a port: give each server its own "
                "server-port in server.properties.")
    if props.get("enable-rcon", "").lower() == "true" and check(cfg.rcon_port, cfg.rcon_host):
        return (f"RCON port {cfg.rcon_port} (rcon.port in server.properties) is already in use by another "
                "program or server. Give each server its own rcon.port in server.properties "
                "and the same number as rcon_port in config.json.")
    return None


def _console_window_of(pid: int) -> int:
    """Windows: handle of the console window that belongs to process pid (0 if none)."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    found = []
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def check(hwnd, _lparam):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            name = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, name, 64)
            if name.value == "ConsoleWindowClass":
                found.append(hwnd)
                return False  # stop looking
        return True

    user32.EnumWindows(proc_type(check), 0)
    if found:
        return found[0]
    # Fallback: borrow the server's console for a moment (only if we have none of our own).
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetConsoleWindow.restype = wintypes.HWND
    if k32.GetConsoleWindow():
        return 0
    if not k32.AttachConsole(pid):
        return 0
    try:
        return k32.GetConsoleWindow() or 0
    finally:
        k32.FreeConsole()


def lock_console_close(pid: int) -> bool:
    """Grey out the X button of the server's console window. True if it is locked.

    SAFETY: this only removes "Close" from that window's menu. It never closes,
    kills or changes the server. When Java exits, the window closes by itself.
    """
    if not IS_WINDOWS:
        return False
    import ctypes
    from ctypes import wintypes
    hwnd = _console_window_of(pid)
    if not hwnd:
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetSystemMenu.restype = wintypes.HMENU
    user32.GetSystemMenu.argtypes = [wintypes.HWND, wintypes.BOOL]
    user32.DeleteMenu.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
    user32.GetMenuState.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
    user32.GetMenuState.restype = wintypes.UINT
    user32.DrawMenuBar.argtypes = [wintypes.HWND]
    SC_CLOSE, MF_BYCOMMAND = 0xF060, 0x0
    menu = user32.GetSystemMenu(hwnd, False)
    if not menu:
        return False
    user32.DeleteMenu(menu, SC_CLOSE, MF_BYCOMMAND)
    user32.DrawMenuBar(hwnd)
    return user32.GetMenuState(menu, SC_CLOSE, MF_BYCOMMAND) == 0xFFFFFFFF  # = item gone


def detect_running_server(cfg: Config, rcon: RconClient, state_file: Path, use_rcon: bool = True) -> tuple:
    """Is a server already running from cfg.server_dir? Returns (Detect, pid or None).

    Checks, in order:
      1. server_state.json written when this program started the server;
      2. every java process whose working folder is the server folder
         (this also finds a server started by hand with RUN.bat);
      3. whether RCON answers (skipped with use_rcon=False: on Windows a refused
         connection takes ~2 s, too slow for the check during a backup copy).
    SAFETY: if a java process exists but Windows won't tell us its folder,
    the answer is UNKNOWN, and starting / offline backups are refused.
    """
    names = {n.lower() for n in cfg.process_names}

    # 1. our own state file
    info = _read_state_file(state_file)
    if info and info.get("pid"):
        try:
            p = psutil.Process(int(info["pid"]))
            if (p.status() != psutil.STATUS_ZOMBIE and p.name().lower() in names
                    and abs(p.create_time() - float(info.get("create_time", 0))) < 2):
                # SAFETY: a COPIED package carries the original's state file. Only trust
                # it if that process really runs from THIS server folder.
                try:
                    same_folder = _same_path(p.cwd(), cfg.server_dir)
                except psutil.AccessDenied:
                    same_folder = True  # folder hidden from us: keep the old behaviour
                if same_folder:
                    return Detect.FOUND, p.pid
        except (psutil.Error, ValueError, TypeError):
            pass

    # 2. scan processes
    unknown = False
    for p in psutil.process_iter(["pid", "name"]):
        try:
            if (p.info.get("name") or "").lower() not in names:
                continue
            if p.pid == os.getpid():
                continue
            try:
                if _same_path(p.cwd(), cfg.server_dir):
                    if p.status() == psutil.STATUS_ZOMBIE:
                        continue
                    return Detect.FOUND, p.pid
                continue
            except psutil.AccessDenied:
                pass
            # Folder hidden from us: maybe the command line mentions the folder.
            try:
                cmd = " ".join(p.cmdline())
                if os.path.normcase(str(cfg.server_dir)) in os.path.normcase(cmd):
                    return Detect.FOUND, p.pid
            except psutil.AccessDenied:
                pass
            unknown = True
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            continue

    # 3. RCON
    if use_rcon and rcon.ping():
        return Detect.FOUND, None
    return (Detect.UNKNOWN if unknown else Detect.NONE), None


class _WinExitCode:
    """Windows only: keeps a handle to a process we did NOT start, so its exit
    code can still be read after it ends (psutil can't do that for non-children)."""

    SYNCHRONIZE = 0x00100000
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    def __init__(self, pid: int):
        import ctypes
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._handle = self._k32.OpenProcess(
            self.SYNCHRONIZE | self.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)

    def exit_code(self) -> Optional[int]:
        import ctypes
        if not self._handle:
            return None
        code = ctypes.c_ulong()
        if not self._k32.GetExitCodeProcess(self._handle, ctypes.byref(code)):
            return None
        return None if code.value == 259 else int(code.value)  # 259 = STILL_ACTIVE

    def close(self) -> None:
        if self._handle:
            self._k32.CloseHandle(self._handle)
            self._handle = None


class NullGate:
    """Stand-in for the backup system before it is connected (no copy running)."""

    def copy_in_progress(self) -> bool:
        return False

    def copy_is_offline(self) -> bool:
        return False

    def wait_copy_done(self, timeout: float) -> bool:
        return True


class ServerController:
    """Owns the server process. All state changes go through self._lock."""

    PING_EVERY_S = 5.0  # tunable: seconds between RCON checks while STARTING
    LOCK_CLOSE_TRIES = 30  # polls to look for the server window before giving up

    def __init__(self, cfg: Config, rcon: RconClient, events: EventBus, gate=None):
        self.cfg = cfg
        self.rcon = rcon
        self.events = events
        self.gate = gate or NullGate()  # the backup system (see SECTION 7)
        self.state_file = cfg.manager_dir / STATE_FILE_NAME
        # SAFETY: shared with the Mod Manager (see SECTION 4). Lock order is always
        # files_lock first, then self._lock - never the other way round.
        self.files_lock = ServerFilesLock(cfg.manager_dir, "Server Manager")
        self._lock = threading.RLock()
        self._listeners: list = []
        self._state = ServerState.STOPPED
        self._popen: Optional[subprocess.Popen] = None
        self._proc = None  # psutil.Process
        self._win_exit = None  # _WinExitCode for a re-attached server (Windows)
        self._auth_reported = False
        self._started_mono: Optional[float] = None
        self._started_epoch: Optional[float] = None
        self._running_since: Optional[float] = None
        self._stop_requested = False
        self._stop_deadline: Optional[float] = None
        self._last_ping = 0.0
        self._warned_startup = False
        self._warned_stop = False
        self._close_locked_pid: Optional[int] = None  # server window whose X is locked
        self._close_try_pid: Optional[int] = None
        self._close_tries = 0

    # ----- read-only properties -----------------------------------------
    @property
    def lock(self) -> threading.RLock:
        return self._lock

    @property
    def state(self) -> ServerState:
        return self._state

    @property
    def pid(self) -> Optional[int]:
        proc = self._proc
        return proc.pid if proc is not None else None

    @property
    def running_since(self) -> Optional[float]:
        """time.monotonic() when the server became RUNNING (None if not running)."""
        return self._running_since

    @property
    def stop_requested(self) -> bool:
        return self._stop_requested

    @property
    def started_at(self) -> Optional[datetime]:
        return datetime.fromtimestamp(self._started_epoch) if self._started_epoch else None

    def uptime_s(self) -> Optional[float]:
        return time.time() - self._started_epoch if self._started_epoch and self._proc else None

    def add_listener(self, fn: Callable) -> None:
        """fn(old_state, new_state, clean) is called after every state change."""
        self._listeners.append(fn)

    # ----- internal helpers ------------------------------------------------
    def _set_state(self, new: ServerState) -> Optional[tuple]:
        """Change state (caller holds the lock). Returns (old, new) for _notify."""
        old = self._state
        if old is new:
            return None
        self._state = new
        return old, new

    def _notify(self, change: Optional[tuple], clean: bool = False, message: str = "",
                kind: str = "info") -> None:
        """Tell the GUI and listeners about a change. Never call with the lock held."""
        if change is None:
            return
        old, new = change
        self.events.post("state", f"Server is {new.value}", state=new.value)
        if message:
            self.events.post(kind, message)
        for fn in list(self._listeners):
            try:
                fn(old, new, clean)
            except Exception:
                get_log().exception("State listener failed")

    def _clear_process(self) -> None:
        if self._win_exit is not None:
            self._win_exit.close()
            self._win_exit = None
        self._popen = None
        self._proc = None
        self._started_epoch = None
        self._running_since = None
        self._stop_requested = False
        self._stop_deadline = None
        try:
            self.state_file.unlink()
        except OSError:
            pass

    def _write_state_file(self) -> None:
        data = {"pid": self._proc.pid, "create_time": self._proc.create_time()}
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def _is_alive(self) -> bool:
        if self._popen is not None:
            return self._popen.poll() is None
        proc = self._proc
        if proc is None:
            return False
        try:
            return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
        except psutil.Error:
            return False

    def _exit_code(self) -> Optional[int]:
        if self._popen is not None:
            return self._popen.poll()
        if self._win_exit is not None:
            code = self._win_exit.exit_code()
            if code is not None:
                return code
        try:
            return self._proc.wait(timeout=0) if self._proc is not None else None
        except (psutil.Error, Exception):
            return None

    def _log_shows_clean_stop(self) -> bool:
        """Did latest.log record a normal shutdown ('Stopping server') this run?
        Used only when the exit code is unknown (a re-attached server)."""
        log = self.cfg.server_dir / "logs" / "latest.log"
        try:
            if log.stat().st_mtime < (self._started_epoch or 0) - 1:
                return False
            with open(log, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 16384))
                tail = f.read().decode("utf-8", errors="replace")
            return "Stopping server" in tail
        except OSError:
            return False

    def _new_crash_report(self) -> bool:
        folder = self.cfg.server_dir / "crash-reports"
        since = (self._started_epoch or 0) - 1
        try:
            return any(f.stat().st_mtime >= since for f in folder.iterdir() if f.is_file())
        except OSError:
            return False

    # ----- actions -------------------------------------------------------------
    FILES_LOCK_WAIT_S = 2.0  # tunable: how long start() waits for the shared files lock

    def files_busy(self) -> bool:
        """True while another program/thread holds the shared files lock
        (e.g. the Mod Manager is installing mods)."""
        return not self.files_lock.is_free()

    def start(self) -> None:
        """Start the server in a new CMD window. Raises ManagerError if unsafe."""
        # SAFETY: never start while the Mod Manager changes mod files (or a backup
        # copies the files). The lock is held until the java process exists, so the
        # Mod Manager - which checks for that process while holding the same lock -
        # can never change a mod while the server is starting.
        if not self.files_lock.acquire("starting the server", timeout=self.FILES_LOCK_WAIT_S):
            raise ManagerError(f"Not starting: {self.files_lock.describe_holder()} is changing the "
                               "server files right now. Start again when it has finished.")
        try:
            change = self._start_locked()
        finally:
            self.files_lock.release()
        self._notify(change, message=f"Server process started (PID {self.pid}). "
                                     "Waiting for RCON to answer...")

    def _start_locked(self) -> Optional[tuple]:
        with self._lock:
            if self._state not in (ServerState.STOPPED, ServerState.FAILED):
                raise ManagerError(f"The server is already running (state {self._state.value}).")
            # SAFETY: never start while a backup copies the files of a stopped
            # server, or the copy could catch half-written files.
            if self.gate.copy_in_progress() and self.gate.copy_is_offline():
                raise ManagerError("A backup is copying the server files right now. "
                                   "Start the server after the copy finishes.")
            det, pid = detect_running_server(self.cfg, self.rcon, self.state_file)
            if det is Detect.FOUND:
                where = f" (PID {pid})" if pid else " (RCON answers)"
                hint = ("" if pid else " If this is a different server, give each server "
                        "its own rcon.port in server.properties.")
                raise ManagerError(f"A server is already running from this folder{where}. "
                                   f"Not starting a second copy.{hint}")
            if det is Detect.UNKNOWN:
                raise ManagerError("Can't tell whether a server is already running: a Java process "
                                   "exists that Windows won't let this program inspect. "
                                   "Not starting, to be safe.")
            if len(self.cfg.java_path.parts) == 1:
                # Java may have been installed after the manager opened: look again.
                self.cfg.java_path = resolve_java(str(self.cfg.java_path), self.cfg.manager_dir)
            problem = java_problem(self.cfg)
            if problem:
                raise ManagerError(problem)
            problem = server_files_problem(self.cfg)
            if problem:
                raise ManagerError(problem)
            problem = port_clash_problem(self.cfg, parse_properties(self.cfg.server_dir / "server.properties"))
            if problem:
                raise ManagerError(problem)
            # SAFETY: CREATE_NEW_CONSOLE gives the server its own window, and we
            # do NOT redirect stdin/stdout/stderr, so its console works normally
            # and closing this program does not affect it.
            flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
            try:
                self._popen = subprocess.Popen(
                    [str(self.cfg.java_path), *self.cfg.java_args],
                    cwd=str(self.cfg.server_dir), creationflags=flags)
                self._proc = psutil.Process(self._popen.pid)
            except (OSError, psutil.Error) as e:
                self._popen = self._proc = None
                raise ManagerError(f"Could not start the server: {e}") from None
            now = time.monotonic()
            self._started_mono = now
            self._started_epoch = time.time()
            self._last_ping = 0.0  # ping on the first poll
            self._warned_startup = False
            self._auth_reported = False
            self._stop_requested = False
            try:
                self._write_state_file()
            except OSError as e:
                get_log().warning("Could not write %s: %s", self.state_file, e)
            return self._set_state(ServerState.STARTING)

    def attach_existing(self) -> bool:
        """Watch a server that was already running when this program opened."""
        with self._lock:
            if self._proc is not None:
                return False
            det, pid = detect_running_server(self.cfg, self.rcon, self.state_file)
            if det is not Detect.FOUND or pid is None:
                return False
            try:
                self._proc = psutil.Process(pid)
                self._started_epoch = self._proc.create_time()
            except psutil.Error:
                self._proc = None
                return False
            self._popen = None
            if IS_WINDOWS:
                try:
                    self._win_exit = _WinExitCode(pid)
                except Exception:  # never let this block re-attaching
                    self._win_exit = None
            self._started_mono = time.monotonic()
            self._last_ping = 0.0
            self._warned_startup = False
            self._auth_reported = False
            try:
                self._write_state_file()
            except OSError:
                pass
            change = self._set_state(ServerState.STARTING)
        self._notify(change, message=f"Re-attached to the running server (PID {pid}).")
        return True

    def request_graceful_stop(self) -> None:
        """Send 'stop' through RCON. Blocks briefly; call it from a worker thread."""
        with self._lock:
            if self._state is not ServerState.RUNNING:
                raise ManagerError(f"The server is not running (state {self._state.value}).")
        # SAFETY: if a backup is copying files right now, let the copy finish
        # first (it is short), so 'save-on' happens before the server stops.
        # The final check is made while holding the lock, and the backup system
        # starts a copy only while holding the same lock, so the two can't overlap.
        told = False
        while True:
            if self.gate.copy_in_progress():
                if not told:
                    self.events.post("info", "Waiting for the backup copy to finish before stopping...")
                    told = True
                if not self.gate.wait_copy_done(3600):
                    raise ManagerError("The backup copy is still running. Stop was cancelled.")
            with self._lock:
                if self._state is not ServerState.RUNNING:
                    raise ManagerError(f"The server is not running (state {self._state.value}).")
                if self.gate.copy_in_progress():
                    continue
                self._stop_requested = True
                break
        try:
            self.rcon.command("stop")
        except RconError as e:
            with self._lock:
                self._stop_requested = False
            raise ManagerError(f"Could not send 'stop' through RCON: {e}\n"
                               "The server is still running. Nothing was killed.") from None
        with self._lock:
            change = None
            if self._state is ServerState.RUNNING and self._proc is not None:
                self._stop_deadline = time.monotonic() + self.cfg.stop_timeout_s
                self._warned_stop = False
                change = self._set_state(ServerState.STOPPING)
        self._notify(change, message="Stop command sent. Waiting for the server to save and close...")

    def force_kill(self, confirm: str) -> None:
        """SAFETY: the ONLY function that kills the server. Needs confirm == 'KILL'."""
        if confirm != "KILL":
            raise ManagerError("Force kill not done: type KILL (capital letters) to confirm.")
        with self._lock:
            proc = self._proc
            if proc is None:
                raise ManagerError("There is no server process to kill.")
            try:
                proc.kill()
                proc.wait(timeout=10)
            except psutil.NoSuchProcess:
                pass
            except psutil.Error as e:
                raise ManagerError(f"Force kill failed: {e}") from None
            if self._popen is not None:
                try:
                    self._popen.wait(timeout=5)  # reap the process
                except Exception:
                    pass
            self._clear_process()
            change = self._set_state(ServerState.STOPPED)
        self._notify(change, clean=False, kind="warn",
                     message="Server was force-killed. Progress since the last save may be lost. "
                             "No automatic backup was made.")

    # ----- monitoring (called every second by the engine loop) ------------------
    def poll(self, now: Optional[float] = None) -> None:
        now = time.monotonic() if now is None else now
        change, clean, message, kind = None, False, "", "info"
        with self._lock:
            state = self._state
            if state in (ServerState.STOPPED, ServerState.FAILED):
                return
            if not self._is_alive():
                code = self._exit_code()
                # SAFETY: a stop is "clean" only if java exited normally AND wrote no
                # crash report - even when we asked it to stop (a crash while saving
                # must not get an automatic backup that pushes out a good one).
                # If the exit code is unknown (re-attached server), a requested stop
                # or "Stopping server" in latest.log counts as a normal exit.
                if code is None:
                    exited_ok = self._stop_requested or self._log_shows_clean_stop()
                else:
                    exited_ok = code == 0
                clean = exited_ok and not self._new_crash_report()
                # Minecraft checks the EULA before it loads anything and then exits with
                # code 0, which looks like a clean stop. A server that quits on its own
                # while STARTING with the EULA not accepted changed nothing: say why it
                # stopped, and make no post-shutdown backup (it would contain no world
                # and fail its check). Every other exit keeps the rules above.
                eula_refused = (state is ServerState.STARTING and not self._stop_requested
                                and eula_state(self.cfg.server_dir) is not True)
                self._clear_process()
                if eula_refused:
                    change = self._set_state(ServerState.STOPPED)
                    clean = False
                    kind, message = "warn", eula_text(self.cfg.server_dir)
                elif clean:
                    change = self._set_state(ServerState.STOPPED)
                    message = "Server stopped."
                else:
                    change = self._set_state(ServerState.FAILED)
                    message = (f"The server process ended unexpectedly (exit code {code}). "
                               "See logs/latest.log and crash-reports in the server folder.")
                    kind = "error"
            elif state is ServerState.STARTING:
                if now - self._last_ping >= self.PING_EVERY_S:
                    self._last_ping = now
                    ready = False
                    try:
                        self.rcon.command("list", lock_timeout=0.5)  # busy = try next round
                        ready = True
                    except RconAuthError as e:
                        if not self._auth_reported:  # tell once, not every 5 s
                            self._auth_reported = True
                            kind, message = "error", str(e)
                    except RconError:
                        pass
                    if ready:
                        self._running_since = now
                        change = self._set_state(ServerState.RUNNING)
                        kind, message = "info", "Server is ready (RCON answers)."
                    elif message:
                        pass
                    elif (not self._warned_startup and self._started_mono is not None
                          and now - self._started_mono > self.cfg.startup_timeout_s):
                        self._warned_startup = True
                        kind, message = "warn", (
                            f"The server has not answered RCON after {self.cfg.startup_timeout_s} s. "
                            "Still waiting; nothing was killed. Check the server window and "
                            "the RCON settings in server.properties.")
            elif state is ServerState.STOPPING:
                if (not self._warned_stop and self._stop_deadline is not None
                        and now > self._stop_deadline):
                    self._warned_stop = True
                    kind, message = "warn", (
                        f"The server has not stopped {self.cfg.stop_timeout_s} s after 'stop'. "
                        "Nothing was killed. Check the server window; if it is frozen, "
                        "use Stop -> Force kill.")
        if change is not None:
            self._notify(change, clean=clean, message=message, kind=kind)
        elif message:
            self.events.post(kind, message)
        self._lock_window_close()

    def _lock_window_close(self) -> None:
        """Grey out the server window's X button once per server process (see SECTION 1)."""
        if not LOCK_SERVER_WINDOW_CLOSE:
            return
        with self._lock:
            watching = self._state in (ServerState.STARTING, ServerState.RUNNING, ServerState.STOPPING)
            pid = self.pid if watching else None
        if pid is None or pid == self._close_locked_pid:
            return
        if pid != self._close_try_pid:
            self._close_try_pid, self._close_tries = pid, 0
        if self._close_tries >= self.LOCK_CLOSE_TRIES:
            return
        self._close_tries += 1
        try:
            locked = lock_console_close(pid)
        except Exception as e:  # never let this disturb watching the server
            get_log().warning("Could not lock the server window's X button: %s", e)
            locked = False
        if locked:
            self._close_locked_pid = pid
            self.events.post("info", "Server window: the X button is locked while the server runs "
                                     "(stop it with 2 Stop or by typing stop there).")
        elif self._close_tries == self.LOCK_CLOSE_TRIES:
            get_log().info("Server window not found; its X button stays as it is.")


# =====================================================================
# ===== SECTION 7: BACKUP SYSTEM =====
# =====================================================================
# What this does: makes verified zip backups of the WHOLE server folder.
#
#   backups_dir/
#     2026-12-11_17-05-00/          <- a finished, verified backup
#        SV1-backups.zip
#        backup-info.json           <- time, trigger, size, verified=true
#     .tmp-2026-12-11_18-05-00/     <- a backup still being made (never trusted)
#
# The procedure (see BackupManager.run_backup) is:
#   1. only one backup at a time            6. zip the copy
#   2. check free disk space                7. verify the zip (CRC, count, size)
#   3. (server running) save-off + flush    8. write backup-info.json
#   4. copy the files to .tmp-<time>/snapshot   9. rename .tmp-<time> -> <time>
#   5. (server running) save-on - ALWAYS   10. delete backups beyond keep_backups
#
# Safe to change: exclude lists and numbers in config.json. Be careful here.

class BackupError(ManagerError):
    """A backup failed. Existing backups are never touched when this happens."""


ProgressFn = Callable[[str, float], None]  # (phase, fraction 0..1)


def _on_rm_error(func, path, _exc) -> None:
    """Windows can't delete read-only files: clear the read-only flag and retry."""
    import stat
    os.chmod(path, stat.S_IWRITE)
    func(path)


def long_path(path, windows: bool = IS_WINDOWS) -> str:
    """Windows: the '\\\\?\\' form of a path, which may be longer than 260 characters.
    A backup copy sits deeper than the server folder (backups\\.tmp-<time>\\snapshot\\...),
    so a deep mod/config file could otherwise fail to copy. Other systems: unchanged."""
    s = str(path)
    if not windows or s.startswith("\\\\?\\"):
        return s
    if IS_WINDOWS:
        s = os.path.abspath(s)
    if s.startswith("\\\\"):  # network share \\server\share\...
        return "\\\\?\\UNC\\" + s[2:]
    return "\\\\?\\" + s


def remove_tree(path: Path) -> None:
    """shutil.rmtree that also deletes read-only files (raises OSError on failure)."""
    if sys.version_info >= (3, 12):
        shutil.rmtree(long_path(path), onexc=_on_rm_error)
    else:  # pragma: no cover - Python 3.10/3.11
        shutil.rmtree(long_path(path), onerror=_on_rm_error)


def _rename_with_retry(src: Path, dst: Path, tries: int = 5) -> None:
    """Antivirus/indexers can hold new files open for a moment: retry the rename."""
    for attempt in range(tries):
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(1.0)


def make_timestamp(dt: datetime) -> str:
    return dt.strftime(TIMESTAMP_FORMAT)


def is_excluded(rel: PurePosixPath, is_dir: bool, cfg: Config) -> bool:
    """Should this path (relative to the server folder) be left out of backups?

    exclude_dirs  -> only TOP-LEVEL folders (so config/logs is still backed up)
    exclude_files -> file names anywhere (e.g. world/session.lock)
    """
    if is_dir:
        return len(rel.parts) == 1 and any(fnmatch.fnmatch(rel.name, pat) for pat in cfg.exclude_dirs)
    if len(rel.parts) > 1 and is_excluded(PurePosixPath(rel.parts[0]), True, cfg):
        return True
    return any(fnmatch.fnmatch(rel.name, pat) for pat in cfg.exclude_files)


def scan_tree(src: Path, cfg: Config) -> list:
    """List every file to back up as (absolute path, relative posix path, size)."""
    files: list = []
    backups_real = os.path.normcase(os.path.realpath(str(cfg.backups_dir)))

    def on_error(err: OSError):
        raise BackupError(f"Cannot read folder {err.filename}: {err.strerror}")

    for dirpath, dirnames, filenames in os.walk(src, onerror=on_error):
        here = Path(dirpath)
        rel_here = PurePosixPath(here.relative_to(src).as_posix())
        keep_dirs = []
        for d in sorted(dirnames):
            rel = rel_here / d if str(rel_here) != "." else PurePosixPath(d)
            # never back up the backups folder into itself
            if os.path.normcase(os.path.realpath(str(here / d))) == backups_real:
                continue
            if not is_excluded(rel, True, cfg):
                keep_dirs.append(d)
        dirnames[:] = keep_dirs
        for name in sorted(filenames):
            rel = rel_here / name if str(rel_here) != "." else PurePosixPath(name)
            if is_excluded(rel, False, cfg):
                continue
            path = here / name
            try:
                size = path.stat().st_size
            except OSError as e:
                raise BackupError(f"Cannot read {rel}: {e.strerror or e}") from None
            files.append((path, rel, size))
    return files


def snapshot_copy(files: list, dest: Path, should_abort: Callable[[], bool],
                  progress: ProgressFn) -> tuple:
    """Copy the scanned files into dest. Returns (file_count, total_bytes).

    SAFETY: ANY file that cannot be copied fails the whole backup - a backup
    with a missing file could silently lose part of your world.
    """
    total = sum(size for _, _, size in files) or 1
    done_bytes = 0
    count = 0
    for src, rel, size in files:
        if should_abort():
            raise BackupError("Backup aborted: the server state changed during the copy.")
        target = dest.joinpath(*rel.parts)
        try:
            os.makedirs(long_path(target.parent), exist_ok=True)
            shutil.copy2(long_path(src), long_path(target))
            copied = os.stat(long_path(target)).st_size
        except OSError as e:
            raise BackupError(f"Could not copy {rel}: {e.strerror or e}") from None
        done_bytes += copied
        count += 1
        progress("copying", min(done_bytes / total, 1.0))
    # SAFETY: check once more AFTER the last file - something may have changed
    # while it was being copied (e.g. saving switched back on at logoff).
    if should_abort():
        raise BackupError("Backup aborted: the server state changed during the copy.")
    return count, done_bytes


def _fsync_file(path: Path) -> None:
    """Force a file to disk (protects against power loss right after a backup)."""
    with open(path, "rb+") as f:
        os.fsync(f.fileno())


def zip_snapshot(snapshot: Path, zip_path: Path, level: int, progress: ProgressFn) -> None:
    """Zip every file under snapshot into zip_path (paths stored with /)."""
    entries = []
    root = long_path(snapshot)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            arc = os.path.relpath(full, root).replace(os.sep, "/")
            entries.append((full, arc, os.stat(full).st_size))
    total = sum(s for _, _, s in entries) or 1
    done = 0
    try:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED,
                             compresslevel=level, allowZip64=True) as zf:
            for p, arc, size in entries:
                zf.write(p, arc)
                done += size
                progress("zipping", min(done / total, 1.0))
        _fsync_file(zip_path)
    except OSError as e:
        raise BackupError(f"Could not write the zip file: {e.strerror or e}") from None


def verify_zip(zip_path: Path, expected_count: int, expected_bytes: int, level_name: str) -> None:
    """SAFETY: a backup only counts if it can be read back completely.

    Checks the CRC of every file, the file count, the total size, and that
    the world's level.dat is inside. Raises BackupError on any problem.
    """
    try:
        with zipfile.ZipFile(zip_path) as zf:
            bad = zf.testzip()
            infos = [i for i in zf.infolist() if not i.is_dir()]
            names = {i.filename for i in infos}
    except (zipfile.BadZipFile, OSError, EOFError, ValueError, RuntimeError) as e:
        raise BackupError(f"Verification failed: the zip cannot be read ({e}).") from None
    except Exception as e:  # zlib.error and similar from damaged data
        raise BackupError(f"Verification failed: damaged zip data ({e}).") from None
    if bad is not None:
        raise BackupError(f"Verification failed: {bad} is damaged inside the zip.")
    if len(infos) != expected_count:
        raise BackupError(f"Verification failed: zip has {len(infos)} files, expected {expected_count}.")
    size = sum(i.file_size for i in infos)
    if size != expected_bytes:
        raise BackupError(f"Verification failed: zip holds {size} bytes, expected {expected_bytes}.")
    if f"{level_name}/level.dat" not in names:
        raise BackupError(f"Verification failed: {level_name}/level.dat is missing from the backup.")


@dataclass
class BackupInfo:
    name: str
    path: Path
    created: datetime
    size_bytes: int
    file_count: int
    trigger: str
    mode: str
    verified: bool
    created_epoch: float = 0.0  # real creation time (UTC seconds); 0 = unknown (older backups)


def write_backup_info(folder: Path, info: dict) -> None:
    path = folder / BACKUP_INFO_NAME
    path.write_text(json.dumps(info, indent=2), encoding="utf-8")
    _fsync_file(path)


def list_backups(backups_dir: Path, zip_name: str) -> list:
    """All finished backups, newest first (in-progress .tmp- folders are ignored)."""
    out = []
    try:
        folders = [p for p in backups_dir.iterdir() if p.is_dir() and TIMESTAMP_RE.match(p.name)]
    except OSError:
        return out
    for folder in folders:
        try:
            created = datetime.strptime(folder.name, TIMESTAMP_FORMAT)
        except ValueError:
            continue  # looks like a timestamp but isn't a real date (e.g. month 13)
        try:
            info = json.loads((folder / BACKUP_INFO_NAME).read_text(encoding="utf-8"))
            if not isinstance(info, dict):
                info = {}
        except (OSError, ValueError):
            info = {}
        try:
            file_count = int(info.get("file_count", 0) or 0)
        except (TypeError, ValueError):
            file_count = 0
        try:
            created_epoch = float(info.get("created_epoch", 0) or 0)
        except (TypeError, ValueError):
            created_epoch = 0.0
        zpath = folder / zip_name
        try:
            zsize = zpath.stat().st_size
        except OSError:
            zsize = -1
        out.append(BackupInfo(
            name=folder.name, path=folder,
            created=created,
            size_bytes=max(zsize, 0), file_count=file_count,
            trigger=str(info.get("trigger", "?")), mode=str(info.get("mode", "?")),
            verified=bool(info.get("verified")) and zsize >= 0, created_epoch=created_epoch))
    # Newest first by the REAL creation time (folder names use local time, which can
    # jump back, e.g. at a daylight-saving change). Old backups without it sort by name.
    out.sort(key=lambda b: (b.created_epoch, b.name), reverse=True)
    return out


def rotate_backups(backups_dir: Path, keep: int, zip_name: str, protect: Optional[str] = None) -> list:
    """Delete the oldest VERIFIED backups beyond `keep`. Returns deleted names.

    SAFETY: only called after a new backup has been verified and renamed.
    Unverified folders and .tmp- folders are never touched here.
    protect = the backup just made: never deleted, even if the PC clock went back
    (e.g. a daylight-saving change) and its name sorts as the oldest.
    """
    verified = [b for b in list_backups(backups_dir, zip_name) if b.verified]
    if protect is not None:
        mine = [b for b in verified if b.name == protect]
        verified = mine + [b for b in verified if b.name != protect]
    deleted = []
    for b in verified[max(keep, 1):]:
        try:
            remove_tree(b.path)
            deleted.append(b.name)
        except OSError as e:
            get_log().warning("Could not delete old backup %s: %s", b.name, e)
    return deleted


def cleanup_stale_tmp(backups_dir: Path) -> list:
    """Remove .tmp- folders left by a crash/power cut (they were never complete)."""
    removed = []
    try:
        stale = [p for p in backups_dir.iterdir() if p.is_dir() and p.name.startswith(TMP_PREFIX)]
        # leftover temporary copies inside finished backups (their zip is already verified)
        for p in backups_dir.iterdir():
            if p.is_dir() and TIMESTAMP_RE.match(p.name) and (p / "snapshot").is_dir():
                try:
                    remove_tree(p / "snapshot")
                except OSError:
                    pass
    except OSError:
        return removed
    for p in sorted(stale):
        try:
            remove_tree(p)
            removed.append(p.name)
        except OSError as e:
            get_log().warning("Could not remove unfinished backup %s: %s", p.name, e)
    return removed


def check_disk_space(needed_src_bytes: int, backups_dir: Path) -> None:
    """Need room for the snapshot copy + the zip (about 2x the server) + 1 GB."""
    probe = Path(backups_dir)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        free = shutil.disk_usage(probe).free
    except OSError as e:
        raise BackupError(f"Cannot check free disk space: {e}") from None
    need = 2 * needed_src_bytes + DISK_MARGIN_BYTES
    if free < need:
        gb = 1 << 30
        raise BackupError(f"Not enough free disk space for a backup: need about {need / gb:.1f} GB, "
                          f"only {free / gb:.1f} GB free.")


class BackupManager:
    """Runs backups safely. Also acts as the 'gate' that ServerController asks
    before starting/stopping ("is a backup copying files right now?")."""

    HOURLY_RETRY_S = 300  # tunable: first retry of a failed hourly backup after 5 min,
                          # then 10, 20, 40 ... min (never longer than backup_interval_min)
    EXTERNAL_CHECK_S = 2.0  # how often an offline copy checks that no server was started

    def __init__(self, cfg: Config, controller, rcon: RconClient, events: EventBus):
        self.cfg = cfg
        self.controller = controller
        self.rcon = rcon
        self.events = events
        self._lock = threading.Lock()            # SAFETY: only one backup at a time
        self._pending = 0                        # threads started but not finished
        self._pending_lock = threading.Lock()
        self.copy_phase = threading.Event()      # set while files are being copied
        # SAFETY: held from save-off to save-on, so commands YOU send (RCON dialog,
        # command timers) wait - e.g. 'save-all' would rewrite world files mid-copy.
        self.user_commands_lock = threading.Lock()
        self._copy_offline = False
        self.saving_off = False                  # True if save-on FAILED (red banner)
        self.progress: Optional[tuple] = None    # (phase, 0..1) while running
        self.last_success: Optional[float] = None   # time.monotonic()
        self.last_error: Optional[str] = None
        self.hourly_failed_at: Optional[float] = None
        self.hourly_failures = 0                 # hourly failures in a row (for the back-off)
        self._abort_reason: Optional[str] = None  # set by request_abort()

    # ----- gate used by ServerController ------------------------------------
    def copy_in_progress(self) -> bool:
        return self.copy_phase.is_set()

    def copy_is_offline(self) -> bool:
        return self.copy_phase.is_set() and self._copy_offline

    def run_user_command(self, fn: Callable, *args):
        """Run fn(*args) (an RCON command from you) only while no copy is running."""
        with self.user_commands_lock:
            self.wait_copy_done(3600)
            return fn(*args)

    def wait_copy_done(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while self.copy_phase.is_set():
            if time.monotonic() > end:
                return False
            time.sleep(0.1)
        return True

    # ----- status ----------------------------------------------------------------
    def is_running(self) -> bool:
        with self._pending_lock:
            return self._pending > 0 or self._lock.locked()

    def next_hourly_due(self) -> Optional[float]:
        """When the next hourly backup is due (time.monotonic()), or None."""
        if self.controller.state is not ServerState.RUNNING or self.controller.running_since is None:
            return None
        base = max(self.last_success or 0.0, self.controller.running_since)
        due = base + self.cfg.backup_interval_min * 60
        if self.hourly_failed_at is not None and self.hourly_failed_at > base:
            # back off: 5, 10, 20, 40 ... minutes, at most one normal interval
            wait = min(self.HOURLY_RETRY_S * 2 ** max(self.hourly_failures - 1, 0),
                       self.cfg.backup_interval_min * 60)
            due = max(due, self.hourly_failed_at + wait)
        return due

    def request_abort(self, reason: str) -> None:
        """Stop the copy of the backup that is running now (if any) at the next file.
        save-on is still sent by the copy's finally-block."""
        self._abort_reason = reason

    # ----- triggers --------------------------------------------------------------
    def hourly_tick(self, now: float) -> None:
        """Called every second by the engine loop."""
        due = self.next_hourly_due()
        if due is not None and now >= due and not self.is_running():
            self.hourly_failed_at = now  # cleared again if the backup succeeds
            self.start_async("hourly")

    def on_server_transition(self, old, new, clean: bool) -> None:
        """Listener: free backup after a CLEAN stop (never after a crash/kill).
        A server that is RUNNING again starts a fresh hourly retry series."""
        if new is ServerState.RUNNING:
            self.hourly_failures = 0
            self.hourly_failed_at = None
        if new is ServerState.STOPPED and clean:
            self.start_async("post-shutdown", wait_for_lock=True)

    def start_async(self, trigger: str, wait_for_lock: bool = False) -> bool:
        """Run a backup in a background thread. False if one is already running."""
        with self._pending_lock:
            if not wait_for_lock and (self._pending > 0 or self._lock.locked()):
                self.events.post("error", "A backup is already running. Wait for it to finish.")
                return False
            self._pending += 1

        def work():
            try:
                self.run_backup(trigger, wait_for_lock=wait_for_lock)
            except BackupError:
                pass  # already reported by run_backup
            finally:
                with self._pending_lock:
                    self._pending -= 1

        # SAFETY: non-daemon thread, so Python waits for it instead of cutting
        # a backup off in the middle when the program exits.
        threading.Thread(target=work, name=f"backup-{trigger}", daemon=False).start()
        return True

    def retry_save_on(self) -> bool:
        """Try 'save-on' again after it failed (the red banner's button)."""
        try:
            self.rcon.command("save-on")
        except RconError as e:
            self.events.post("error", f"save-on failed again: {e}")
            return False
        self.saving_off = False
        self.events.post("saving_off", "World saving is ON again.", on=True)
        return True

    # ----- the backup itself -------------------------------------------------------
    def decide_mode(self) -> str:
        """'online' or 'offline', or raise BackupError if a backup isn't provably safe."""
        state = self.controller.state
        if state in (ServerState.STARTING, ServerState.STOPPING):
            raise BackupError(f"Backup refused: the server is {state.value.lower()}. "
                              "Try again when it is RUNNING or STOPPED.")
        if state is ServerState.RUNNING:
            if not self.rcon.ping():
                raise BackupError("Backup refused: the server is running but RCON does not answer, "
                                  "so the world can't be saved first. Nothing was copied.")
            return "online"
        det, pid = detect_running_server(self.cfg, self.rcon, self.controller.state_file)
        if det is Detect.FOUND:
            where = f" (PID {pid})" if pid else ""
            raise BackupError(f"Backup refused: a server is running from this folder{where} "
                              "that this program is not controlling. Nothing was copied.")
        if det is Detect.UNKNOWN:
            raise BackupError("Backup refused: can't tell whether a server is running "
                              "(a Java process can't be inspected). Nothing was copied.")
        return "offline"

    def _set_progress(self, phase: str, frac: float) -> None:
        self.progress = (phase, frac)
        self.events.post("progress", phase=phase, fraction=frac)

    def run_backup(self, trigger: str, wait_for_lock: bool = False) -> BackupInfo:
        """Make one backup now (blocking). Raises BackupError on any failure."""
        if not self._lock.acquire(blocking=wait_for_lock):
            raise BackupError("A backup is already running.")
        try:
            info = self._run_locked(trigger)
            self.last_error = None
            self.hourly_failures = 0
            if trigger == "hourly":
                self.hourly_failed_at = None
            return info
        except BackupError as e:
            if trigger == "hourly":
                self.hourly_failures += 1
            self.last_error = str(e)
            self.events.post("error", f"Backup ({trigger}) FAILED: {e} Existing backups are untouched.")
            raise
        except Exception as e:
            if trigger == "hourly":
                self.hourly_failures += 1
            get_log().error("Unexpected backup error:\n%s", traceback.format_exc())
            self.last_error = f"Unexpected error: {e}"
            self.events.post("error", f"Backup ({trigger}) FAILED unexpectedly: {e}. See manager.log.")
            raise BackupError(str(e)) from None
        finally:
            self.progress = None
            self.events.post("progress", phase="", fraction=0.0)
            self._lock.release()

    def _run_locked(self, trigger: str) -> BackupInfo:
        cfg = self.cfg
        self._abort_reason = None  # an old abort request never cancels a new backup
        mode = self.decide_mode()
        # Unique folder name (two backups in the same second wait a moment).
        while True:
            stamp = make_timestamp(datetime.now())
            final_dir = cfg.backups_dir / stamp
            tmp_dir = cfg.backups_dir / (TMP_PREFIX + stamp)
            if not final_dir.exists() and not tmp_dir.exists():
                break
            time.sleep(0.5)
        self.events.post("info", f"Backup started ({trigger}, server {'running' if mode == 'online' else 'stopped'}).")
        self._set_progress("preparing", 0.0)
        estimate = sum(size for _, _, size in scan_tree(cfg.server_dir, cfg))
        check_disk_space(estimate, cfg.backups_dir)
        try:
            cfg.backups_dir.mkdir(parents=True, exist_ok=True)
            tmp_dir.mkdir()
        except OSError as e:
            raise BackupError(f"Cannot create the backup folder: {e}") from None
        try:
            snapshot = tmp_dir / "snapshot"
            if mode == "online":
                count, size = self._online_copy(snapshot)
            else:
                count, size = self._offline_copy(snapshot)
            zip_path = tmp_dir / cfg.backup_zip_name
            zip_snapshot(snapshot, zip_path, cfg.zip_level, self._set_progress)
            self._set_progress("verifying", 1.0)
            verify_zip(zip_path, count, size, cfg.level_name)
            write_backup_info(tmp_dir, {
                "created": stamp, "created_epoch": time.time(),
                "trigger": trigger, "mode": mode, "verified": True,
                "file_count": count, "uncompressed_bytes": size,
                "zip_bytes": zip_path.stat().st_size})
            # SAFETY: the rename is the moment the backup becomes "real".
            # Until now it was a .tmp- folder that is never trusted or rotated.
            _rename_with_retry(tmp_dir, final_dir)
        except BaseException:
            try:
                remove_tree(tmp_dir)
            except OSError:
                get_log().warning("Could not remove unfinished backup folder %s", tmp_dir)
            raise
        # The temporary copy is no longer needed. If Windows refuses to delete it
        # (read-only or locked file), the verified zip is kept anyway.
        try:
            remove_tree(final_dir / "snapshot")
        except OSError as e:
            get_log().warning("Could not delete the temporary copy in %s: %s", final_dir, e)
        # SAFETY: old backups are deleted only AFTER the new one is verified.
        deleted = rotate_backups(cfg.backups_dir, cfg.keep_backups, cfg.backup_zip_name, protect=stamp)
        self.last_success = time.monotonic()
        info = next((b for b in list_backups(cfg.backups_dir, cfg.backup_zip_name) if b.name == stamp), None)
        if info is None:  # only if something outside the manager removed it just now
            info = BackupInfo(name=stamp, path=final_dir, created=datetime.now(), size_bytes=0,
                              file_count=count, trigger=trigger, mode=mode, verified=True,
                              created_epoch=time.time())
        msg = f"Backup {stamp} done ({info.size_bytes / (1 << 20):.1f} MB, {count} files, verified)."
        if deleted:
            msg += f" Deleted old: {', '.join(deleted)}."
        self.events.post("info", msg)
        return info

    FILES_LOCK_WAIT_S = 120  # tunable: how long a backup waits for the Mod Manager to finish

    def _take_files_lock(self):
        """SAFETY: hold the shared files lock (SECTION 4) during the copy, so the
        Mod Manager can't install or remove mods while the files are copied."""
        lock = getattr(self.controller, "files_lock", None)
        if lock is None:
            return None
        if not lock.acquire("copying files for a backup", timeout=self.FILES_LOCK_WAIT_S):
            raise BackupError(f"Backup refused: {lock.describe_holder()} is changing the server "
                              "files (for example installing mods). Nothing was copied.")
        return lock

    def _online_copy(self, snapshot: Path) -> tuple:
        """Copy the files of a RUNNING server with world saving paused."""
        ctl = self.controller
        lock = self._take_files_lock()
        try:
            with self.user_commands_lock:
                return self._online_copy_locked(snapshot, ctl)
        finally:
            if lock is not None:
                lock.release()

    def _online_copy_locked(self, snapshot: Path, ctl) -> tuple:
        # SAFETY: copy_phase is set while holding the controller lock, so a
        # stop request can't slip in between (see request_graceful_stop).
        with ctl.lock:
            if ctl.state is not ServerState.RUNNING or ctl.stop_requested:
                raise BackupError("Backup refused: the server is stopping.")
            self._copy_offline = False
            self.copy_phase.set()
        saving_paused = False
        try:
            self._set_progress("saving world", 0.0)
            # SAFETY: assume saving is paused as soon as we SEND save-off, so the
            # finally-block below always tries save-on, even if the reply is lost.
            saving_paused = True
            self.rcon.command("save-off")
            reply = self.rcon.command("save-all flush", timeout=self.cfg.save_flush_timeout_s)
            if "Saved the game" not in reply:
                raise BackupError("Backup aborted: could not confirm the world was saved "
                                  "('save-all flush' did not answer 'Saved the game'). Nothing was copied.")
            files = scan_tree(self.cfg.server_dir, self.cfg)
            return snapshot_copy(
                files, snapshot,
                should_abort=lambda: (ctl.state is not ServerState.RUNNING or ctl.stop_requested
                                      or self._abort_reason is not None),
                progress=self._set_progress)
        except RconError as e:
            raise BackupError(f"Backup aborted: RCON failed ({e}).") from None
        except BackupError:
            if self._abort_reason:
                raise BackupError(f"Backup cancelled: {self._abort_reason}.") from None
            raise
        finally:
            # SAFETY: ALWAYS turn saving back on (try/finally), even if the copy failed.
            if saving_paused:
                self._save_on()
            self.copy_phase.clear()

    def _offline_copy(self, snapshot: Path) -> tuple:
        """Copy the files of a STOPPED server (nothing is writing them)."""
        lock = self._take_files_lock()
        try:
            return self._offline_copy_locked(snapshot)
        finally:
            if lock is not None:
                lock.release()

    def _offline_copy_locked(self, snapshot: Path) -> tuple:
        ctl = self.controller
        with ctl.lock:  # SAFETY: start() checks copy_phase under the same lock
            if ctl.state not in (ServerState.STOPPED, ServerState.FAILED):
                raise BackupError("Backup refused: the server was started meanwhile.")
            self._copy_offline = True
            self.copy_phase.set()
        found: list = []
        last_check = [float("-inf")]

        def should_abort(force: bool = False) -> bool:
            # SAFETY: a server started from OUTSIDE the manager (e.g. a .bat file)
            # would write the files while they are copied. Check every few seconds
            # (looking for a java process in the server folder; no RCON, see
            # detect_running_server), and always once more at the very end.
            if self._abort_reason is not None:
                return True
            if not force and time.monotonic() - last_check[0] < self.EXTERNAL_CHECK_S:
                return False
            det, pid = detect_running_server(self.cfg, self.rcon, self.controller.state_file,
                                             use_rcon=False)
            last_check[0] = time.monotonic()  # measured AFTER the check (it can be slow)
            if det is not Detect.NONE:
                found.append((det, pid))
                return True
            return False

        try:
            files = scan_tree(self.cfg.server_dir, self.cfg)
            result = snapshot_copy(files, snapshot, should_abort=should_abort,
                                   progress=self._set_progress)
            if should_abort(force=True):
                raise BackupError("Backup aborted: the server state changed during the copy.")
            return result
        except BackupError:
            if found:
                det, pid = found[0]
                if det is Detect.UNKNOWN:
                    raise BackupError("Backup cancelled: a Java process appeared during the copy that "
                                      "Windows won't let this program inspect, so it can't be sure the "
                                      "files weren't changing. Nothing was kept.") from None
                where = f" (PID {pid})" if pid else ""
                raise BackupError(f"Backup cancelled: a server was started from this folder during "
                                  f"the copy{where}, so the files were changing. Nothing was kept.") from None
            if self._abort_reason:
                raise BackupError(f"Backup cancelled: {self._abort_reason}.") from None
            raise
        finally:
            self.copy_phase.clear()

    def _save_on(self) -> None:
        try:
            self.rcon.command("save-on")
            if self.saving_off:
                self.saving_off = False
                self.events.post("saving_off", "World saving is ON again.", on=True)
        except RconError as e:
            # Saving only stays off while the server keeps running (save-off
            # is not remembered after a restart), so only warn in that case.
            if self.controller.state is ServerState.RUNNING:
                self.saving_off = True
                self.events.post("saving_off",
                                 "WORLD SAVING IS STILL OFF - type save-on in the server window "
                                 f"(or press Retry save-on). Reason: {e}", on=False)


# =====================================================================
# ===== SECTION 8: SCHEDULER =====
# =====================================================================
# What this does: timers that, after N minutes, either
#     - shut the server down gracefully (+ the free post-shutdown backup),
#     - send one RCON command, or
#     - start the server.
# Rules: shutdown and command timers only while RUNNING, and they are
#        cancelled when the server stops for any reason. At most ONE
#        shutdown timer and max_command_timers command timers.
#        At most ONE start timer. It can be set in any state, it is NOT
#        cancelled when the server stops (so "shut down in 10, start in 15"
#        works as a restart), and it must fire after any shutdown timer.
#        SAFETY: when it fires it waits while the server is still stopping or
#        a backup is copying the stopped server's files, then starts it.
#        If the server is already running it does nothing.
# Safe to change: warning texts in _warning_text(); the warning times are in
#                 config.json (shutdown_warnings_s).

def parse_minutes(text: str) -> int:
    """Turn what you typed into whole minutes (1..1440) or raise ValueError."""
    msg = f"Enter a whole number of minutes from {TIMER_MIN_MINUTES} to {TIMER_MAX_MINUTES}."
    t = text.strip()
    if not re.fullmatch(r"[0-9]+", t):  # ASCII digits only (isdigit() accepts "²")
        raise ValueError(msg)
    n = int(t)
    if not TIMER_MIN_MINUTES <= n <= TIMER_MAX_MINUTES:
        raise ValueError(msg)
    return n


def _fmt_seconds(s: int) -> str:
    if s >= 60 and s % 60 == 0:
        m = s // 60
        return f"{m} minute" + ("" if m == 1 else "s")
    return f"{s} second" + ("" if s == 1 else "s")


@dataclass
class Timer:
    id: int
    action: str                 # "shutdown", "command" or "start"
    command: Optional[str]
    deadline: float             # clock() time when it fires
    pending_warnings: list = field(default_factory=list)  # seconds-left marks still to announce
    waiting: bool = False       # start timer: due, waiting for a stop/backup copy to finish

    def describe(self) -> str:
        if self.action == "shutdown":
            return "Shutdown"
        if self.action == "start":
            return ("Start server (waiting for stop/backup/mod changes to finish)" if self.waiting
                    else "Start server")
        return f"Command: {self.command}"


class Scheduler:
    def __init__(self, cfg: Config, controller, rcon, events: EventBus,
                 run_async: Callable, clock: Callable[[], float] = time.monotonic):
        self.cfg = cfg
        self.controller = controller
        self.rcon = rcon
        self.events = events
        self.run_async = run_async  # runs RCON work in a background thread
        self.clock = clock
        self._lock = threading.Lock()
        self._timers: list = []
        self._next_id = 1

    # ----- queries ----------------------------------------------------------------
    def timers(self) -> list:
        with self._lock:
            return sorted((replace(t, pending_warnings=list(t.pending_warnings)) for t in self._timers),
                          key=lambda t: t.deadline)

    def remaining(self, t: Timer) -> float:
        return max(0.0, t.deadline - self.clock())

    # ----- changes ----------------------------------------------------------------
    def _require_running(self) -> None:
        if self.controller.state is not ServerState.RUNNING:
            raise ManagerError("Timers can only be set while the server is RUNNING.")

    def _warnings_for(self, seconds_left: float) -> list:
        return sorted((w for w in self.cfg.shutdown_warnings_s if w <= seconds_left), reverse=True)

    def _changed(self) -> None:
        self.events.post("timers")

    def add_shutdown(self, minutes: int) -> Timer:
        self._require_running()
        with self._lock:
            if any(t.action == "shutdown" for t in self._timers):
                raise ManagerError("A shutdown timer already exists. Change or cancel it instead.")
            t = Timer(self._next_id, "shutdown", None, self.clock() + minutes * 60,
                      self._warnings_for(minutes * 60))
            self._next_id += 1
            self._timers.append(t)
        self.events.post("info", f"Shutdown scheduled in {minutes} min.")
        self._changed()
        return t

    def add_start(self, minutes: int) -> Timer:
        """Start the server after N minutes. Allowed in any server state."""
        with self._lock:
            if any(t.action == "start" for t in self._timers):
                raise ManagerError("A start timer already exists. Change or cancel it instead.")
            t = Timer(self._next_id, "start", None, self.clock() + minutes * 60)
            self._check_order(t)
            self._next_id += 1
            self._timers.append(t)
        self.events.post("info", f"Server start scheduled in {minutes} min.")
        self._changed()
        return t

    def _check_order(self, changed: Timer) -> None:
        """A start timer must fire after the shutdown timer, or it would find the
        server still running and do nothing. Call with self._lock held."""
        start = changed if changed.action == "start" else next(
            (t for t in self._timers if t.action == "start"), None)
        stop = changed if changed.action == "shutdown" else next(
            (t for t in self._timers if t.action == "shutdown"), None)
        if start is not None and stop is not None and start.deadline <= stop.deadline:
            raise ManagerError("The start timer must be later than the shutdown timer "
                               "(it starts the server again after the shutdown).")

    def add_command(self, minutes: int, command: str) -> Timer:
        self._require_running()
        command = command.strip()
        if not command:
            raise ManagerError("Type a command for the timer.")
        if is_blocked_command(command):
            raise ManagerError(f"'{command.split()[0]}' can't be scheduled. Use Stop or a "
                               "shutdown timer instead (the manager controls stop/save-off/save-on).")
        with self._lock:
            n = sum(1 for t in self._timers if t.action == "command")
            if n >= self.cfg.max_command_timers:
                raise ManagerError(f"At most {self.cfg.max_command_timers} command timers at once.")
            t = Timer(self._next_id, "command", command, self.clock() + minutes * 60)
            self._next_id += 1
            self._timers.append(t)
        self.events.post("info", f"Command '{command}' scheduled in {minutes} min.")
        self._changed()
        return t

    def change(self, timer_id: int, minutes: int) -> None:
        with self._lock:
            t = self._find(timer_id)
            if t.action != "start":
                self._require_running()
            new = replace(t, deadline=self.clock() + minutes * 60, waiting=False)
            self._check_order(new)
            t.deadline, t.waiting = new.deadline, False
            if t.action == "shutdown":
                t.pending_warnings = self._warnings_for(minutes * 60)
            text = t.describe()
        self.events.post("info", f"Timer changed: {text} in {minutes} min.")
        self._changed()

    def cancel(self, timer_id: int) -> None:
        with self._lock:
            t = self._find(timer_id)
            self._timers.remove(t)
        self.events.post("info", f"Timer cancelled: {t.describe()}.")
        self._changed()

    def cancel_all(self, reason: str) -> list:
        with self._lock:
            gone, self._timers = self._timers, []
        if gone:
            names = ", ".join(t.describe() for t in gone)
            self.events.post("info", f"Timers cancelled ({reason}): {names}.")
            self._changed()
        return gone

    def _find(self, timer_id: int) -> Timer:
        for t in self._timers:
            if t.id == timer_id:
                return t
        raise ManagerError("That timer no longer exists.")

    # ----- running (called every second by the engine loop) -------------------------
    def tick(self) -> None:
        now = self.clock()
        warnings, due, now_waiting = [], [], []
        with self._lock:  # decide under the lock, act (RCON) outside it
            for t in list(self._timers):
                left = t.deadline - now
                if left <= 0:
                    if t.action == "start" and self._start_must_wait():
                        if not t.waiting:
                            t.waiting = True
                            now_waiting.append(t)
                        continue
                    self._timers.remove(t)
                    due.append(t)
                    continue
                while t.pending_warnings and left <= t.pending_warnings[0]:
                    warnings.append(t.pending_warnings.pop(0))
        for w in warnings:
            if self.controller.state is ServerState.RUNNING:
                self.run_async(self._say, f"say [Server] Shutting down in {_fmt_seconds(w)}")
        if now_waiting:
            self.events.post("info", "Start timer reached zero: waiting for the server to finish "
                                     "stopping / the backup copy / mod changes to finish before starting.")
        for t in due:
            self._fire(t)
        if due or now_waiting:
            self._changed()

    def _start_must_wait(self) -> bool:
        """SAFETY: don't start while the server is still stopping, while a backup
        copies the stopped server's files, or while the Mod Manager changes mod
        files (start would be refused)."""
        if self.controller.state is ServerState.STOPPING:
            return True
        gate = getattr(self.controller, "gate", None)
        if gate is not None and gate.copy_in_progress() and gate.copy_is_offline():
            return True
        files_busy = getattr(self.controller, "files_busy", None)
        return bool(files_busy is not None
                    and self.controller.state in (ServerState.STOPPED, ServerState.FAILED)
                    and files_busy())

    def _say(self, text: str) -> None:
        try:
            self.rcon.command(text)
        except RconError as e:
            self.events.post("warn", f"Could not send the in-game warning: {e}")

    def _fire(self, t: Timer) -> None:
        if t.action == "start":
            if self.controller.state in (ServerState.STOPPED, ServerState.FAILED):
                self.events.post("info", "Start timer reached zero: starting the server.")
                self.run_async(self.controller.start)
            else:
                self.events.post("info", f"Start timer reached zero: the server is already running "
                                         f"({self.controller.state.value}), nothing to do.")
            return
        if self.controller.state is not ServerState.RUNNING:
            self.events.post("error", f"Timer not run ({t.describe()}): the server is "
                                      f"{self.controller.state.value}, not RUNNING.")
            return
        if t.action == "shutdown":
            self.events.post("info", "Shutdown timer reached zero: stopping the server gracefully.")
            self.run_async(self.controller.request_graceful_stop)
        else:
            self.run_async(self._send, t.command)

    def _send(self, command: str) -> None:
        gate = getattr(self.controller, "gate", None)
        try:
            if gate is not None and hasattr(gate, "run_user_command"):
                reply = gate.run_user_command(self.rcon.command, command)
            else:
                reply = self.rcon.command(command)
        except RconError as e:
            self.events.post("error", f"Timer command '{command}' failed: {e}")
            return
        self.events.post("info", f"Timer command '{command}' sent. Reply: {reply or '(none)'}")

    def on_server_transition(self, old, new, clean: bool) -> None:
        """Listener: when the server stops for any reason, cancel the shutdown and
        command timers. The start timer stays: starting a stopped server is its job."""
        if new in (ServerState.STOPPED, ServerState.FAILED):
            with self._lock:
                gone = [t for t in self._timers if t.action != "start"]
                self._timers = [t for t in self._timers if t.action == "start"]
            if gone:
                names = ", ".join(t.describe() for t in gone)
                self.events.post("info", f"Timers cancelled (server stopped): {names}.")
                self._changed()


# =====================================================================
# ===== SECTION 9: RESOURCE MONITOR =====
# =====================================================================
# What this does: measures CPU and RAM every few seconds for the graphs,
#                 writes a row to usage.csv every few minutes, and warns when
#                 the PC is running out of memory. It never acts on its own.
# Notes:
#   * "Java CPU %": 100% means ALL cores are busy (same as Task Manager).
#   * "Java RAM" is what Windows reports for the java process. It is normally
#     higher than -Xmx, because Java uses memory outside its heap too.
# Safe to change: the alert numbers below; sample/CSV intervals are in config.json.

LOW_RAM_BYTES = 1 << 30          # tunable: warn if less than 1 GB is free...
LOW_RAM_FOR_S = 60               # ...for this many seconds in a row
JAVA_RAM_ALERT_FRACTION = 0.95   # tunable: warn if java uses >95% of the PC's RAM
ALERT_REPEAT_S = 600             # the same warning at most once per 10 minutes
CSV_MAX_BYTES = 5 * 1024 * 1024  # usage.csv is renamed to usage.csv.1 at 5 MB
CSV_HEADER = ["time", "state", "java_cpu_pct", "java_ram_gb", "pc_ram_used_gb",
              "pc_ram_total_gb", "players"]
_PLAYERS_RE = re.compile(r"There are (\d+)")


def parse_player_count(reply: str) -> Optional[int]:
    m = _PLAYERS_RE.search(reply or "")
    return int(m.group(1)) if m else None


@dataclass
class UsageSample:
    t: datetime
    state: str
    java_cpu: Optional[float]   # percent of the whole PC
    java_ram: Optional[int]     # bytes
    pc_ram_used: int            # bytes
    pc_ram_total: int
    pc_ram_avail: int


class ResourceMonitor:
    def __init__(self, cfg: Config, controller, rcon, events: EventBus, csv_path: Path,
                 clock: Callable[[], float] = time.monotonic):
        self.cfg = cfg
        self.controller = controller
        self.rcon = rcon
        self.events = events
        self.csv_path = Path(csv_path)
        self.clock = clock
        self.history: deque = deque(maxlen=max(1, int(1800 / cfg.usage_sample_s)))
        self.latest: Optional[UsageSample] = None
        self._proc = None
        self._last_row: Optional[float] = None
        self._low_since: Optional[float] = None
        self._last_alert: dict = {}

    def _java_numbers(self) -> tuple:
        """(cpu %, ram bytes) of the server process, or (None, None)."""
        pid = self.controller.pid
        if not pid:
            self._proc = None
            return None, None
        try:
            if self._proc is None or self._proc.pid != pid:
                self._proc = psutil.Process(pid)
                self._proc.cpu_percent(None)  # first call only starts the measurement
            cpu = self._proc.cpu_percent(None) / (psutil.cpu_count() or 1)
            ram = self._proc.memory_info().rss
            return round(cpu, 1), ram
        except psutil.Error:
            self._proc = None
            return None, None

    def sample(self) -> UsageSample:
        cpu, ram = self._java_numbers()
        vm = psutil.virtual_memory()
        return UsageSample(datetime.now(), self.controller.state.value, cpu, ram,
                           vm.total - vm.available, vm.total, vm.available)

    def tick(self) -> None:
        """Called every usage_sample_s seconds by the engine loop."""
        now = self.clock()
        s = self.sample()
        self.history.append(s)
        self.latest = s
        if self._last_row is None or now - self._last_row >= self.cfg.usage_csv_min * 60:
            self._last_row = now
            self._write_row(s)
        self._check_alerts(s, now)

    def _write_row(self, s: UsageSample) -> None:
        players = None
        if self.controller.state is ServerState.RUNNING:
            try:
                # never wait on a busy RCON here (e.g. during a long save-all flush)
                players = parse_player_count(self.rcon.command("list", lock_timeout=0.5))
            except RconError:
                players = None
        gb = 1 << 30
        row = [s.t.strftime("%Y-%m-%d %H:%M:%S"), s.state,
               "" if s.java_cpu is None else f"{s.java_cpu:.1f}",
               "" if s.java_ram is None else f"{s.java_ram / gb:.2f}",
               f"{s.pc_ram_used / gb:.2f}", f"{s.pc_ram_total / gb:.2f}",
               "" if players is None else str(players)]
        try:
            if self.csv_path.exists() and self.csv_path.stat().st_size >= CSV_MAX_BYTES:
                os.replace(self.csv_path, self.csv_path.with_name(self.csv_path.name + ".1"))
            new = not self.csv_path.exists()
            with open(self.csv_path, "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(CSV_HEADER)
                w.writerow(row)
        except OSError as e:
            get_log().warning("Could not write %s: %s", self.csv_path, e)

    def _alert(self, key: str, now: float, message: str) -> None:
        last = self._last_alert.get(key)
        if last is None or now - last >= ALERT_REPEAT_S:
            self._last_alert[key] = now
            self.events.post("warn", message)

    def _check_alerts(self, s: UsageSample, now: float) -> None:
        gb = 1 << 30
        if s.java_ram is not None and s.java_ram > JAVA_RAM_ALERT_FRACTION * s.pc_ram_total:
            self._alert("java", now, f"Java is using {s.java_ram / gb:.1f} GB, almost all of the "
                                     f"PC's {s.pc_ram_total / gb:.1f} GB RAM.")
        if s.pc_ram_avail < LOW_RAM_BYTES:
            if self._low_since is None:
                self._low_since = now
            elif now - self._low_since >= LOW_RAM_FOR_S:
                self._alert("low", now, f"The PC is low on RAM: only {s.pc_ram_avail / gb:.2f} GB free "
                                        "for over a minute. Close other programs if the server lags.")
        else:
            self._low_since = None


# =====================================================================
# ===== SECTION 10: ENGINE + GUI =====
# =====================================================================
# What this does:
#   Engine     - builds all the parts above, runs the 1-second background
#                loop (process watch, timers, hourly backups, CPU/RAM) and
#                runs slow actions (stop, RCON commands) in worker threads.
#   ManagerApp - the window. It only READS engine status and posts actions.
#
# SAFETY: no engine thread ever touches a widget. Threads talk to the window
# only through the EventBus (SECTION 4); the window reads it every 200 ms.
#
# Safe to change: colours, fonts, sizes, texts in this section.

try:
    import tkinter as tk
    from tkinter import ttk, messagebox
except ImportError:  # pragma: no cover - Python installed without tcl/tk
    tk = ttk = messagebox = None  # type: ignore[assignment]


@dataclass
class StatusSnapshot:
    state: str
    pid: Optional[int]
    uptime_s: Optional[float]
    rcon_ok: Optional[bool]
    backup_running: bool
    backup_progress: Optional[tuple]
    last_backup: Optional[BackupInfo]
    last_backup_error: Optional[str]
    next_hourly_in_s: Optional[float]
    timers: list            # [(id, description, seconds_left)]
    saving_off: bool
    usage: Optional[UsageSample]
    history: list


class Engine:
    LOOP_INTERVAL_S = 1.0

    def __init__(self, cfg: Config, events: EventBus, rcon=None, controller=None):
        self.cfg = cfg
        self.events = events
        self.rcon = rcon or RconClient(cfg.rcon_host, cfg.rcon_port, cfg.rcon_password, cfg.rcon_timeout_s)
        self.controller = controller or ServerController(cfg, self.rcon, events)
        self.backup = BackupManager(cfg, self.controller, self.rcon, events)
        self.controller.gate = self.backup
        self.scheduler = Scheduler(cfg, self.controller, self.rcon, events, run_async=self.run_async)
        self.monitor = ResourceMonitor(cfg, self.controller, self.rcon, events,
                                       cfg.manager_dir / USAGE_CSV_NAME)
        self.controller.add_listener(self.backup.on_server_transition)
        self.controller.add_listener(self.scheduler.on_server_transition)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_loop_error: dict = {}
        self._clock = time.monotonic
        self._bk_cache: Optional[list] = None   # backups folder listing (see backups())
        self._bk_at = 0.0
        self._bk_running = False

    # ----- background loop -----------------------------------------------------
    def start_loop(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="engine-loop", daemon=True)
        self._thread.start()

    def stop_loop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        last_sample = 0.0
        while not self._stop.wait(self.LOOP_INTERVAL_S):
            now = time.monotonic()
            self._safe("server monitor", self.controller.poll)
            self._safe("timers", self.scheduler.tick)
            self._safe("hourly backup", lambda: self.backup.hourly_tick(now))
            if now - last_sample >= self.cfg.usage_sample_s:
                last_sample = now
                self._safe("CPU/RAM monitor", self.monitor.tick)

    def _safe(self, label: str, fn: Callable) -> None:
        """Run one loop job; an error is logged/reported but never stops the loop."""
        try:
            fn()
        except Exception as e:
            get_log().error("Error in %s:\n%s", label, traceback.format_exc())
            last = self._last_loop_error.get(label, 0.0)
            if time.monotonic() - last > 60:  # don't flood the window
                self._last_loop_error[label] = time.monotonic()
                self.events.post("error", f"Internal error in {label}: {e}. See manager.log.")

    # ----- worker threads ----------------------------------------------------------
    def run_async(self, fn: Callable, *args, label: str = "") -> None:
        """Run fn(*args) in a worker thread; errors become messages in the window."""
        name = label or getattr(fn, "__name__", "task")

        def work():
            try:
                fn(*args)
            except ManagerError as e:
                self.events.post("error", str(e))
            except Exception as e:
                get_log().error("Unexpected error in %s:\n%s", name, traceback.format_exc())
                self.events.post("error", f"Unexpected error in {name}: {e}. See manager.log.")

        threading.Thread(target=work, name=f"worker-{name}", daemon=True).start()

    # ----- actions used by the window ----------------------------------------------
    def send_user_command(self, cmd: str) -> str:
        cmd = cmd.strip()
        if not cmd:
            raise ManagerError("Type a command first.")
        if is_blocked_command(cmd):
            raise ManagerError(f"'{cmd.lstrip('/').split()[0]}' is reserved for the manager. "
                               "Use the Stop button or a shutdown timer instead.")
        if self.controller.state is not ServerState.RUNNING:
            raise ManagerError("The server is not RUNNING.")
        return self.backup.run_user_command(self.rcon.command, cmd)

    def emergency_save_on(self) -> None:
        """Windows is logging off / shutting down: make sure saving is not left off."""
        if self.backup.saving_off or self.backup.copy_phase.is_set():
            # SAFETY: if the logoff is cancelled, the copy must not go on with
            # saving switched back on (the copy would no longer be consistent).
            self.backup.request_abort("Windows is logging off or shutting down")
            try:
                # never wait long here: Windows gives only a few seconds
                self.rcon.command("save-on", timeout=2, lock_timeout=1.0)
                get_log().warning("Session ending: sent save-on.")
            except RconError as e:
                get_log().error("Session ending: save-on failed: %s", e)

    BACKUPS_LIST_EVERY_S = 10.0  # Safe to change: how often the backups folder is re-read

    def backups(self, fresh: bool = False) -> list:
        """The finished backups, newest first. The folder is read at most every
        BACKUPS_LIST_EVERY_S seconds (it may be on a slow/network drive), and at
        once when a backup starts or ends."""
        now, running = self._clock(), self.backup.is_running()
        if (fresh or self._bk_cache is None or now - self._bk_at >= self.BACKUPS_LIST_EVERY_S
                or running != self._bk_running):
            self._bk_cache = list_backups(self.cfg.backups_dir, self.cfg.backup_zip_name)
            self._bk_at, self._bk_running = now, running
        return self._bk_cache

    def status(self) -> StatusSnapshot:
        ctl, bk = self.controller, self.backup
        due = bk.next_hourly_due()
        backups = self.backups()
        sched = self.scheduler
        return StatusSnapshot(
            state=ctl.state.value, pid=ctl.pid, uptime_s=ctl.uptime_s(),
            rcon_ok=getattr(self.rcon, "last_ok", None),
            backup_running=bk.is_running(), backup_progress=bk.progress,
            last_backup=backups[0] if backups else None, last_backup_error=bk.last_error,
            next_hourly_in_s=None if due is None else max(0.0, due - time.monotonic()),
            timers=[(t.id, t.describe(), sched.remaining(t)) for t in sched.timers()],
            saving_off=bk.saving_off, usage=self.monitor.latest,
            history=list(self.monitor.history))


# ----- small helpers for the window ------------------------------------------------
def parse_xmx_gb(args: list) -> Optional[float]:
    """-Xmx7G -> 7.0, -Xmx7168M -> 7.0 (used for the dashed line on the RAM graph)."""
    for a in args:
        m = re.fullmatch(r"-Xmx(\d+)([kKmMgG]?)", a)
        if m:
            n, unit = int(m.group(1)), m.group(2).lower()
            return {"g": n, "m": n / 1024, "k": n / 1024 / 1024}.get(unit, n / (1 << 30))
    return None


def fmt_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "--:--:--"
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def draw_graph(canvas, values: list, y_max: float, ref: Optional[float], color: str) -> None:
    """Draw a simple line graph. None values leave gaps. ref = dashed line."""
    canvas.delete("all")
    w = int(canvas.cget("width"))
    h = int(canvas.cget("height"))
    pad = 4
    canvas.create_rectangle(1, 1, w - 1, h - 1, outline=THEME["border"])
    for frac in (0.25, 0.5, 0.75):
        y = h - pad - frac * (h - 2 * pad)
        canvas.create_line(pad, y, w - pad, y, fill=THEME["graph_grid"])
    y_max = y_max if y_max and y_max > 0 else 1.0

    def ypos(v: float) -> float:
        v = min(max(v, 0.0), y_max)
        return h - pad - (v / y_max) * (h - 2 * pad)

    if ref is not None:
        canvas.create_line(pad, ypos(ref), w - pad, ypos(ref), fill=THEME["graph_ref"], dash=(4, 3))
    n = len(values)
    if n == 0:
        return
    step = (w - 2 * pad) / max(n - 1, 1)
    segment: list = []
    for i, v in enumerate(values):
        if v is None:
            if len(segment) >= 4:
                canvas.create_line(*segment, fill=color, width=2)
            segment = []
            continue
        segment += [pad + i * step, ypos(v)]
    if len(segment) >= 4:
        canvas.create_line(*segment, fill=color, width=2)
    elif len(segment) == 2:
        x, y = segment
        canvas.create_oval(x - 2, y - 2, x + 2, y + 2, fill=color, outline=color)


# ----- colours (dark theme) ----------------------------------------------------------
# Safe to change: every colour of the window is here. Use "#rrggbb" values.
THEME = {
    "bg":         "#1e1f22",   # window background
    "panel":      "#2b2d31",   # boxes around Status / Usage / Messages
    "fg":         "#e6e6e6",   # normal text
    "fg_dim":     "#9a9ca3",   # disabled text, box titles
    "field":      "#16171a",   # text boxes, lists, message area
    "button":     "#3a3d44",   # buttons
    "button_hot": "#4a4e57",   # button under the mouse
    "select":     "#3d5a80",   # selected list row / text
    "border":     "#44474f",   # lines around boxes
    "accent":     "#4f8ff7",   # progress bar, CPU line
    "graph_bg":   "#16171a",   # graph background
    "graph_grid": "#2c2e33",   # graph helper lines
    "graph_ref":  "#8a8d94",   # dashed -Xmx line
    "ram_line":   "#4cc46a",   # Java RAM line
    "warn":       "#f0b54a",   # warning messages
    "error":      "#ff6b6b",   # error messages
    "banner":     "#b3261e",   # red "saving is off" banner
}

STATE_COLORS = {"RUNNING": "#4cc46a", "STARTING": "#f0a030", "STOPPING": "#f0a030",
                "STOPPED": "#8a8d94", "FAILED": "#ff5c5c"}


def dark_title_bar(window) -> None:
    """Windows 10/11: ask Windows to draw this window's title bar dark too.
    Best effort - older Windows simply keeps the light title bar."""
    if not IS_WINDOWS:
        return
    try:
        import ctypes
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        on = ctypes.c_int(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (new id, then old id)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(on),
                                                          ctypes.sizeof(on)) == 0:
                break
    except Exception:
        pass


def apply_dark_theme(root) -> None:
    """Colour every ttk widget (buttons, labels, lists...) with THEME."""
    t = THEME
    style = ttk.Style(root)
    style.theme_use("clam")  # the built-in theme that accepts custom colours
    root.configure(bg=t["bg"])
    style.configure(".", background=t["bg"], foreground=t["fg"], fieldbackground=t["field"],
                    bordercolor=t["border"], lightcolor=t["panel"], darkcolor=t["panel"],
                    troughcolor=t["field"], selectbackground=t["select"],
                    selectforeground=t["fg"], insertcolor=t["fg"], focuscolor=t["accent"])
    style.map(".", foreground=[("disabled", t["fg_dim"])])
    style.configure("TFrame", background=t["bg"])
    style.configure("TLabel", background=t["bg"], foreground=t["fg"])
    style.configure("TLabelframe", background=t["bg"], bordercolor=t["border"])
    style.configure("TLabelframe.Label", background=t["bg"], foreground=t["fg_dim"])
    style.configure("TButton", background=t["button"], foreground=t["fg"],
                    bordercolor=t["border"], padding=(8, 4))
    style.map("TButton", background=[("disabled", t["panel"]), ("pressed", t["select"]),
                                     ("active", t["button_hot"])],
              foreground=[("disabled", t["fg_dim"])])
    style.configure("TEntry", fieldbackground=t["field"], foreground=t["fg"], insertcolor=t["fg"])
    style.map("TEntry", fieldbackground=[("disabled", t["panel"])])
    style.configure("TRadiobutton", background=t["bg"], foreground=t["fg"], indicatorbackground=t["field"])
    style.map("TRadiobutton", background=[("active", t["bg"])],
              indicatorbackground=[("selected", t["accent"])])
    style.configure("TCheckbutton", background=t["bg"], foreground=t["fg"])
    style.configure("Treeview", background=t["field"], fieldbackground=t["field"], foreground=t["fg"],
                    bordercolor=t["border"])
    style.map("Treeview", background=[("selected", t["select"])], foreground=[("selected", t["fg"])])
    style.configure("Treeview.Heading", background=t["button"], foreground=t["fg"], bordercolor=t["border"])
    style.map("Treeview.Heading", background=[("active", t["button_hot"])])
    style.configure("TProgressbar", background=t["accent"], troughcolor=t["field"], bordercolor=t["border"])
    style.configure("TScrollbar", background=t["button"], troughcolor=t["field"],
                    arrowcolor=t["fg"], bordercolor=t["border"])
    style.map("TScrollbar", background=[("active", t["button_hot"])])
    style.configure("TSeparator", background=t["border"])
    style.configure("TCombobox", fieldbackground=t["field"], foreground=t["fg"], background=t["button"],
                    arrowcolor=t["fg"], bordercolor=t["border"])
    style.map("TCombobox", fieldbackground=[("readonly", t["field"])],
              background=[("active", t["button_hot"])])
    # the list that drops down from a Combobox is a plain tk Listbox
    root.option_add("*TCombobox*Listbox.background", t["field"])
    root.option_add("*TCombobox*Listbox.foreground", t["fg"])
    root.option_add("*TCombobox*Listbox.selectBackground", t["select"])
    root.option_add("*TCombobox*Listbox.selectForeground", t["fg"])


def style_text(widget) -> None:
    """Dark colours for plain tk.Text boxes (ttk styles don't reach them)."""
    t = THEME
    widget.configure(bg=t["field"], fg=t["fg"], insertbackground=t["fg"], selectbackground=t["select"],
                     selectforeground=t["fg"], highlightthickness=1, highlightbackground=t["border"],
                     highlightcolor=t["accent"], relief="flat", borderwidth=0)


if tk is not None:

    class _Dialog(tk.Toplevel):
        """Base for the small windows. Never blocks the main window."""

        def __init__(self, app, title: str):
            super().__init__(app)
            self.app = app
            self.engine = app.engine
            self.title(title)
            self.configure(bg=THEME["bg"])
            self.transient(app)
            self.resizable(False, False)
            self.message_var = tk.StringVar()
            self.body = ttk.Frame(self, padding=12)
            self.body.pack(fill="both", expand=True)
            self.protocol("WM_DELETE_WINDOW", self.destroy)
            dark_title_bar(self)

        def _message_label(self, row: int, columnspan: int = 3):
            ttk.Label(self.body, textvariable=self.message_var, foreground=THEME["error"],
                      wraplength=420).grid(row=row, column=0, columnspan=columnspan, sticky="w", pady=(8, 0))

    class StopDialog(_Dialog):
        def __init__(self, app):
            super().__init__(app, "Stop server")
            b = self.body
            running = self.engine.controller.state is ServerState.RUNNING
            ttk.Label(b, text="Graceful stop sends 'stop' through RCON. The server saves the world and "
                              "closes. A backup is made automatically afterwards.",
                      wraplength=420).grid(row=0, column=0, columnspan=3, sticky="w")
            self.graceful_btn = ttk.Button(b, text="Graceful stop (recommended)", command=self.on_graceful)
            self.graceful_btn.grid(row=1, column=0, columnspan=3, sticky="we", pady=8)
            if not running:
                self.graceful_btn.state(["disabled"])
            ttk.Separator(b).grid(row=2, column=0, columnspan=3, sticky="we", pady=8)
            ttk.Label(b, text="FORCE KILL ends the server process immediately. Progress since the last "
                              "save can be LOST. Only use it if the server is frozen.\n"
                              "Type KILL to confirm:", foreground=THEME["error"],
                      wraplength=420).grid(row=3, column=0, columnspan=3, sticky="w")
            self.kill_var = tk.StringVar()
            ttk.Entry(b, textvariable=self.kill_var, width=10).grid(row=4, column=0, sticky="w", pady=4)
            ttk.Button(b, text="Force kill", command=self.on_force_kill).grid(row=4, column=1, sticky="w")
            ttk.Button(b, text="Close", command=self.destroy).grid(row=4, column=2, sticky="e")
            self._message_label(5)

        def on_graceful(self) -> None:
            self.engine.run_async(self.engine.controller.request_graceful_stop, label="stop")
            self.destroy()

        def on_force_kill(self) -> None:
            if self.kill_var.get() != "KILL":
                self.message_var.set("Not killed. Type KILL (capital letters) to confirm.")
                return
            self.engine.run_async(self.engine.controller.force_kill, "KILL", label="force kill")
            self.destroy()

    class TimersDialog(_Dialog):
        def __init__(self, app):
            super().__init__(app, "Timers")
            b = self.body
            self.tree = ttk.Treeview(b, columns=("what", "left"), show="headings", height=6)
            self.tree.heading("what", text="Timer")
            self.tree.heading("left", text="Time left")
            self.tree.column("what", width=300)
            self.tree.column("left", width=90, anchor="center")
            self.tree.grid(row=0, column=0, columnspan=4, sticky="we")
            sel = ttk.Frame(b)
            sel.grid(row=1, column=0, columnspan=4, sticky="we", pady=6)
            ttk.Label(sel, text="Selected timer - new minutes:").pack(side="left")
            self.change_var = tk.StringVar()
            ttk.Entry(sel, textvariable=self.change_var, width=6).pack(side="left", padx=4)
            ttk.Button(sel, text="Change", command=self.on_change).pack(side="left")
            ttk.Button(sel, text="Cancel timer", command=self.on_cancel).pack(side="left", padx=4)
            ttk.Separator(b).grid(row=2, column=0, columnspan=4, sticky="we", pady=6)
            ttk.Label(b, text="Add a timer:").grid(row=3, column=0, sticky="w")
            self.action_var = tk.StringVar(value="shutdown")
            ttk.Radiobutton(b, text="Shut down server", value="shutdown",
                            variable=self.action_var).grid(row=4, column=0, sticky="w")
            ttk.Radiobutton(b, text="Send command:", value="command",
                            variable=self.action_var).grid(row=5, column=0, sticky="w")
            self.command_var = tk.StringVar()
            ttk.Entry(b, textvariable=self.command_var, width=32).grid(row=5, column=1, columnspan=3, sticky="we")
            ttk.Radiobutton(b, text="Start server", value="start",
                            variable=self.action_var).grid(row=6, column=0, sticky="w")
            ttk.Label(b, text="After (minutes):").grid(row=7, column=0, sticky="w", pady=4)
            self.minutes_var = tk.StringVar(value="30")
            ttk.Entry(b, textvariable=self.minutes_var, width=8).grid(row=7, column=1, sticky="w")
            self.add_btn = ttk.Button(b, text="Add timer", command=self.on_add)
            self.add_btn.grid(row=7, column=3, sticky="e")
            self._message_label(8, 4)
            self.reload()

        def reload(self) -> None:
            if not self.winfo_exists():
                return
            sched = self.engine.scheduler
            selected = self.tree.selection()
            self.tree.delete(*self.tree.get_children())
            for t in sched.timers():
                self.tree.insert("", "end", iid=str(t.id),
                                 values=(t.describe(), fmt_duration(sched.remaining(t))))
            for iid in selected:
                if self.tree.exists(iid):
                    self.tree.selection_add(iid)
            # Start timers can be added in any state, so the button stays enabled;
            # the scheduler explains when a shutdown/command timer needs RUNNING.
            self.after(1000, self.reload)

        def _selected_id(self) -> Optional[int]:
            sel = self.tree.selection()
            return int(sel[0]) if sel else None

        def on_add(self) -> None:
            try:
                minutes = parse_minutes(self.minutes_var.get())
            except ValueError as e:
                self.message_var.set(str(e))
                return
            sched = self.engine.scheduler
            try:
                if self.action_var.get() == "shutdown":
                    if not self.app._confirm("Confirm", f"Shut down the server in {minutes} min?"):
                        return
                    sched.add_shutdown(minutes)
                elif self.action_var.get() == "start":
                    if not self.app._confirm("Confirm", f"Start the server in {minutes} min?"):
                        return
                    sched.add_start(minutes)
                else:
                    cmd = self.command_var.get()
                    if not cmd.strip():
                        self.message_var.set("Type a command for the timer.")
                        return
                    if not self.app._confirm("Confirm", f"Send '{cmd.strip()}' in {minutes} min?"):
                        return
                    sched.add_command(minutes, cmd)
            except ManagerError as e:
                self.message_var.set(str(e))
                return
            self.message_var.set("")

        def on_change(self) -> None:
            tid = self._selected_id()
            if tid is None:
                self.message_var.set("Select a timer in the list first.")
                return
            try:
                self.engine.scheduler.change(tid, parse_minutes(self.change_var.get()))
                self.message_var.set("")
            except (ValueError, ManagerError) as e:
                self.message_var.set(str(e))

        def on_cancel(self) -> None:
            tid = self._selected_id()
            if tid is None:
                self.message_var.set("Select a timer in the list first.")
                return
            try:
                self.engine.scheduler.cancel(tid)
                self.message_var.set("")
            except ManagerError as e:
                self.message_var.set(str(e))

    class BackupsDialog(_Dialog):
        COLS = ("name", "size", "files", "trigger", "mode", "verified")

        def __init__(self, app):
            super().__init__(app, "Backups")
            self._first_load = True
            b = self.body
            self.tree = ttk.Treeview(b, columns=self.COLS, show="headings", height=7)
            for col, text, width in zip(self.COLS, ("Backup", "Size", "Files", "Trigger", "Mode", "Verified"),
                                        (160, 80, 60, 100, 70, 70)):
                self.tree.heading(col, text=text)
                self.tree.column(col, width=width, anchor="w" if col == "name" else "center")
            self.tree.grid(row=0, column=0, columnspan=3, sticky="we")
            self.status_var = tk.StringVar()
            ttk.Label(b, textvariable=self.status_var, wraplength=560).grid(row=1, column=0, columnspan=3,
                                                                           sticky="w", pady=6)
            ttk.Label(b, text=f"Folder: {self.engine.cfg.backups_dir}").grid(row=2, column=0, sticky="w")
            if IS_WINDOWS:
                ttk.Button(b, text="Open folder", command=self.open_folder).grid(row=2, column=1, sticky="e")
            ttk.Button(b, text="Close", command=self.destroy).grid(row=2, column=2, sticky="e")
            self.reload()

        def open_folder(self) -> None:
            try:
                os.startfile(str(self.engine.cfg.backups_dir))  # type: ignore[attr-defined]
            except OSError as e:
                self.status_var.set(f"Can't open folder: {e}")

        def reload(self) -> None:
            if not self.winfo_exists():
                return
            self.tree.delete(*self.tree.get_children())
            backups = self.engine.backups(fresh=self._first_load)  # fresh when the window opens
            self._first_load = False
            for bi in backups:
                self.tree.insert("", "end", values=(
                    bi.name, f"{bi.size_bytes / (1 << 20):.1f} MB", bi.file_count, bi.trigger,
                    bi.mode, "yes" if bi.verified else "NO"))
            bk = self.engine.backup
            if bk.progress:
                phase, frac = bk.progress
                text = f"Backup running: {phase} {frac * 100:.0f}%"
            elif bk.is_running():
                text = "Backup running..."
            elif bk.last_error:
                text = f"Last backup FAILED: {bk.last_error}"
            else:
                text = "No backup running."
            self.status_var.set(text)
            self.after(1000, self.reload)

    class RconDialog(_Dialog):
        def __init__(self, app):
            super().__init__(app, "RCON command")
            b = self.body
            ttk.Label(b, text="Command (without /):").grid(row=0, column=0, sticky="w")
            self.cmd_var = tk.StringVar()
            entry = ttk.Entry(b, textvariable=self.cmd_var, width=44)
            entry.grid(row=0, column=1, sticky="we", padx=4)
            entry.bind("<Return>", lambda e: self.on_send())
            entry.focus_set()
            ttk.Button(b, text="Send", command=self.on_send).grid(row=0, column=2)
            self.output = tk.Text(b, width=70, height=12, state="disabled", wrap="word")
            style_text(self.output)
            self.output.grid(row=1, column=0, columnspan=3, pady=6)
            self._result: Optional[tuple] = None  # written by the worker thread, read here
            self._waiting = False

        def on_send(self) -> None:
            if self._waiting:
                return
            cmd = self.cmd_var.get()
            self._waiting = True

            def work():
                try:
                    self._result = (cmd, self.engine.send_user_command(cmd), False)
                except ManagerError as e:
                    self._result = (cmd, str(e), True)

            threading.Thread(target=work, daemon=True).start()
            self.after(100, self._poll_loop)

        def poll_result(self) -> bool:
            """Show the reply if the worker finished. Returns True when shown."""
            res, self._result = self._result, None
            if res is None:
                return False
            cmd, text, failed = res
            self._waiting = False
            self.output.configure(state="normal")
            self.output.insert("end", f"> {cmd}\n{'ERROR: ' if failed else ''}{text or '(no reply)'}\n\n")
            self.output.see("end")
            self.output.configure(state="disabled")
            if not failed:
                self.cmd_var.set("")
            return True

        def _poll_loop(self) -> None:
            if self.winfo_exists() and not self.poll_result() and self._waiting:
                self.after(100, self._poll_loop)

    class ManagerApp(tk.Tk):
        REFRESH_MS = 200
        MAX_MESSAGE_LINES = 500

        def __init__(self, engine: Engine):
            super().__init__()
            self.engine = engine
            self.closed = False
            self._closing = False
            self._last_full = 0.0
            self._dialogs: dict = {}
            self.xmx_gb = parse_xmx_gb(engine.cfg.java_args)
            self.title(window_title(engine.cfg))
            self.minsize(720, 600)
            apply_dark_theme(self)
            self._build()
            dark_title_bar(self)
            self.protocol("WM_DELETE_WINDOW", self.on_close)
            # Windows logoff/shutdown: Tk calls WM_SAVE_YOURSELF.
            self.protocol("WM_SAVE_YOURSELF", engine.emergency_save_on)
            for key, action in (("1", self.on_start), ("2", self.open_stop_dialog),
                                ("3", self.open_timers_dialog), ("4", self.on_backup),
                                ("5", self.open_backups_dialog), ("6", self.on_close),
                                ("7", self.open_rcon_dialog)):
                self.bind(f"<Key-{key}>", lambda e, a=action, k=key: self._on_key(k, a))
            self.refresh(full=True)
            self.after(self.REFRESH_MS, self._tick)

        # ----- layout ------------------------------------------------------------------
        def _build(self) -> None:
            root = ttk.Frame(self, padding=10)
            root.pack(fill="both", expand=True)
            root.columnconfigure(0, weight=1)
            # Red banner, shown only while world saving is OFF after a failed save-on.
            self.banner = tk.Frame(root, bg=THEME["banner"])
            tk.Label(self.banner, bg=THEME["banner"], fg="white", font=("Segoe UI", 10, "bold"),
                     text="WORLD SAVING IS STILL OFF - type save-on in the server window").pack(
                side="left", padx=8, pady=6)
            ttk.Button(self.banner, text="Retry save-on",
                      command=lambda: self.engine.run_async(self.engine.backup.retry_save_on,
                                                            label="save-on")).pack(side="right", padx=8)
            self._banner_row = 0
            # Status lines
            st = ttk.LabelFrame(root, text="Status", padding=8)
            st.grid(row=1, column=0, sticky="we")
            st.columnconfigure(1, weight=1)
            self.vars = {k: tk.StringVar() for k in ("server", "rcon", "backup", "timers")}
            self.dot = tk.Canvas(st, width=14, height=14, highlightthickness=0, bg=THEME["bg"])
            self.dot.grid(row=0, column=0, sticky="w")
            ttk.Label(st, textvariable=self.vars["server"], font=("Segoe UI", 11, "bold")).grid(
                row=0, column=1, sticky="w")
            for i, key in enumerate(("rcon", "backup", "timers"), start=1):
                ttk.Label(st, textvariable=self.vars[key]).grid(row=i, column=1, sticky="w")
            self.progress = ttk.Progressbar(st, length=300, maximum=100)
            self.progress_row = 4
            # Buttons
            bf = ttk.Frame(root, padding=(0, 8))
            bf.grid(row=2, column=0, sticky="we")
            specs = [("start", "1  Start", self.on_start), ("stop", "2  Stop...", self.open_stop_dialog),
                     ("timers", "3  Timers...", self.open_timers_dialog),
                     ("backup", "4  Backup now", self.on_backup),
                     ("backups", "5  Backups...", self.open_backups_dialog),
                     ("rcon", "7  RCON command...", self.open_rcon_dialog),
                     ("exit", "6  Exit", self.on_close)]
            self.buttons = {}
            for i, (key, text, cmd) in enumerate(specs):
                btn = ttk.Button(bf, text=text, command=cmd)
                btn.grid(row=0, column=i, padx=2, sticky="we")
                bf.columnconfigure(i, weight=1)
                self.buttons[key] = btn
            # Usage graphs
            uf = ttk.LabelFrame(root, text="Usage (last 30 min)", padding=8)
            uf.grid(row=3, column=0, sticky="we")
            self.usage_var = tk.StringVar(value="Java CPU -   Java RAM -   PC RAM -")
            ttk.Label(uf, textvariable=self.usage_var).grid(row=0, column=0, columnspan=2, sticky="w")
            ttk.Label(uf, text="Java CPU % (all cores = 100%)").grid(row=1, column=0, sticky="w")
            ttk.Label(uf, text="RAM GB (green = Java, dashed = -Xmx)").grid(row=1, column=1, sticky="w")
            self.cpu_canvas = tk.Canvas(uf, width=330, height=110, bg=THEME["graph_bg"], highlightthickness=0)
            self.ram_canvas = tk.Canvas(uf, width=330, height=110, bg=THEME["graph_bg"], highlightthickness=0)
            self.cpu_canvas.grid(row=2, column=0, padx=(0, 8))
            self.ram_canvas.grid(row=2, column=1)
            # Messages
            mf = ttk.LabelFrame(root, text="Messages", padding=4)
            mf.grid(row=4, column=0, sticky="nsew", pady=(8, 0))
            root.rowconfigure(4, weight=1)
            mf.columnconfigure(0, weight=1)
            mf.rowconfigure(0, weight=1)
            self.messages = tk.Text(mf, height=10, wrap="word", state="disabled")
            style_text(self.messages)
            sb = ttk.Scrollbar(mf, command=self.messages.yview)
            self.messages.configure(yscrollcommand=sb.set)
            self.messages.grid(row=0, column=0, sticky="nsew")
            sb.grid(row=0, column=1, sticky="ns")
            self.messages.tag_configure("warn", foreground=THEME["warn"])
            self.messages.tag_configure("error", foreground=THEME["error"])
            self.messages.tag_configure("saving_off", foreground=THEME["error"])
            self.status_frame = st
            self.root_frame = root

        # ----- periodic refresh --------------------------------------------------------
        def _tick(self) -> None:
            if self.closed:
                return
            try:
                self.refresh()
            except Exception:
                get_log().error("Window refresh failed:\n%s", traceback.format_exc())
            if not self.closed:
                self.after(self.REFRESH_MS, self._tick)

        def refresh(self, full: bool = False) -> None:
            for ev in self.engine.events.drain():
                if ev.message:
                    self._add_message(ev)
            if self._closing:
                self._try_finish_close()
                return
            now = time.monotonic()
            if full or now - self._last_full >= 1.0:
                self._last_full = now
                self._update_status(self.engine.status())

        def _add_message(self, ev: Event) -> None:
            self.messages.configure(state="normal")
            tag = ev.kind if ev.kind in ("warn", "error", "saving_off") else ""
            self.messages.insert("end", f"{ev.time:%H:%M:%S}  {ev.message}\n", tag)
            lines = int(self.messages.index("end-1c").split(".")[0])
            if lines > self.MAX_MESSAGE_LINES:
                self.messages.delete("1.0", f"{lines - self.MAX_MESSAGE_LINES}.0")
            self.messages.see("end")
            self.messages.configure(state="disabled")

        def _update_status(self, s: StatusSnapshot) -> None:
            gb = 1 << 30
            # banner
            if s.saving_off and not self.banner.winfo_manager():
                self.banner.grid(row=0, column=0, sticky="we", pady=(0, 8))
            elif not s.saving_off and self.banner.winfo_manager():
                self.banner.grid_remove()
            # server line + dot
            self.dot.delete("all")
            self.dot.create_oval(2, 2, 12, 12, fill=STATE_COLORS.get(s.state, THEME["fg_dim"]), outline="")
            text = f"Server: {s.state}"
            if s.pid:
                text += f"    PID {s.pid}    up {fmt_duration(s.uptime_s)}"
            self.vars["server"].set(text)
            rc = {True: "OK", False: "not answering", None: "-"}[s.rcon_ok]
            if getattr(self.engine.rcon, "auth_failed", False):
                rc = "PASSWORD REJECTED (check rcon.password in server.properties)"
            self.vars["rcon"].set(f"RCON: {rc} ({self.engine.cfg.rcon_host}:{self.engine.cfg.rcon_port})")
            # backup line + progress bar
            parts = []
            if s.backup_running:
                if s.backup_progress:
                    phase, frac = s.backup_progress
                    parts.append(f"running: {phase} {frac * 100:.0f}%")
                else:
                    parts.append("running...")
            else:
                parts.append("idle")
            if s.last_backup:
                parts.append(f"last {s.last_backup.created:%Y-%m-%d %H:%M} "
                             f"{'OK' if s.last_backup.verified else 'NOT verified'}")
            if s.last_backup_error and not s.backup_running:
                parts.append("LAST ATTEMPT FAILED (see Backups...)")
            if s.next_hourly_in_s is not None:
                parts.append(f"next hourly in {fmt_duration(s.next_hourly_in_s)}")
            self.vars["backup"].set("Backup: " + "  |  ".join(parts))
            if s.backup_running and s.backup_progress:
                self.progress.grid(row=self.progress_row, column=1, sticky="w", pady=2)
                self.progress["value"] = s.backup_progress[1] * 100
            else:
                self.progress.grid_remove()
            # timers line
            if s.timers:
                self.vars["timers"].set("Timers: " + "  |  ".join(
                    f"{d} in {fmt_duration(left)}" for _, d, left in s.timers))
            else:
                self.vars["timers"].set("Timers: none")
            # buttons
            st = s.state
            self._enable("start", st in ("STOPPED", "FAILED"))
            self._enable("stop", st in ("STARTING", "RUNNING", "STOPPING"))
            self._enable("rcon", st == "RUNNING")
            for key in ("timers", "backup", "backups", "exit"):
                self._enable(key, True)
            # usage + graphs
            u = s.usage
            if u is not None:
                cpu = "-" if u.java_cpu is None else f"{u.java_cpu:.0f}%"
                jram = "-" if u.java_ram is None else f"{u.java_ram / gb:.1f} GB"
                self.usage_var.set(f"Java CPU {cpu}    Java RAM {jram}    "
                                   f"PC RAM {u.pc_ram_used / gb:.1f} / {u.pc_ram_total / gb:.1f} GB")
                total_gb = u.pc_ram_total / gb
                draw_graph(self.cpu_canvas, [h.java_cpu for h in s.history], 100, None, THEME["accent"])
                draw_graph(self.ram_canvas,
                           [None if h.java_ram is None else h.java_ram / gb for h in s.history],
                           total_gb, self.xmx_gb, THEME["ram_line"])

        def _enable(self, key: str, on: bool) -> None:
            if self._closing:
                on = False
            self.buttons[key].state(["!disabled"] if on else ["disabled"])

        def report_callback_exception(self, exc, val, tb) -> None:
            """A bug inside a button/timer callback: write it to manager.log and show it
            (under pythonw there is no console where Tk would print it)."""
            get_log().error("Error in the window:\n%s", "".join(traceback.format_exception(exc, val, tb)))
            self.engine.events.post("error", f"Internal error in the window: {val}. See manager.log.")

        # ----- actions -----------------------------------------------------------------
        def _confirm(self, title: str, text: str) -> bool:
            return messagebox.askyesno(title, text, parent=self)

        def _on_key(self, key: str, action: Callable) -> None:
            button = {"1": "start", "2": "stop", "3": "timers", "4": "backup", "5": "backups",
                      "6": "exit", "7": "rcon"}[key]
            if not self.buttons[button].instate(["disabled"]):
                action()

        def on_start(self) -> None:
            self.engine.run_async(self.engine.controller.start, label="start")

        def on_backup(self) -> None:
            self.engine.backup.start_async("manual")

        def _open(self, key: str, cls):
            dlg = self._dialogs.get(key)
            if dlg is not None and dlg.winfo_exists():
                dlg.lift()
                return dlg
            dlg = cls(self)
            self._dialogs[key] = dlg
            return dlg

        def open_stop_dialog(self):
            return self._open("stop", StopDialog)

        def open_timers_dialog(self):
            return self._open("timers", TimersDialog)

        def open_backups_dialog(self):
            return self._open("backups", BackupsDialog)

        def open_rcon_dialog(self):
            return self._open("rcon", RconDialog)

        def on_close(self) -> None:
            """Exit the manager. SAFETY: the server keeps running; a running
            backup is allowed to finish first (so save-on is never skipped)."""
            if self._closing:
                return
            if not self._confirm("Exit", "Exit the manager?\n\nThe Minecraft server will KEEP RUNNING. "
                                         "Hourly backups and timers only work while the manager is open."):
                return
            self._closing = True
            if self.engine.scheduler.timers():
                self.engine.scheduler.cancel_all("manager closed")
            for key in self.buttons:
                self._enable(key, False)
            if self.engine.backup.is_running():
                self.vars["backup"].set("Waiting for the backup to finish safely before closing...")
                return  # refresh() keeps checking and closes afterwards
            self._try_finish_close()

        def _try_finish_close(self) -> None:
            if self.engine.backup.is_running():
                return
            self.engine.stop_loop()
            self.closed = True
            self.destroy()


# =====================================================================
# ===== SECTION 11: STARTUP & MAIN =====
# =====================================================================
# What this does: starts everything in the right order:
#   1. log file    2. config    3. checks (server.properties, unfinished
#   backups)       4. find an already-running server   5. open the window.
# Safe to change: messages.

INSTANCE_LOCK_NAME = "manager.lock"


def acquire_instance_lock(path: Path):
    """SAFETY: only ONE manager may run at a time (two would make backups and
    save-off/save-on collide). Returns an open lock handle, or None if taken."""
    try:
        f = open(path, "a+b")
    except OSError:
        return None
    try:
        if IS_WINDOWS:
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def release_instance_lock(handle) -> None:
    if handle is None:
        return
    try:
        if IS_WINDOWS:
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    handle.close()


def show_startup_error(text: str) -> None:
    """Show an error popup (the program may run without a console window)."""
    try:  # a console that can't show a character in a path must not hide the popup
        print(text, file=sys.stderr)
    except Exception:
        pass
    if tk is None:
        return
    try:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(APP_TITLE, text, parent=root)
        root.destroy()
    except Exception:
        pass


def post_startup_checks(cfg: Config, events: EventBus) -> None:
    """Report configuration problems and clean up unfinished backups."""
    files_problem = server_files_problem(cfg)
    if files_problem:
        events.post("error", files_problem)
    elif not (cfg.server_dir / "server.properties").exists():
        events.post("warn", f"server.properties not found in {cfg.server_dir}.")
    else:
        for w in check_server_properties(parse_properties(cfg.server_dir / "server.properties"), cfg):
            events.post("warn", w)
    problem = java_problem(cfg) or java_warning(cfg)
    if problem:
        events.post("warn", problem)
    if not files_problem and eula_state(cfg.server_dir) is False:
        events.post("warn", eula_text(cfg.server_dir))
    removed = cleanup_stale_tmp(cfg.backups_dir)
    if removed:
        events.post("info", "Removed unfinished backup folder(s) left from an interrupted run: "
                            + ", ".join(removed) + ". Your finished backups were not touched.")


def main(argv: Optional[list] = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description=APP_TITLE)
    parser.add_argument("--config", default=str(Path(__file__).resolve().parent / "config.json"),
                        help="path to the server's manager/config.json (ServerStarter passes it; "
                             "default: next to this file)")
    args = parser.parse_args(argv)
    config_path = Path(args.config).resolve()
    # SAFETY: without a config there is no server to manage. Stop BEFORE the log and
    # lock files are created, so nothing is written into the shared program folder.
    if not config_path.is_file():
        show_startup_error(config_missing_text(config_path))
        return 2

    log = setup_logging(config_path.parent / LOG_FILE_NAME)
    log.info("===== %s starting (Python %s, config %s) =====", APP_TITLE, sys.version.split()[0],
             config_path)
    lock = acquire_instance_lock(config_path.parent / INSTANCE_LOCK_NAME)
    if lock is None:
        text = (f"The Minecraft Server Manager for {installation_name(config_path)} is already open. "
                "Use the window that is already running.")
        log.warning(text)
        show_startup_error(text)
        return 4
    try:
        return _main_locked(config_path, log)
    except Exception as e:
        # under pythonw there is no console: log it and show a message box
        log.error("Unexpected error:\n%s", traceback.format_exc())
        show_startup_error(f"The manager stopped because of an unexpected error:\n{e}\n\n"
                           "Details are in manager.log. The Minecraft server is not affected.")
        return 1
    finally:
        release_instance_lock(lock)


def _main_locked(config_path: Path, log: logging.Logger) -> int:
    if MISSING_DEPENDENCIES:
        text = missing_packages_text(MISSING_DEPENDENCIES)
        log.error(text)
        show_startup_error(text)
        return 3
    if tk is None:
        text = "tkinter is missing. Reinstall Python from python.org with 'tcl/tk and IDLE' ticked."
        log.error(text)
        print(text, file=sys.stderr)
        return 3
    try:
        cfg = load_config(config_path)
    except ConfigError as e:
        log.error("%s", e)
        show_startup_error(str(e))
        return 2

    events = EventBus()
    post_startup_checks(cfg, events)
    engine = Engine(cfg, events)
    det, pid = detect_running_server(cfg, engine.rcon, engine.controller.state_file)
    if det is Detect.FOUND and pid is not None:
        engine.controller.attach_existing()
    elif det is Detect.FOUND:
        events.post("warn", "A server answers on RCON but its process could not be found, "
                            "so this program can't watch it. Start/backup are disabled until it stops.")
    elif det is Detect.UNKNOWN:
        events.post("warn", "A Java process exists that this program is not allowed to inspect. "
                            "Start and offline backups are refused until it is gone (safety).")
    engine.start_loop()
    try:
        app = ManagerApp(engine)
        app.mainloop()
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop_loop()
        log.info("Manager window closed. The server (if running) keeps running.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
