"""
Server1 - shared building blocks
================================

Used by Server1-Installer (program/installer) and ServerStarter (program/starter).
The managers themselves (program/manager) do NOT import this file: they only
need the config.json of their server, which keeps them usable on their own.

What this does:
    1. PATHS        - where the Server1 root, program, registry and runtime folders are.
                      Everything is found relative to THIS file, so the whole Server1
                      folder can be moved or copied anywhere.
    2. JSON + LOCKS - atomic JSON writes (temp file + fsync + os.replace) and an
                      operating-system file lock (released by Windows even after a crash).
    3. NAMES        - checks for server folder names (Windows rules, no overwriting).
    4. MARKER       - server1-installation.json: the identity card (UUID) inside each
                      server installation folder.
    5. REGISTRY     - ServerRegistry/servers.json: the list of installations that
                      ServerStarter shows. Paths inside the Server1 folder are stored
                      RELATIVE to it, so moving the whole folder keeps them valid.
    6. DISCOVERY    - finds installations that are not registered yet, and re-finds
                      registered ones whose folder was renamed or moved (by UUID).
    7. PORTS        - picks game/RCON ports that no other registered server uses.

SAFETY (data integrity comes first):
    * The registry is only ever changed while holding ServerRegistry/servers.lock,
      re-read inside the lock, and written atomically. The previous version is kept
      as servers.json.bak. A registry that can't be read is NEVER overwritten:
      the program stops with a message instead (RegistryError).
    * Nothing here deletes a server folder. Removing a registry entry is a separate,
      explicit action (Registry.remove) that the user must confirm.
"""

from __future__ import annotations

import json
import os
import re
import socket
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePath
from typing import Callable, Optional

IS_WINDOWS = os.name == "nt"

# =====================================================================
# 1. PATHS
# =====================================================================

COMMON_DIR = Path(__file__).resolve().parent          # <root>/program/common
PROGRAM_DIR = COMMON_DIR.parent                        # <root>/program
ROOT_DIR = PROGRAM_DIR.parent                          # <root>  (ServerStarter.bat lives here)
MANAGER_PROGRAM_DIR = PROGRAM_DIR / "manager"          # the shared manager code

REGISTRY_DIR_NAME = "ServerRegistry"
REGISTRY_FILE_NAME = "servers.json"
REGISTRY_LOCK_NAME = "servers.lock"
DEFAULT_SERVERS_DIR_NAME = "servers"   # default parent folder for new installations
RUNTIME_DIR_NAME = "runtime"           # portable Java downloaded by the installer

# Inside one server installation folder:
MARKER_NAME = "server1-installation.json"
SERVER_SUBDIR = "server"       # the Minecraft server files
MANAGER_SUBDIR = "manager"     # config.json + everything the managers write for THIS server
BACKUPS_SUBDIR = "backups"     # the Server Manager's backups for THIS server
CONFIG_NAME = "config.json"

STAGING_PREFIX = ".server1-staging-"   # an installation being built (never registered)
FORMAT_VERSION = 1

# The managers ServerStarter can open: (menu label, script in program/manager, needs a mod loader)
MANAGERS = (
    ("Server Manager", "server_manager.py", False),
    ("Mod Manager", "mod_manager.py", True),
)
MOD_LOADERS = ("fabric", "forge", "neoforge", "quilt")


def root_paths(root: Optional[Path] = None) -> dict:
    """All well-known folders of a Server1 root (default: the one this file is in)."""
    root = Path(root) if root is not None else ROOT_DIR
    return {
        "root": root,
        "program": root / "program",
        "manager_program": root / "program" / "manager",
        "registry_dir": root / REGISTRY_DIR_NAME,
        "registry": root / REGISTRY_DIR_NAME / REGISTRY_FILE_NAME,
        "servers": root / DEFAULT_SERVERS_DIR_NAME,
        "runtime": root / RUNTIME_DIR_NAME,
    }


def is_inside(path: Path, folder: Path) -> bool:
    """True if path is folder itself or below it (Windows: any letter case)."""
    p = PurePath(os.path.normcase(os.path.normpath(str(path))))
    f = PurePath(os.path.normcase(os.path.normpath(str(folder))))
    return p == f or f in p.parents


