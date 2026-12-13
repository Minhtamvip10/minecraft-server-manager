"""
Mod Manager - local files
=========================

What this does:
    1. SETTINGS   - the Mod Manager's paths and server type, from config.json
                    (the same file the Server Manager uses) + checks.
    2. DETECTION  - finds the loader (Fabric/Forge/NeoForge/Quilt) and the
                    Minecraft version from the server folder.
    3. JAR INFO   - reads mod jars (fabric.mod.json, quilt.mod.json,
                    META-INF/mods.toml, META-INF/neoforge.mods.toml).
    4. SAFE OPS   - installs / replaces / removes mod files with a journal,
                    backups and rollback.
    5. SERVER LOG - looks for mod loading errors in logs/latest.log.

SAFETY - how a change to the mods folder is made (apply_changes):
    a. the caller holds the shared ServerFilesLock and has checked that the
       server is not running (it is checked again right before step e);
    b. every file is checked: files to remove must still have the checksum
       the user confirmed, new names must not exist yet (unless confirmed as
       a replacement), downloads must still match their checksum;
    c. a journal (journal.json) describing the WHOLE change is written and
       flushed to disk BEFORE anything is touched;
    d. every file that leaves the mods folder is first COPIED to
       <mod_data_dir>/backups/<time>-<operation>/ and the copy is verified;
       new files are copied into the mods folder under a temporary name
       (.mm-<random>.tmp - not a .jar, so no mod loader reads it) and verified;
    e. the switch: old files are deleted (they are backed up), and each new
       file is renamed to its real name (os.replace is atomic);
    f. the result is verified, then the journal is deleted.
    If anything fails - or the program/PC crashes - the journal is used to put
    every file back exactly as it was (rollback). Files are only deleted when
    their identity is certain: our own temporary names, or files whose
    checksum matches the journal. Mods are never deleted without a verified
    backup.

Safe to change: LOG_PATTERNS, MAX_LOG_FINDINGS.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePath
from typing import Callable, Optional

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover - Python 3.10
    tomllib = None  # type: ignore[assignment]

SUPPORTED_LOADERS = ("fabric", "forge", "neoforge", "quilt")
JOURNAL_NAME = "journal.json"
MANIFEST_NAME = "installed.json"
TEMP_PREFIX = ".mm-"    # temporary files inside the mods folder: .mm-<random>.tmp
TEMP_SUFFIX = ".tmp"
FREE_SPACE_MARGIN = 64 << 20  # keep 64 MB free on the drive


class FileOpError(Exception):
    """A file operation was refused or failed. The message is meant for the user."""


# =====================================================================
# 1. SETTINGS
# =====================================================================

def _inside(path: Path, folder: Path) -> bool:
    """True if path is folder itself or below it (Windows: any letter case)."""
    p = PurePath(os.path.normcase(os.path.normpath(str(path))))
    f = PurePath(os.path.normcase(os.path.normpath(str(folder))))
    return p == f or f in p.parents


def same_name(a: str, b: str) -> bool:
    """File names compared the way Windows does (A.jar == a.JAR)."""
    return os.path.normcase(a) == os.path.normcase(b)


@dataclass
class ModSettings:
    server_dir: Path
    mods_dir: Path
    data_dir: Path
    loader: str = ""            # "" = unknown
    loader_from: str = ""       # "config.json" or "detected"
    mc_version: str = ""        # "" = unknown
    mc_from: str = ""
    curseforge_key: str = ""
    problems: list = field(default_factory=list)          # block EVERY change
    install_problems: list = field(default_factory=list)  # block installing
    notes: list = field(default_factory=list)

    @property
    def staging_dir(self) -> Path:
        return self.data_dir / "staging"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def journal_path(self) -> Path:
        return self.data_dir / JOURNAL_NAME

    @property
    def manifest_path(self) -> Path:
        return self.data_dir / MANIFEST_NAME


def build_settings(cfg) -> ModSettings:
    """Turn the Server Manager's Config into ModSettings, and check every path.

    SAFETY: a problem in this list disables all changes in the Mod Manager -
    the Server Manager itself is never affected by mod settings.
    """
    s = ModSettings(server_dir=Path(cfg.server_dir), mods_dir=Path(cfg.mods_dir),
                    data_dir=Path(cfg.mod_data_dir))
    s.curseforge_key = cfg.curseforge_api_key or os.environ.get("CURSEFORGE_API_KEY", "").strip()
    if not s.server_dir.is_dir():
        s.problems.append(f"Server folder not found: {s.server_dir}. Fix server_dir in config.json.")
    if not _inside(s.mods_dir, s.server_dir) or _inside(s.server_dir, s.mods_dir):
        s.problems.append(f"mods_dir ({s.mods_dir}) must be a folder INSIDE the server folder "
                          f"({s.server_dir}). Fix mods_dir in config.json (or leave it empty).")
    elif s.mods_dir.exists() and not s.mods_dir.is_dir():
        s.problems.append(f"mods_dir ({s.mods_dir}) exists but is not a folder.")
    elif not s.mods_dir.exists() and s.server_dir.is_dir():
        s.notes.append(f"The mods folder does not exist yet; it is created on the first install.")
    if not s.data_dir.exists() and not s.data_dir.parent.is_dir():
        s.problems.append(f"mod_data_dir ({s.data_dir}): the folder it should be in "
                          f"({s.data_dir.parent}) does not exist. Check the spelling in config.json "
                          "(or leave mod_data_dir empty).")
    if _inside(s.data_dir, s.mods_dir):
        s.problems.append(f"mod_data_dir ({s.data_dir}) must not be inside the mods folder - the "
                          "loader would read the backups and downloads in it as mods.")
    if _inside(s.server_dir, s.data_dir):
        s.problems.append(f"mod_data_dir ({s.data_dir}) must not be the server folder or a folder that "
                          "contains it.")
    if _inside(s.data_dir, Path(cfg.backups_dir)) or _inside(Path(cfg.backups_dir), s.data_dir):
        s.problems.append(f"mod_data_dir ({s.data_dir}) must not be inside backups_dir "
                          "(the Server Manager's backups) or contain it.")

    detected_loader, detected_mc, evidence = detect_platform(s.server_dir)
    if cfg.mod_loader:
        s.loader, s.loader_from = cfg.mod_loader.strip().lower(), "config.json"
        if s.loader not in SUPPORTED_LOADERS:
            s.install_problems.append(f"mod_loader '{cfg.mod_loader}' in config.json is not one of: "
                                      f"{', '.join(SUPPORTED_LOADERS)}.")
        elif detected_loader and detected_loader != s.loader:
            s.notes.append(f"config.json says mod_loader={s.loader}, but the server folder looks like "
                           f"{detected_loader}. Using config.json.")
    elif detected_loader:
        s.loader, s.loader_from = detected_loader, "detected"
    else:
        s.install_problems.append("Can't tell which mod loader the server uses. Set mod_loader in "
                                  'config.json (e.g. "fabric").')
    if cfg.minecraft_version:
        s.mc_version, s.mc_from = cfg.minecraft_version.strip(), "config.json"
        if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.+_-]*", s.mc_version):
            s.install_problems.append(f"minecraft_version '{cfg.minecraft_version}' in config.json looks wrong "
                                      '(example: "1.20.1").')
    elif detected_mc:
        s.mc_version, s.mc_from = detected_mc, "detected"
    else:
        s.install_problems.append("Can't tell the server's Minecraft version. Set minecraft_version in "
                                  'config.json (e.g. "1.20.1").')
    if evidence:
        s.notes.append("Detected from: " + "; ".join(evidence))
    return s


# =====================================================================
# 2. DETECTION (loader + Minecraft version from the server folder)
# =====================================================================

def _subdirs(path: Path) -> list:
    try:
        return sorted(p.name for p in path.iterdir() if p.is_dir())
    except OSError:
        return []


def detect_platform(server_dir: Path) -> tuple:
    """Return (loader, minecraft_version, evidence). "" means "can't tell".

    Only clear evidence counts. If two loaders or two Minecraft versions are
    found (e.g. left over from an upgrade), the answer is "" and the user is
    asked to set it in config.json - a wrong guess would allow wrong mods.
    """
    libs = server_dir / "libraries"
    loaders, mcs, evidence = set(), set(), []
    # Fabric: .fabric/server/fabric-loader-server-<loader>-minecraft-<mc>.jar
    try:
        for f in sorted((server_dir / ".fabric" / "server").glob("fabric-loader-server-*-minecraft-*.jar")):
            m = re.fullmatch(r"fabric-loader-server-.+-minecraft-(.+)\.jar", f.name)
            if m:
                loaders.add("fabric")
                mcs.add(m.group(1))
                evidence.append(f".fabric/server/{f.name}")
    except OSError:
        pass
    if (libs / "net" / "fabricmc" / "fabric-loader").is_dir():
        loaders.add("fabric")
    if (libs / "org" / "quiltmc" / "quilt-loader").is_dir():
        loaders.discard("fabric")  # Quilt servers also carry Fabric libraries
        loaders.add("quilt")
        evidence.append("libraries/org/quiltmc/quilt-loader")
    for name in _subdirs(libs / "net" / "minecraftforge" / "forge"):  # <mc>-<forge version>
        loaders.add("forge")
        mcs.add(name.split("-")[0])
        evidence.append(f"libraries/net/minecraftforge/forge/{name}")
    for sub in ("neoforge", "forge"):  # net/neoforged/forge = NeoForge for 1.20.1
        names = _subdirs(libs / "net" / "neoforged" / sub)
        if names:
            loaders.add("neoforge")
            evidence.append(f"libraries/net/neoforged/{sub}/{names[-1]}")
            if sub == "forge":
                mcs.update(n.split("-")[0] for n in names)
    if loaders & {"forge", "neoforge"}:
        mcs.update(n.split("-")[0] for n in _subdirs(libs / "net" / "minecraft" / "server"))
    if loaders & {"fabric", "quilt"} and not mcs:
        found = [n for n in _subdirs(server_dir / "versions")
                 if any((server_dir / "versions" / n).glob("*.jar"))]
        mcs.update(found)
        evidence += [f"versions/{n}" for n in found]
    loader = loaders.pop() if len(loaders) == 1 else ""
    mc = mcs.pop() if len(mcs) == 1 else ""
    return loader, mc, evidence


# =====================================================================
# 3. JAR INFO
# =====================================================================

@dataclass
class ModInfo:
    id: str
    version: str = ""
    name: str = ""
    loader: str = ""                # which metadata file it came from
    environment: str = "*"          # "*", "client" or "server"
    depends: dict = field(default_factory=dict)   # mod id -> list of version ranges
    breaks: dict = field(default_factory=dict)    # mod id -> list of version ranges
    provides: list = field(default_factory=list)
    nested: bool = False            # inside another jar (Fabric jar-in-jar, Forge jarjar)
    maven_ranges: bool = False      # Forge/NeoForge style ranges: [1.0,2.0)


@dataclass
class JarInfo:
    filename: str
    path: Path
    size: int
    mtime_ns: int
    sha1: str
    loaders: list = field(default_factory=list)  # loaders it has metadata for
    mods: list = field(default_factory=list)     # ModInfo, top-level first
    error: str = ""

    def top_mods(self, loader: str = "") -> list:
        mods = [m for m in self.mods if not m.nested]
        if loader:
            fitting = [m for m in mods if m.loader in _metadata_for(loader)]
            return fitting or mods
        return mods

    @property
    def title(self) -> str:
        top = self.top_mods()
        return top[0].name or top[0].id if top else self.filename

    @property
    def version(self) -> str:
        top = self.top_mods()
        return top[0].version if top else ""


def _metadata_for(loader: str) -> tuple:
    """Which metadata files a server loader reads."""
    return {"fabric": ("fabric",), "quilt": ("quilt", "fabric"), "forge": ("forge",),
            "neoforge": ("neoforge", "forge")}.get(loader, (loader,))


def sha1_file(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _as_list(value) -> list:
    if value is None:
        return ["*"]
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(v) for v in value if isinstance(v, (str, int, float))] or ["*"]
    return ["*"]


def _parse_fabric(data: bytes, nested: bool, zf_reader, depth: int) -> list:
    j = json.loads(data.decode("utf-8-sig", errors="replace"), strict=False)
    if not isinstance(j, dict) or not j.get("id"):
        return []
    deps = j.get("depends") if isinstance(j.get("depends"), dict) else {}
    brk = j.get("breaks") if isinstance(j.get("breaks"), dict) else {}
    mod = ModInfo(id=str(j["id"]), version=str(j.get("version", "")), name=str(j.get("name", "") or ""),
                  loader="fabric", environment=str(j.get("environment", "*") or "*"),
                  depends={str(k): _as_list(v) for k, v in deps.items()},
                  breaks={str(k): _as_list(v) for k, v in brk.items()},
                  provides=[str(p) for p in j.get("provides", []) if isinstance(p, str)], nested=nested)
    out = [mod]
    if depth < 3:
        for entry in j.get("jars", []) or []:
            if isinstance(entry, dict) and entry.get("file"):
                out += _nested_jar(zf_reader, entry["file"], depth)
    return out


def _parse_quilt(data: bytes, nested: bool, zf_reader, depth: int) -> list:
    j = json.loads(data.decode("utf-8-sig", errors="replace"), strict=False)
    ql = j.get("quilt_loader") if isinstance(j, dict) else None
    if not isinstance(ql, dict) or not ql.get("id"):
        return []

    def deps(items) -> dict:
        out = {}
        for d in items or []:
            if isinstance(d, str):
                out[d] = ["*"]
            elif isinstance(d, dict) and d.get("id") and not d.get("optional"):
                v = d.get("versions", "*")
                out[str(d["id"])] = _as_list(v) if isinstance(v, (str, list)) else ["*"]
        return out

    meta = ql.get("metadata") if isinstance(ql.get("metadata"), dict) else {}
    mod = ModInfo(id=str(ql["id"]), version=str(ql.get("version", "")), name=str(meta.get("name", "") or ""),
                  loader="quilt", depends=deps(ql.get("depends")), breaks=deps(ql.get("breaks")),
                  provides=[p if isinstance(p, str) else str(p.get("id", "")) for p in ql.get("provides", [])
                            if isinstance(p, (str, dict))], nested=nested)
    env = (j.get("minecraft") or {}).get("environment", "*") if isinstance(j.get("minecraft"), dict) else "*"
    mod.environment = "client" if env == "client" else ("server" if env == "dedicated_server" else "*")
    out = [mod]
    if depth < 3:
        for entry in ql.get("jars", []) or []:
            if isinstance(entry, str):
                out += _nested_jar(zf_reader, entry, depth)
    return out


def _mini_toml(text: str) -> dict:
    """Very small TOML reader for mods.toml (used if tomllib is missing or the
    file has a mistake tomllib rejects). Handles [table], [[array]], key = value."""
    root: dict = {}
    cur = root
    in_multiline = None
    for raw in text.splitlines():
        line = raw.strip()
        if in_multiline:
            if in_multiline in line:
                in_multiline = None
            continue
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"\[\[\s*([^\]]+?)\s*\]\]", line)
        if m:
            parts = [p.strip().strip('"') for p in m.group(1).split(".")]
            node = root
            for p in parts[:-1]:
                node = node.setdefault(p, {})
            arr = node.setdefault(parts[-1], [])
            cur = {}
            if isinstance(arr, list):
                arr.append(cur)
            continue
        m = re.fullmatch(r"\[\s*([^\]]+?)\s*\]", line)
        if m:
            cur = root
            for p in [p.strip().strip('"') for p in m.group(1).split(".")]:
                cur = cur.setdefault(p, {})
            continue
        m = re.match(r'^([A-Za-z0-9_\-."]+)\s*=\s*(.*)$', line)
        if not m or not isinstance(cur, dict):
            continue
        key, value = m.group(1).strip('"'), m.group(2).strip()
        for q in ('"""', "'''"):
            if value.startswith(q):
                if value.count(q) < 2:
                    in_multiline = q
                value = ""
        if value.startswith('"'):
            end = value.find('"', 1)
            value = value[1:end] if end > 0 else value[1:]
        elif value.startswith("'"):
            end = value.find("'", 1)
            value = value[1:end] if end > 0 else value[1:]
        else:
            value = value.split("#", 1)[0].strip()
            if value in ("true", "false"):
                value = value == "true"
        cur[key] = value
    return root


