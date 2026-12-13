"""
Server1-Installer - import a server from a .zip
===============================================

What this does:
    1. INSPECT  - reads the zip's table of contents (nothing is extracted yet):
                  refuses unsafe or unusable zips with a clear reason, and finds the
                  folder inside the zip that IS the server (the zip may contain the
                  server directly, or one folder deeper, or an old Server1 package
                  with manager/ + SV/SV1/).
    2. EXTRACT  - unpacks only that server folder, safely, into the new
                  installation's server/ folder (CRC-checked by zipfile while reading).
    3. DETECT   - works out the server software, Minecraft version and the java
                  arguments that start it.

SAFETY:
    * Entries with absolute paths, drive letters, '..' or ':' are refused
      ("zip slip": they could write outside the target folder).
    * Password-protected zips, symbolic links and compression methods Python can't
      read are refused before anything is written.
    * Free disk space is checked first. Everything is unpacked into the installer's
      staging folder, so a failure leaves nothing half-imported.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable, Optional

import server_manager as sm   # long_path()
import mod_files as mf        # detect_platform()

DISK_MARGIN = 512 << 20


class ImportProblem(Exception):
    """The zip can't be imported. The message is meant for the user."""


@dataclass
class ZipPlan:
    zip_path: Path
    prefix: str                       # folder inside the zip that is the server ("" = zip root)
    members: list                     # ZipInfo under prefix (files only)
    total_bytes: int
    notes: list = field(default_factory=list)


def _norm(name: str) -> str:
    return name.replace("\\", "/")


def _unsafe(name: str) -> bool:
    """True for paths that could write outside the target folder."""
    n = _norm(name)
    parts = PurePosixPath(n).parts
    return n.startswith("/") or re.match(r"^[A-Za-z]:", n) is not None or ".." in parts or ":" in n


def _bad_windows_name(name: str) -> bool:
    """Names Windows can't store as written (trailing dot or space in a part)."""
    return any(p != p.rstrip(" .") for p in PurePosixPath(_norm(name)).parts)


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(info.external_attr >> 16)


# Things that show "this folder is a Minecraft server" and how strongly.
def _score(files: set, dirs: set, d: str) -> float:
    def has(name):
        return f"{d}{name}" in files

    def has_dir(name):
        return f"{d}{name}/" in dirs

    score = 0.0
    if has("server.properties"):
        score += 3
    if has("eula.txt"):
        score += 2
    if has("run.bat") or has("run.sh") or has("user_jvm_args.txt"):
        score += 2
    if any(f.startswith(d) and "/" not in f[len(d):] and f.endswith(".jar") for f in files):
        score += 2
    if any(f.startswith(d) and f.endswith("/level.dat") and f[len(d):].count("/") == 1 for f in files):
        score += 3
    for sub in ("libraries", "mods", "plugins", "config", "world"):
        if has_dir(sub):
            score += 0.5
    return score