def same_path(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(os.path.realpath(str(a))) == os.path.normcase(os.path.realpath(str(b)))
    except (OSError, ValueError):
        return False


def portable_path(target: Path, base: Path, root: Path) -> str:
    """How to write `target` in a file that lives in folder `base`.

    Inside the Server1 root: a relative path with / (survives moving the whole root).
    Outside it (another drive, another folder): the absolute path, with /.
    """
    target = Path(target).resolve()
    if is_inside(target, Path(root).resolve()) and is_inside(Path(base).resolve(), Path(root).resolve()):
        return Path(os.path.relpath(target, Path(base).resolve())).as_posix()
    return target.as_posix()


def resolve_stored_path(value: str, base: Path) -> Path:
    """The opposite of portable_path: relative values are relative to `base`."""
    p = Path(value)
    if p.is_absolute() or re.match(r"^[A-Za-z]:[/\\]", value) or value.startswith(("\\\\", "//")):
        return p
    return (Path(base) / p).resolve()


# =====================================================================
# 2. JSON + LOCKS
# =====================================================================

class Server1Error(Exception):
    """An error with a message meant for the user."""


def read_json(path: Path) -> Optional[object]:
    """The parsed file, or None if it does not exist. Raises ValueError if it is broken."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None
    return json.loads(text)


def write_json_atomic(path: Path, data, keep_backup: bool = False) -> None:
    """Write JSON so that the file is always either the old or the new version,
    never half-written (temp file + flush + fsync + os.replace)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    if keep_backup and path.exists():
        bak = path.with_name(path.name + ".bak")
        try:
            data_old = path.read_bytes()
            with open(bak, "wb") as f:
                f.write(data_old)
                f.flush()
                os.fsync(f.fileno())
        except OSError:
            pass  # the backup is a convenience; the atomic replace below is what matters
    for attempt in range(5):  # antivirus/indexers may hold the file for a moment
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
            time.sleep(0.5)


class FileLock:
    """An operating-system lock on one file (msvcrt on Windows, flock elsewhere).

    Windows releases it by itself when the process ends, even after a crash, so it
    can never stay stuck. Use as a context manager; raises Server1Error on timeout.
    """

    def __init__(self, path: Path, timeout: float = 30.0, what: str = "the server registry"):
        self.path = Path(path)
        self.timeout = timeout
        self.what = what
        self._f = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout
        while True:
            f = open(self.path, "a+b")
            try:
                if IS_WINDOWS:
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._f = f
                return self
            except OSError:
                f.close()
                if time.monotonic() >= deadline:
                    raise Server1Error(f"{self.what} is busy (another Server1-Installer or ServerStarter "
                                       "is changing it). Try again in a moment.") from None
                time.sleep(0.1)

    def __exit__(self, *exc):
        f, self._f = self._f, None
        if f is None:
            return False
        try:
            if IS_WINDOWS:
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        f.close()
        return False


# =====================================================================
# 3. NAMES
# =====================================================================

NAME_MAX_LEN = 40
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.()\-]*$")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
_RESERVED_FOLDERS = {DEFAULT_SERVERS_DIR_NAME.lower(), REGISTRY_DIR_NAME.lower(), RUNTIME_DIR_NAME.lower(),
                     "program"}


def name_problem(name: str) -> Optional[str]:
    """None if `name` is a valid server folder name, else a readable reason."""
    if not name or not name.strip():
        return "The name is empty."
    if name != name.strip():
        return "The name must not start or end with a space."
    if len(name) > NAME_MAX_LEN:
        return f"The name is too long (at most {NAME_MAX_LEN} characters)."
    if not _NAME_RE.match(name):
        return ("Use only letters A-Z, digits, spaces and - _ . ( ) and start with a letter or digit "
                "(no \\ / : * ? \" < > | and no accents).")
    if name.endswith("."):
        return "The name must not end with a dot (Windows would drop it)."
    if name.split(".")[0].strip().lower() in _RESERVED:
        return f"'{name}' is a reserved name on Windows. Choose another one."
    if name.lower() in _RESERVED_FOLDERS:
        return f"'{name}' is used by Server1 itself. Choose another one."
    return None