def _parse_mods_toml(data: bytes, loader: str, nested: bool, manifest_version: str) -> list:
    text = data.decode("utf-8-sig", errors="replace")
    t = None
    if tomllib is not None:
        try:
            t = tomllib.loads(text)
        except Exception:
            t = None
    if t is None:
        t = _mini_toml(text)
    all_deps = t.get("dependencies") if isinstance(t.get("dependencies"), dict) else {}
    out = []
    for m in t.get("mods") or []:
        if not isinstance(m, dict) or not m.get("modId"):
            continue
        mid = str(m["modId"])
        version = str(m.get("version", "") or "")
        if "${" in version:
            version = manifest_version or ""
        mod = ModInfo(id=mid, version=version, name=str(m.get("displayName", "") or ""), loader=loader,
                      nested=nested, maven_ranges=True)
        for d in all_deps.get(mid) or []:
            if not isinstance(d, dict) or not d.get("modId"):
                continue
            side = str(d.get("side", "BOTH")).upper()
            if side == "CLIENT":
                continue  # not needed on a server
            kind = str(d.get("type", "")).lower()
            if not kind:
                kind = "required" if d.get("mandatory", False) is True else "optional"
            rng = [str(d.get("versionRange", "*") or "*")]
            if kind == "required":
                mod.depends[str(d["modId"])] = rng
            elif kind == "incompatible":
                mod.breaks[str(d["modId"])] = rng
        out.append(mod)
    return out