def inspect(zip_path: Path) -> ZipPlan:
    """Check the zip and find the server folder in it. Raises ImportProblem."""
    zip_path = Path(zip_path)
    if not zip_path.is_file():
        raise ImportProblem(f"File not found: {zip_path}")
    if not zipfile.is_zipfile(zip_path):
        raise ImportProblem(f"{zip_path.name} is not a zip file (or it is damaged). Only .zip is supported; "
                            "a .rar or .7z must be re-packed as .zip first.")
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, OSError, ValueError) as e:
        raise ImportProblem(f"{zip_path.name} can't be read: {e}") from None
    if not infos:
        raise ImportProblem(f"{zip_path.name} is empty.")
    files, dirs = set(), set()
    for info in infos:
        name = _norm(info.filename)
        if _unsafe(name):
            raise ImportProblem(f"{zip_path.name} contains an unsafe path ({info.filename!r}) that could write "
                                "outside the server folder. Nothing was imported.")
        if _bad_windows_name(name):
            raise ImportProblem(f"{zip_path.name} contains a file name Windows can't store ({info.filename!r}: "
                                "it ends with a dot or a space). Rename it in the zip, then import again.")
        if info.flag_bits & 0x1:
            raise ImportProblem(f"{zip_path.name} is password-protected. Unpack it yourself and zip it again "
                                "without a password.")
        if _is_symlink(info):
            raise ImportProblem(f"{zip_path.name} contains a symbolic link ({info.filename}). "
                                "This is not supported, nothing was imported.")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2,
                                      zipfile.ZIP_LZMA):
            raise ImportProblem(f"{zip_path.name} uses a compression method Python can't unpack "
                                f"(method {info.compress_type}, e.g. Deflate64 from 7-Zip). Re-create the zip "
                                "with Windows (right-click > Send to > Compressed folder) or 7-Zip using 'Deflate'.")
        if info.is_dir():
            dirs.add(name if name.endswith("/") else name + "/")
        else:
            files.add(name)
            parts = name.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                dirs.add("/".join(parts[:i]) + "/")
    # A modpack export is NOT a server: it has no server jar, only a recipe for a launcher.
    if "modrinth.index.json" in files or ("manifest.json" in files and "overrides/" in dirs):
        raise ImportProblem(f"{zip_path.name} is a modpack export for a game launcher (CurseForge/Modrinth), "
                            "not a server. Download the modpack's SERVER pack (or 'server files') and import that.")
    candidates = [""] + sorted(dirs)
    scored = [(d, _score(files, dirs, d)) for d in candidates]
    scored = [(d, s) for d, s in scored if s >= 2]
    if not scored:
        raise ImportProblem(f"{zip_path.name} does not look like a Minecraft server: no server.properties, "
                            "server jar, start script or world was found in it.")
    best = max(s for _, s in scored)
    top = [d for d, s in scored if s >= max(best - 1, 4) or s == best]
    top.sort(key=lambda d: (-dict(scored)[d], d.count("/")))
    choice = top[0]
    # Two separate servers in one zip (neither inside the other)?
    others = [d for d in top[1:] if not d.startswith(choice) and not choice.startswith(d)
              and dict(scored)[d] >= 4]
    if others:
        raise ImportProblem(f"{zip_path.name} contains more than one server ({choice or '(zip root)'} and "
                            f"{others[0]}). Zip one server at a time and import each one separately.")
    members = [i for i in infos if not i.is_dir() and _norm(i.filename).startswith(choice)]
    total = sum(i.file_size for i in members)
    plan = ZipPlan(zip_path, choice, members, total)
    if choice:
        plan.notes.append(f"The server files are in the folder '{choice.rstrip('/')}' inside the zip; "
                          "only that folder is imported.")
    skipped = sum(1 for f in files if not f.startswith(choice))
    if skipped:
        plan.notes.append(f"{skipped} file(s) outside the server folder are not imported "
                          "(e.g. an old manager folder or backups).")
    return plan