def target_problem(parent: Path, name: str, registry: Optional["Registry"] = None) -> Optional[str]:
    """None if <parent>/<name> can be created as a NEW installation, else why not.

    SAFETY: an existing folder is never reused or overwritten, and two registered
    servers can't have the same name (case-insensitive), because ServerStarter
    lists them by name.
    """
    problem = name_problem(name)
    if problem:
        return problem
    parent = Path(parent)
    target = parent / name
    if parent.exists() and not parent.is_dir():
        return f"{parent} exists but is not a folder."
    try:
        clash = next((p for p in parent.iterdir() if p.name.lower() == name.lower()), None) \
            if parent.is_dir() else None
    except OSError as e:
        return f"Cannot read {parent}: {e}"
    if clash is not None or target.exists():
        return f"A folder named '{(clash or target).name}' already exists in {parent}. Choose another name."
    if registry is not None:
        for e in registry.entries():
            if e.name.lower() == name.lower():
                return f"A server called '{e.name}' is already registered. Choose another name."
    return None


# =====================================================================
# 4. MARKER (server1-installation.json inside each installation)
# =====================================================================

def new_marker(name: str, origin: str, software: dict, manager_dir: str = MANAGER_SUBDIR) -> dict:
    return {
        "format": FORMAT_VERSION,
        "id": str(uuid.uuid4()),
        "name": name,
        "created": datetime.now().isoformat(timespec="seconds"),
        "origin": origin,              # created | imported | registered
        "manager_dir": manager_dir,    # relative to the installation folder
        "software": software,          # {"type": "fabric", "minecraft_version": "1.20.1", ...}
    }


def read_marker(install_dir: Path) -> Optional[dict]:
    """The installation's marker, or None if it has none / it is unreadable."""
    try:
        data = read_json(Path(install_dir) / MARKER_NAME)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("id"), str):
        return None
    return data


# =====================================================================
# 5. REGISTRY (ServerRegistry/servers.json)
# =====================================================================

class RegistryError(Server1Error):
    """servers.json can't be read. It is never overwritten in that state."""


@dataclass
class Entry:
    id: str
    name: str
    path: str                     # as stored: relative to the root, or absolute
    added: str = ""
    origin: str = ""
    software: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {"id": self.id, "name": self.name, "path": self.path, "added": self.added,
                "origin": self.origin, "software": self.software}

    @staticmethod
    def from_json(d: dict) -> "Entry":
        if not isinstance(d, dict) or not isinstance(d.get("id"), str) or not isinstance(d.get("path"), str):
            raise ValueError("entry without id/path")
        return Entry(id=d["id"], name=str(d.get("name") or Path(d["path"]).name), path=d["path"],
                     added=str(d.get("added", "")), origin=str(d.get("origin", "")),
                     software=d.get("software") if isinstance(d.get("software"), dict) else {})