def _manifest_version(zf: zipfile.ZipFile) -> str:
    try:
        text = zf.read("META-INF/MANIFEST.MF").decode("utf-8", errors="replace")
    except KeyError:
        return ""
    m = re.search(r"^Implementation-Version:\s*(\S+)", text, re.M)
    return m.group(1) if m else ""


def _nested_jar(zf_reader, inner: str, depth: int) -> list:
    """Mods inside a jar-in-jar (Fabric 'jars', Forge jarjar)."""
    try:
        data = zf_reader(inner)
        with zipfile.ZipFile(io.BytesIO(data)) as nz:
            mods, _ = _read_metadata(nz, nested=True, depth=depth + 1)
            return mods
    except Exception:
        return []


def _read_metadata(zf: zipfile.ZipFile, nested: bool = False, depth: int = 0) -> tuple:
    """Return (mods, loaders) from every metadata file in an open jar."""
    names = set(zf.namelist())
    mods, loaders = [], []
    if "fabric.mod.json" in names:
        found = _parse_fabric(zf.read("fabric.mod.json"), nested, zf.read, depth)
        if found:
            mods += found
            loaders.append("fabric")
    if "quilt.mod.json" in names:
        found = _parse_quilt(zf.read("quilt.mod.json"), nested, zf.read, depth)
        if found:
            mods += found
            loaders.append("quilt")
    mf_version = ""
    for meta, loader in (("META-INF/neoforge.mods.toml", "neoforge"), ("META-INF/mods.toml", "forge")):
        if meta in names:
            mf_version = mf_version or _manifest_version(zf)
            found = _parse_mods_toml(zf.read(meta), loader, nested, mf_version)
            if loader == "forge" and any("neoforge" in m.depends for m in found):
                for m in found:  # NeoForge 1.20.2-1.20.4 still used mods.toml
                    m.loader = "neoforge"
                loader = "neoforge"
            if found:
                mods += found
                loaders.append(loader)
    if depth < 3 and "META-INF/jarjar/metadata.json" in names:
        try:
            jj = json.loads(zf.read("META-INF/jarjar/metadata.json").decode("utf-8", errors="replace"))
            for entry in jj.get("jars", []):
                if isinstance(entry, dict) and entry.get("path"):
                    mods += _nested_jar(zf.read, entry["path"], depth)
        except (ValueError, KeyError, AttributeError):
            pass
    return mods, list(dict.fromkeys(loaders))