def extract(plan: ZipPlan, dest: Path, progress: Optional[Callable[[int, int], None]] = None) -> int:
    """Unpack the server folder of the zip into dest (must be empty or missing). Returns the file count."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    if any(dest.iterdir()):
        raise ImportProblem(f"Internal error: {dest} is not empty. Nothing was imported.")
    free = shutil.disk_usage(dest).free
    if free < plan.total_bytes + DISK_MARGIN:
        gb = 1 << 30
        raise ImportProblem(f"Not enough free disk space: the server needs {plan.total_bytes / gb:.1f} GB "
                            f"(+0.5 GB margin), only {free / gb:.1f} GB are free.")
    done, count = 0, 0
    try:
        with zipfile.ZipFile(plan.zip_path) as zf:
            for info in plan.members:
                rel = _norm(info.filename)[len(plan.prefix):]
                if not rel:
                    continue
                target = dest.joinpath(*rel.split("/"))
                os.makedirs(sm.long_path(target.parent), exist_ok=True)
                with zf.open(info) as src, open(sm.long_path(target), "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
                try:
                    t = __import__("time").mktime(info.date_time + (0, 0, -1))
                    os.utime(sm.long_path(target), (t, t))
                except (OverflowError, ValueError, OSError):
                    pass
                done += info.file_size
                count += 1
                if progress:
                    progress(done, plan.total_bytes)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, OSError, NotImplementedError,
            RuntimeError) as e:
        raise ImportProblem(f"Unpacking failed ({e}). The zip may be damaged. Nothing was imported.") from None
    return count


# =====================================================================
# DETECT what kind of server it is
# =====================================================================

@dataclass
class Detection:
    software: str = ""             # vanilla/paper/purpur/fabric/quilt/forge/neoforge or ""
    minecraft_version: str = ""
    java_tail: Optional[list] = None
    jar_candidates: list = field(default_factory=list)
    max_ram_gb: Optional[int] = None
    evidence: list = field(default_factory=list)
    problems: list = field(default_factory=list)


def jar_version_json(jar: Path) -> dict:
    """Vanilla server jars (1.14+) contain version.json with the Minecraft version."""
    try:
        with zipfile.ZipFile(jar) as zf:
            if "version.json" in zf.namelist():
                return json.loads(zf.read("version.json").decode("utf-8", errors="replace"))
    except (zipfile.BadZipFile, OSError, ValueError, KeyError):
        pass
    return {}


def _xmx_from_text(text: str) -> Optional[int]:
    m = re.search(r"-Xmx(\d+)([GgMm])", text)
    if not m:
        return None
    n = int(m.group(1))
    return max(1, n // 1024) if m.group(2).lower() == "m" else n


PAPER_LIKE = re.compile(r"^(paper|purpur|folia|pufferfish)-(\d+(?:\.\d+)+)(?:-.*)?\.jar$", re.I)


def detect(server_dir: Path) -> Detection:
    """Work out the software, Minecraft version and start arguments of a server folder."""
    from software import java_args_from_run_script  # same parser as for fresh Forge installs
    d = Detection()
    root_jars = sorted(p.name for p in server_dir.glob("*.jar") if p.is_file())
    d.jar_candidates = [j for j in root_jars if "installer" not in j.lower()]

    loader, mc, evidence = mf.detect_platform(server_dir)
    d.evidence += evidence
    if loader:
        d.software = loader
    if mc:
        d.minecraft_version = mc

    # 1. Forge / NeoForge (and anything else) with a run script holding @argument files
    tail = java_args_from_run_script(server_dir)
    if tail and any(a.startswith("@") for a in tail):
        d.java_tail = tail
        d.evidence.append("run.bat / run.sh")
    # 2. Fabric / Quilt launchers
    for launcher, kind in (("quilt-server-launch.jar", "quilt"), ("fabric-server-launch.jar", "fabric")):
        if d.java_tail is None and launcher in root_jars:
            d.java_tail = ["-jar", launcher, "nogui"]
            d.software = d.software or kind
            d.evidence.append(launcher)
    # 3. Paper-like jars
    for j in d.jar_candidates:
        m = PAPER_LIKE.match(j)
        if m:
            d.software = d.software or m.group(1).lower().replace("folia", "paper").replace("pufferfish", "paper")
            d.minecraft_version = d.minecraft_version or m.group(2)
            if d.java_tail is None:
                d.java_tail = ["-jar", j, "nogui"]
            d.evidence.append(j)
            break
    # 4. Legacy Forge jar (1.12-1.16): forge-<mc>-<ver>.jar
    if d.java_tail is None:
        forge = [j for j in d.jar_candidates if re.match(r"^forge-\d", j, re.I)]
        if forge:
            d.java_tail = ["-jar", forge[-1], "nogui"]
            d.software = d.software or "forge"
            m = re.match(r"^forge-(\d+\.\d+(?:\.\d+)?)-", forge[-1])
            if m:
                d.minecraft_version = d.minecraft_version or m.group(1)
    # 5. Vanilla server.jar (or minecraft_server.<v>.jar)
    vanilla = [j for j in d.jar_candidates if j.lower() == "server.jar" or j.lower().startswith("minecraft_server")]
    for j in vanilla:
        info = jar_version_json(server_dir / j)
        if info.get("id") and not d.minecraft_version:
            d.minecraft_version = str(info["id"])
            d.evidence.append(f"{j} (version.json)")
        m = re.match(r"minecraft_server\.(\d+(?:\.\d+)+)\.jar", j)
        if m and not d.minecraft_version:
            d.minecraft_version = m.group(1)
        if d.java_tail is None:
            d.java_tail = ["-jar", j, "nogui"]
            d.software = d.software or "vanilla"
    # 6. Only one jar left: it must be the server
    if d.java_tail is None and len(d.jar_candidates) == 1:
        d.java_tail = ["-jar", d.jar_candidates[0], "nogui"]
        d.evidence.append(f"{d.jar_candidates[0]} (the only jar)")
    if d.java_tail is None:
        if d.jar_candidates:
            d.problems.append("Several jar files and no start script were found, so it is not clear which one "
                              "starts the server: " + ", ".join(d.jar_candidates))
        else:
            d.problems.append("No server jar and no start script (run.bat) were found in the server folder.")
    # Memory the old start scripts used
    for name in ("user_jvm_args.txt", "run.bat", "start.bat", "Start.bat", "run.sh", "start.sh"):
        try:
            xmx = _xmx_from_text((server_dir / name).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if xmx:
            d.max_ram_gb = xmx
            break
    return d