class Registry:
    """The list of server installations (ServerRegistry/servers.json).

    Reading never changes anything. Every change goes through _modify(), which
    holds the lock, re-reads the file, applies the change and writes atomically.
    """

    def __init__(self, root: Optional[Path] = None):
        paths = root_paths(root)
        self.root = paths["root"]
        self.path = paths["registry"]
        self.lock_path = paths["registry_dir"] / REGISTRY_LOCK_NAME

    # ----- reading -------------------------------------------------------------
    def _read(self) -> list:
        try:
            data = read_json(self.path)
        except (ValueError, OSError) as e:
            raise RegistryError(
                f"The server list {self.path} can't be read ({e}). It was NOT changed. "
                f"A copy of the previous version may be in {self.path.name}.bak next to it: "
                "close every Server1 program, then rename that copy to servers.json.") from None
        if data is None:
            return []
        if not isinstance(data, dict) or not isinstance(data.get("servers"), list):
            raise RegistryError(f"The server list {self.path} has an unknown layout. It was NOT changed.")
        out = []
        for raw in data["servers"]:
            try:
                out.append(Entry.from_json(raw))
            except ValueError:
                raise RegistryError(f"The server list {self.path} contains a broken entry. "
                                    "It was NOT changed.") from None
        return out

    def entries(self) -> list:
        return self._read()

    def install_dir(self, entry: Entry) -> Path:
        return resolve_stored_path(entry.path, self.root)

    def stored_path(self, install_dir: Path) -> str:
        return portable_path(install_dir, self.root, self.root)

    # ----- changing ------------------------------------------------------------
    def _modify(self, change: Callable[[list], list]) -> list:
        with FileLock(self.lock_path):
            entries = self._read()           # re-read INSIDE the lock
            new = change(list(entries))
            data = {"format": FORMAT_VERSION, "updated": datetime.now().isoformat(timespec="seconds"),
                    "servers": [e.to_json() for e in new]}
            write_json_atomic(self.path, data, keep_backup=True)
            return new

    def add(self, install_dir: Path, marker: dict) -> Entry:
        """Register an installation. Refuses duplicates (same id, name or folder)."""
        install_dir = Path(install_dir).resolve()
        entry = Entry(id=marker["id"], name=str(marker.get("name") or install_dir.name),
                      path=self.stored_path(install_dir),
                      added=datetime.now().isoformat(timespec="seconds"),
                      origin=str(marker.get("origin", "")),
                      software=marker.get("software") if isinstance(marker.get("software"), dict) else {})

        def change(entries: list) -> list:
            for e in entries:
                if e.id == entry.id:
                    raise Server1Error(f"This installation is already registered as '{e.name}'.")
                if e.name.lower() == entry.name.lower():
                    raise Server1Error(f"A server called '{e.name}' is already registered.")
                if same_path(self.install_dir(e), install_dir):
                    raise Server1Error(f"The folder {install_dir} is already registered as '{e.name}'.")
            return entries + [entry]

        self._modify(change)
        return entry

    def relink(self, entry_id: str, install_dir: Path, name: Optional[str] = None) -> Entry:
        """A registered installation was renamed/moved: store its new folder."""
        install_dir = Path(install_dir).resolve()
        result = {}

        def change(entries: list) -> list:
            for i, e in enumerate(entries):
                if e.id == entry_id:
                    new_name = name or install_dir.name
                    if any(o.id != entry_id and o.name.lower() == new_name.lower() for o in entries):
                        new_name = e.name  # keep the old display name rather than duplicate one
                    entries[i] = Entry(id=e.id, name=new_name, path=self.stored_path(install_dir),
                                       added=e.added, origin=e.origin, software=e.software)
                    result["entry"] = entries[i]
                    return entries
            raise Server1Error("That server is no longer registered.")

        self._modify(change)
        return result["entry"]

    def update_software(self, entry_id: str, software: dict) -> None:
        def change(entries: list) -> list:
            for e in entries:
                if e.id == entry_id:
                    e.software = dict(software)
            return entries
        self._modify(change)

    def remove(self, entry_id: str) -> None:
        """Forget one installation (its folder is NOT touched). Only on explicit request."""
        def change(entries: list) -> list:
            kept = [e for e in entries if e.id != entry_id]
            if len(kept) == len(entries):
                raise Server1Error("That server is no longer registered.")
            return kept
        self._modify(change)


# =====================================================================
# 6. STATUS + DISCOVERY
# =====================================================================

@dataclass
class InstallStatus:
    entry: Entry
    install_dir: Path
    ok: bool
    problem: str = ""
    manager_dir: Optional[Path] = None
    config_path: Optional[Path] = None
    marker: Optional[dict] = None


def check_entry(registry: Registry, entry: Entry) -> InstallStatus:
    """Is a registered installation usable? Never changes anything.

    SAFETY: the marker's UUID must match the registry entry, so a DIFFERENT server
    that now happens to sit in the same folder is never opened by mistake.
    """
    d = registry.install_dir(entry)
    st = InstallStatus(entry=entry, install_dir=d, ok=False)
    if not d.is_dir():
        st.problem = "folder not found (deleted, renamed or moved)"
        return st
    marker = read_marker(d)
    if marker is None:
        st.problem = f"{MARKER_NAME} is missing or broken"
        return st
    if marker["id"] != entry.id:
        st.problem = "a different server installation is in this folder now"
        return st
    st.marker = marker
    manager_dir = resolve_stored_path(str(marker.get("manager_dir") or MANAGER_SUBDIR), d)
    config_path = manager_dir / CONFIG_NAME
    st.manager_dir, st.config_path = manager_dir, config_path
    if not config_path.is_file():
        st.problem = f"{MANAGER_SUBDIR}/{CONFIG_NAME} is missing"
        return st
    st.ok = True
    return st