def read_jar(path: Path, filename: Optional[str] = None, sha1: Optional[str] = None) -> JarInfo:
    """Read one jar. Never raises: problems end up in JarInfo.error."""
    path = Path(path)
    st = path.stat()
    info = JarInfo(filename=filename or path.name, path=path, size=st.st_size, mtime_ns=st.st_mtime_ns,
                   sha1=sha1 or sha1_file(path))
    try:
        with zipfile.ZipFile(path) as zf:
            info.mods, info.loaders = _read_metadata(zf)
        if not info.mods:
            info.error = "no mod information found in this jar (not a mod, or an unknown loader)"
    except zipfile.BadZipFile:
        info.error = "not a valid jar/zip file (damaged?)"
    except Exception as e:  # damaged metadata - report, never crash
        info.error = f"could not read the mod information ({type(e).__name__}: {e})"
    return info


def validate_download(path: Path) -> None:
    """SAFETY: a download must be a complete, readable jar before it may be installed."""
    try:
        with zipfile.ZipFile(path) as zf:
            bad = zf.testzip()
    except (zipfile.BadZipFile, OSError, EOFError, ValueError, RuntimeError) as e:
        raise FileOpError(f"The downloaded file is not a valid jar ({e}). Discarded.") from None
    except Exception as e:  # zlib errors from damaged data
        raise FileOpError(f"The downloaded file is damaged ({e}). Discarded.") from None
    if bad is not None:
        raise FileOpError(f"The downloaded file is damaged ({bad}). Discarded.")


def is_mod_file(p: Path) -> bool:
    return p.suffix.lower() == ".jar" and not p.name.startswith(".") and p.is_file()


def scan_mods(mods_dir: Path, cache: dict) -> list:
    """Every *.jar directly in the mods folder (sub folders and other files are ignored).
    cache: {(name, size, mtime_ns): JarInfo} so unchanged jars are not read again."""
    out = []
    try:
        entries = sorted(mods_dir.iterdir(), key=lambda p: p.name.lower())
    except FileNotFoundError:
        return out
    except OSError as e:
        raise FileOpError(f"Cannot read the mods folder {mods_dir}: {e.strerror or e}") from None
    for p in entries:
        try:
            if not is_mod_file(p):
                continue
            st = p.stat()
            key = (p.name, st.st_size, st.st_mtime_ns)
            info = cache.get(key)
            if info is None:
                info = read_jar(p)
                cache[key] = info
            out.append(info)
        except OSError:
            continue  # vanished while listing
    return out


# =====================================================================
# 4. SMALL FILE HELPERS + MANIFEST
# =====================================================================

_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def safe_jar_name(name: str) -> bool:
    """SAFETY: a file name from the internet may only be a plain *.jar name
    (no folders, no '..', no characters Windows forbids)."""
    if not name or len(name) > 200 or not name.lower().endswith(".jar") or name.startswith("."):
        return False
    if any(c in name for c in '<>:"/\\|?*') or any(ord(c) < 32 for c in name):
        return False
    if name.endswith((" ", ".")) or name.split(".")[0].lower() in _RESERVED:
        return False
    return True