def scan_for_installations(folders: list, depth: int = 1) -> list:
    """(install_dir, marker) for every folder with a marker inside `folders`
    (the folder itself and its subfolders, `depth` levels down)."""
    found, seen = [], set()

    def visit(folder: Path, level: int) -> None:
        key = os.path.normcase(str(folder))
        if key in seen:
            return
        seen.add(key)
        m = read_marker(folder)
        if m is not None:
            found.append((folder.resolve(), m))
            return
        if level <= 0:
            return
        try:
            subs = sorted(p for p in folder.iterdir() if p.is_dir() and not p.name.startswith((".", "$")))
        except OSError:
            return
        for sub in subs:
            visit(sub, level - 1)

    for f in folders:
        if Path(f).is_dir():
            visit(Path(f), depth)
    return found


def search_folders(registry: Registry, entries: list) -> list:
    """Where to look for unregistered or moved installations: the default servers
    folder, plus the parent folder of every registered installation."""
    folders = [root_paths(registry.root)["servers"]]
    for e in entries:
        parent = registry.install_dir(e).parent
        if parent.is_dir() and not any(same_path(parent, f) for f in folders):
            folders.append(parent)
    return folders


def reconcile(registry: Registry) -> dict:
    """Bring the registry in line with the folders on disk, WITHOUT losing anything.

    - a registered server whose folder is gone but whose UUID is found in another
      folder (renamed/moved) is re-linked to that folder;
    - installations with a marker that are not registered are returned as
      "unregistered" (the caller asks the user before adding them);
    - registered servers that can't be found stay registered and are returned as
      "missing" (only the user can remove them).
    - a folder that carries the UUID of a registered server that IS still in place
      is a copy: returned as "copies" (it needs its own identity before use, see the
      installer's "register" action), never registered automatically.
    Returns {"relinked": [(old_name, Entry)], "unregistered": [(dir, marker)],
             "missing": [Entry], "copies": [(dir, Entry)]}.
    """
    entries = registry.entries()
    found = scan_for_installations(search_folders(registry, entries))
    by_id: dict = {}
    for d, m in found:
        by_id.setdefault(m["id"], []).append((d, m))
    result = {"relinked": [], "unregistered": [], "missing": [], "copies": []}
    registered = {e.id: e for e in entries}
    in_place = set()
    for e in entries:
        here = registry.install_dir(e)
        marker = read_marker(here) if here.is_dir() else None
        if marker is not None and marker["id"] == e.id:
            in_place.add(e.id)        # in its folder (usable or not: check_entry tells)
            continue
        candidates = [(d, m) for d, m in by_id.get(e.id, []) if not same_path(d, here)]
        if len(candidates) == 1:
            d, _m = candidates[0]
            new = registry.relink(e.id, d)
            in_place.add(e.id)
            result["relinked"].append((e.name, new))
        else:
            result["missing"].append(e)
    for d, m in found:
        e = registered.get(m["id"])
        if e is None:
            result["unregistered"].append((d, m))
        elif e.id in in_place and not same_path(d, registry.install_dir(registry_entry(registry, e.id) or e)):
            result["copies"].append((d, e))
    return result


def registry_entry(registry: Registry, entry_id: str) -> Optional[Entry]:
    return next((e for e in registry.entries() if e.id == entry_id), None)


# =====================================================================
# 7. PORTS
# =====================================================================

GAME_PORT_BASE = 25565
RCON_PORT_BASE = 25575
PORT_SEARCH_SPAN = 400


def parse_properties(path: Path) -> dict:
    """Read a Java .properties file (server.properties) into a dict (same rules as the manager)."""
    props: dict = {}
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return props
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "!")) or "=" not in line:
            continue
        key, _, value = line.partition("=")
        props[key.strip()] = value.strip()
    return props