def read_json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def write_json_atomic(path: Path, data: dict) -> None:
    """Write JSON so that a crash leaves either the old or the new file, never half.

    SAFETY: never creates folders. The data folders are made once at startup, and
    only when every path in config.json checked out - a mistyped path must fail
    here (OSError), not become a new folder tree somewhere on the disk."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def copy_verified(src: Path, dst: Path, expected_sha1: str) -> None:
    """Copy src to a NEW file dst (never overwrites), force it to disk, and
    check the checksum. A bad copy is removed again."""
    h = hashlib.sha1()
    try:
        with open(src, "rb") as fi, open(dst, "xb") as fo:
            for chunk in iter(lambda: fi.read(1 << 20), b""):
                fo.write(chunk)
                h.update(chunk)
            fo.flush()
            os.fsync(fo.fileno())
    except FileExistsError:
        raise FileOpError(f"{dst.name} already exists - not overwriting it.") from None
    if h.hexdigest() != expected_sha1:
        try:
            dst.unlink()
        except OSError:
            pass
        raise FileOpError(f"Copy of {src.name} is not identical to the original (checksum).")
    shutil.copystat(src, dst, follow_symlinks=False)


def free_space_ok(folder: Path, needed: int) -> bool:
    probe = folder
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free >= needed + FREE_SPACE_MARGIN
    except OSError:
        return False


def load_manifest(settings: ModSettings) -> dict:
    """installed.json: what the Mod Manager installed (source, project, version).
    It is only advice: an entry counts only while a file with that name AND
    checksum exists (see manifest_entry_for)."""
    data = read_json(settings.manifest_path) or {}
    mods = data.get("mods")
    return mods if isinstance(mods, dict) else {}


def manifest_entry_for(manifest: dict, jar: JarInfo) -> Optional[dict]:
    e = manifest.get(os.path.normcase(jar.filename))
    return e if isinstance(e, dict) and e.get("sha1") == jar.sha1 else None


def update_manifest(settings: ModSettings, added: list, removed_names: list) -> None:
    mods = load_manifest(settings)
    for name in removed_names:
        mods.pop(os.path.normcase(name), None)
    for entry in added:
        mods[os.path.normcase(entry["file"])] = entry
    write_json_atomic(settings.manifest_path, {"version": 1, "mods": mods})


def cleanup_staging(settings: ModSettings) -> int:
    """Delete leftovers in the staging folder (unfinished *.part downloads and
    verified downloads that were never installed). Only our own file types."""
    n = 0
    try:
        for p in settings.staging_dir.iterdir():
            if p.is_file() and p.suffix in (".part", ".jar"):
                try:
                    p.unlink()
                    n += 1
                except OSError:
                    pass
    except OSError:
        pass
    return n


# =====================================================================
# 5. SAFE OPERATIONS (journal + backups + rollback)
# =====================================================================

@dataclass
class AddFile:
    name: str        # final name in the mods folder
    sha1: str
    source: Path     # verified file in the staging folder
    size: int = 0


@dataclass
class RemoveFile:
    name: str        # file in the mods folder that will leave it (removed or replaced)
    sha1: str        # the checksum the user confirmed
    size: int = 0


def pending_journal(settings: ModSettings) -> Optional[dict]:
    """The journal of an operation that did not finish (crash, power cut), or None."""
    if not settings.journal_path.exists():
        return None
    return read_json(settings.journal_path) or {"op": "unknown", "broken": True}


def apply_changes(settings: ModSettings, op: str, add: list, remove: list,
                  verify_server: Callable[[bool], None], progress: Callable[[str], None] = lambda s: None) -> str:
    """Make one change to the mods folder (see the SAFETY notes at the top).

    The caller must hold the ServerFilesLock. verify_server(thorough) raises
    FileOpError if the server is (or may be) running. Returns the backup folder
    used (or ""). Raises FileOpError; the mods folder is then as before.
    """
    mods = settings.mods_dir
    if settings.problems:
        raise FileOpError("Mod changes are disabled: " + " ".join(settings.problems))
    if pending_journal(settings) is not None:
        raise FileOpError("An earlier mod operation was interrupted. Use 'Recover' first. Nothing was changed.")
    verify_server(True)
    # ---- b. check everything before touching anything ----
    progress("checking files")
    leaving = {os.path.normcase(r.name) for r in remove}
    for r in remove:
        p = mods / r.name
        if not safe_jar_name(r.name) or not p.is_file() or sha1_file(p) != r.sha1:
            raise FileOpError(f"{r.name} has changed or disappeared since you confirmed. "
                              "Nothing was changed. Refresh and try again.")
    for a in add:
        if not safe_jar_name(a.name):
            raise FileOpError(f"Refusing unsafe file name {a.name!r}. Nothing was changed.")
        if (mods / a.name).exists() and os.path.normcase(a.name) not in leaving:
            raise FileOpError(f"{a.name} already exists in the mods folder and was not confirmed as a "
                              "replacement. Nothing was changed.")
        if not a.source.is_file() or sha1_file(a.source) != a.sha1:
            raise FileOpError(f"The downloaded file for {a.name} is missing or damaged. Nothing was changed.")
    if len({os.path.normcase(a.name) for a in add}) != len(add):
        raise FileOpError("Two new files have the same name. Nothing was changed.")
    if add and not mods.exists():
        mods.mkdir()  # validated in build_settings: inside the server folder
    need_mods = sum(a.source.stat().st_size for a in add)
    need_backup = sum((mods / r.name).stat().st_size for r in remove)
    if not free_space_ok(mods, need_mods) or not free_space_ok(settings.backups_dir, need_backup):
        raise FileOpError("Not enough free disk space for this change (new files + backups). "
                          "Nothing was changed.")
    # ---- c. journal ----
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S") + f"-{op}"
    backup_dir = settings.backups_dir / stamp
    while backup_dir.exists():
        stamp += "x"
        backup_dir = settings.backups_dir / stamp
    token = uuid.uuid4().hex[:12]
    journal = {
        "version": 1, "op": op, "id": stamp, "started": datetime.now().isoformat(timespec="seconds"),
        "pid": os.getpid(), "mods_dir": str(mods), "backup_dir": str(backup_dir),
        "add": [{"name": a.name, "sha1": a.sha1, "temp": f"{TEMP_PREFIX}{token}-{i}{TEMP_SUFFIX}"}
                for i, a in enumerate(add)],
        "remove": [{"name": r.name, "sha1": r.sha1, "backup": str(backup_dir / r.name)} for r in remove],
    }
    write_json_atomic(settings.journal_path, journal)
    try:
        # ---- d. backups + temporary copies ----
        if remove:
            backup_dir.mkdir(parents=True)
        for r in remove:
            progress(f"backing up {r.name}")
            copy_verified(mods / r.name, backup_dir / r.name, r.sha1)
        for a, j in zip(add, journal["add"]):
            progress(f"copying {a.name}")
            copy_verified(a.source, mods / j["temp"], a.sha1)
        # ---- e. the switch ----
        verify_server(False)  # last check: nobody started the server meanwhile
        progress("switching files")
        adding = {os.path.normcase(a.name) for a in add}
        for r in remove:
            if os.path.normcase(r.name) in adding:
                continue  # replaced in place by os.replace below (atomic)
            p = mods / r.name
            if sha1_file(p) != r.sha1:
                raise FileOpError(f"{r.name} changed during the operation.")
            p.unlink()
        for j in journal["add"]:
            target = mods / j["name"]
            if target.exists() and os.path.normcase(j["name"]) not in leaving:
                raise FileOpError(f"{j['name']} appeared in the mods folder during the operation.")
            os.replace(mods / j["temp"], target)
        # ---- f. verify ----
        for j in journal["add"]:
            if sha1_file(mods / j["name"]) != j["sha1"]:
                raise FileOpError(f"{j['name']} is not correct after installing.")
        for r in remove:
            if os.path.normcase(r.name) not in adding and (mods / r.name).exists():
                raise FileOpError(f"{r.name} is still there after removing.")
        # The change is complete and verified: a crash from now on must NOT undo it.
        journal["state"] = "done"
        write_json_atomic(settings.journal_path, journal)
    except BaseException as e:
        problems = rollback(journal)
        if not problems:
            _remove_journal(settings)
            reason = str(e) if isinstance(e, (FileOpError, OSError)) else f"{type(e).__name__}: {e}"
            raise FileOpError(f"The operation failed and was undone - the mods folder is as before. "
                              f"Reason: {reason}") from None
        raise FileOpError("The operation failed AND could not be fully undone: " + " ".join(problems) +
                          f" The journal was kept in {settings.journal_path}; backups are in {backup_dir}.") from None
    return str(backup_dir) if remove else ""


def finish_changes(settings: ModSettings) -> None:
    """Call after apply_changes() and the manifest update: the operation is complete."""
    _remove_journal(settings)


def _remove_journal(settings: ModSettings) -> None:
    try:
        settings.journal_path.unlink()
    except FileNotFoundError:
        pass


def rollback(journal: dict) -> list:
    """Put the mods folder back as it was before the journaled operation.
    Safe to run more than once. Returns a list of problems ([] = fully undone).

    SAFETY: a file is only deleted if it is our temporary file, or if its
    checksum proves it is the new file this operation added.
    """
    problems = []
    try:
        mods = Path(journal["mods_dir"])
        adds = list(journal.get("add") or [])
        removes = list(journal.get("remove") or [])
    except (KeyError, TypeError):
        return ["The journal is damaged; check the mods folder by hand."]
    leaving = {os.path.normcase(r["name"]): r for r in removes}

    def restore(r: dict, target: Path) -> None:
        backup = Path(r["backup"])
        if not backup.is_file() or sha1_file(backup) != r["sha1"]:
            problems.append(f"Could not restore {r['name']}: its backup is missing or damaged ({backup}).")
            return
        tmp = mods / f"{TEMP_PREFIX}restore-{uuid.uuid4().hex[:12]}{TEMP_SUFFIX}"
        copy_verified(backup, tmp, r["sha1"])
        os.replace(tmp, target)

    for a in adds:
        try:
            temp = mods / a["temp"]
            if temp.exists():
                temp.unlink()
            final = mods / a["name"]
            if final.is_file() and sha1_file(final) == a["sha1"]:
                old = leaving.get(os.path.normcase(a["name"]))
                if old is not None:
                    restore(old, final)  # same name: put the old content back
                else:
                    final.unlink()       # a file this operation added
        except (OSError, FileOpError) as e:
            problems.append(f"Could not undo {a.get('name')}: {e}")
    for r in removes:
        try:
            p = mods / r["name"]
            if p.is_file():
                if sha1_file(p) != r["sha1"]:
                    problems.append(f"{r['name']} has unexpected content; it was left alone.")
            else:
                restore(r, p)
        except (OSError, FileOpError) as e:
            problems.append(f"Could not restore {r.get('name')}: {e}")
    return problems


def recover(settings: ModSettings) -> str:
    """Undo an interrupted operation (caller holds the lock, server checked)."""
    journal = pending_journal(settings)
    if journal is None:
        return "Nothing to recover."
    if journal.get("broken"):
        raise FileOpError(f"The journal {settings.journal_path} is damaged. Check the mods folder by "
                          "hand (backups are in the mod backups folder), then delete the journal.")
    if journal.get("state") == "done":
        _remove_journal(settings)
        return (f"The last '{journal.get('op')}' ({journal.get('started', '?')}) had finished and was "
                "verified before the program closed. Nothing needed to be undone.")
    problems = rollback(journal)
    if problems:
        raise FileOpError("Recovery incomplete: " + " ".join(problems))
    _remove_journal(settings)
    return (f"The interrupted '{journal.get('op')}' from {journal.get('started', '?')} was undone. "
            "The mods folder is as it was before it.")


# =====================================================================
# 6. SERVER LOG (problems that only show up when the server starts)
# =====================================================================

MAX_LOG_FINDINGS = 150
LOG_PATTERNS = [  # (regex, level) - level "error", "warn" or "info"; the FIRST matching rule wins
    # Soft notices first - they don't stop the server: optional ("recommends"/"suggests")
    # dependencies, and client-only classes a dedicated server doesn't have (a WARN line).
    (r"\b(recommends|suggests)\b.*\b(which is missing|is not installed)\b|\b(recommends|suggests) "
     r"(any version|version)", "warn"),
    (r"/WARN\]:? .*(Error loading class|ClassNotFoundException)", "warn"),
    (r"Incompatible mods? found|Mod resolution failed|Mod resolution encountered", "error"),
    (r"requires (any version|version|mod)|is incompatible with|which is missing|Install \S.*, (any )?version", "error"),
    (r"Remove mod '|Replace mod '|Install mod '", "error"),
    (r"[Dd]uplicate mods?\b|Found duplicate", "error"),
    (r"Missing or unsupported mandatory dependencies|Mod .* requires .* or above", "error"),
    (r"ModLoadingException|LoadingFailedException|Failed to (load|create) mod", "error"),
    (r"needs language provider|is not a valid mod file|Unsupported class file major version", "error"),
    (r"Mixin apply (for mod \S+ )?failed|MixinApplyError|MixinTransformerError|InvalidMixinException", "error"),
    (r"NoClassDefFoundError|ClassNotFoundException|NoSuchMethodError|NoSuchFieldError", "error"),
    (r"Minecraft Crash Report|This crash report has been saved|Suspected Mods?:", "error"),
    (r"Loading \d+ mods|Found \d+ mods", "info"),
    (r"(/WARN\]|\[WARN\]).*\b(mod|mixin)\b.*(incompatib|outdated|not found|missing)", "warn"),
]
_LOG_RES = [(re.compile(p, re.I), lvl) for p, lvl in LOG_PATTERNS]


def analyze_server_log(server_dir: Path) -> dict:
    """Find mod-loading problems in logs/latest.log and the newest crash report."""
    result = {"log": None, "log_time": None, "findings": [], "crash": None, "crash_time": None}
    log = server_dir / "logs" / "latest.log"
    if log.is_file():
        result["log"], result["log_time"] = log, log.stat().st_mtime
        result["findings"] = _scan_text(log)
    crashes = []
    try:
        crashes = sorted((p for p in (server_dir / "crash-reports").iterdir() if p.is_file()),
                         key=lambda p: p.stat().st_mtime)
    except OSError:
        pass
    if crashes:
        newest = crashes[-1]
        result["crash"], result["crash_time"] = newest, newest.stat().st_mtime
        result["crash_findings"] = _scan_text(newest, limit=40)
    return result


def _scan_text(path: Path, limit: int = MAX_LOG_FINDINGS) -> list:
    findings, seen = [], set()
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - (4 << 20)))  # the last 4 MB are enough
            text = f.read().decode("utf-8", errors="replace")
    except OSError:
        return findings
    for no, line in enumerate(text.splitlines(), 1):
        for rx, lvl in _LOG_RES:
            if rx.search(line):
                key = line.strip()[:300]
                if key not in seen:
                    seen.add(key)
                    findings.append((no, lvl, key))
                break
        if len(findings) >= limit:
            break
    return findings


def fmt_time(epoch: Optional[float]) -> str:
    return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M:%S") if epoch else "-"


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def epoch() -> float:
    return time.time()