def set_properties(path: Path, values: dict, header: str = "") -> None:
    """Set keys in a .properties file, keeping every other line (and its order).
    Keys that are not there yet are added at the end. Written atomically."""
    path = Path(path)
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        lines = [f"#{header}"] if header else []
    todo = dict(values)
    out = []
    for line in lines:
        s = line.strip()
        if s and not s.startswith(("#", "!")) and "=" in s:
            key = s.partition("=")[0].strip()
            if key in todo:
                out.append(f"{key}={todo.pop(key)}")
                continue
        out.append(line)
    out.extend(f"{k}={v}" for k, v in todo.items())
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def port_listening(port: int, host: str = "127.0.0.1", timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _int(value, default: Optional[int] = None) -> Optional[int]:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def ports_of_installation(install_dir: Path) -> set:
    """Every port a registered installation's server uses (game, RCON, query),
    read from its server.properties (via its config.json's server_dir)."""
    ports = set()
    marker = read_marker(install_dir)
    manager_dir = resolve_stored_path(str((marker or {}).get("manager_dir") or MANAGER_SUBDIR), install_dir)
    server_dir = Path(install_dir) / SERVER_SUBDIR
    try:
        cfg = read_json(manager_dir / CONFIG_NAME)
        if isinstance(cfg, dict) and isinstance(cfg.get("server_dir"), str):
            server_dir = resolve_stored_path(cfg["server_dir"], manager_dir)
        if isinstance(cfg, dict) and _int(cfg.get("rcon_port")):
            ports.add(_int(cfg.get("rcon_port")))
    except (OSError, ValueError):
        pass
    props = parse_properties(server_dir / "server.properties")
    ports.add(_int(props.get("server-port"), GAME_PORT_BASE))
    if props.get("enable-rcon", "").lower() == "true":
        ports.add(_int(props.get("rcon.port"), RCON_PORT_BASE))
    if props.get("enable-query", "").lower() == "true":
        ports.add(_int(props.get("query.port"), _int(props.get("server-port"), GAME_PORT_BASE)))
    return {p for p in ports if p}


def used_ports(registry: Registry, skip_id: Optional[str] = None) -> set:
    used = set()
    for e in registry.entries():
        if e.id == skip_id:
            continue
        d = registry.install_dir(e)
        if d.is_dir():
            used |= ports_of_installation(d)
    return used


def pick_port(base: int, taken: set, listening: Callable[[int], bool] = port_listening) -> int:
    """The first port from `base` up that no registered server uses and nothing listens on."""
    for port in range(base, base + PORT_SEARCH_SPAN):
        if port in taken or not (1024 <= port <= 65535):
            continue
        if listening(port):
            continue
        return port
    raise Server1Error(f"No free port found between {base} and {base + PORT_SEARCH_SPAN}.")


def allocate_ports(registry: Registry, game_base: int = GAME_PORT_BASE, rcon_base: int = RCON_PORT_BASE,
                   extra_taken: Optional[set] = None, skip_id: Optional[str] = None,
                   listening: Callable[[int], bool] = port_listening) -> tuple:
    """(game_port, rcon_port) that clash with no registered server and with nothing running."""
    taken = used_ports(registry, skip_id) | set(extra_taken or ())
    game = pick_port(game_base, taken, listening)
    rcon = pick_port(rcon_base, taken | {game}, listening)
    return game, rcon


# =====================================================================
# 8. PYTHON PACKAGES THE MANAGERS NEED
# =====================================================================

def missing_python_packages() -> tuple:
    """([missing pip packages], tkinter_ok). The managers need rcon + psutil + tkinter."""
    import importlib.util
    missing = [m for m in ("rcon", "psutil") if importlib.util.find_spec(m) is None]
    tk_ok = importlib.util.find_spec("tkinter") is not None
    return missing, tk_ok


def pip_install_requirements(python: str) -> bool:
    """pip install -r program/manager/requirements.txt with this Python. True on success."""
    import subprocess
    req = MANAGER_PROGRAM_DIR / "requirements.txt"
    try:
        return subprocess.run([python, "-m", "pip", "install", "-r", str(req)]).returncode == 0
    except OSError:
        return False


# =====================================================================
# 9. SMALL HELPERS
# =====================================================================

def describe_software(sw: dict) -> str:
    """'Fabric 1.20.1' / 'Paper 1.21.11' / 'unknown' for menus."""
    if not isinstance(sw, dict):
        return "unknown"
    names = {"vanilla": "Vanilla", "paper": "Paper", "purpur": "Purpur", "fabric": "Fabric",
             "quilt": "Quilt", "forge": "Forge", "neoforge": "NeoForge"}
    t = names.get(str(sw.get("type", "")).lower(), str(sw.get("type") or "").capitalize() or "Unknown")
    mc = sw.get("minecraft_version") or ""
    return f"{t} {mc}".strip()


def has_mod_loader(config: Optional[dict], marker: Optional[dict]) -> bool:
    """Does this server use a mod loader (so the Mod Manager makes sense)?"""
    loader = ""
    if isinstance(config, dict):
        loader = str(config.get("mod_loader") or "").lower()
    if not loader and isinstance(marker, dict):
        loader = str((marker.get("software") or {}).get("type") or "").lower()
    return loader in MOD_LOADERS
