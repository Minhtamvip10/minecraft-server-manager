"""
Server1-Installer - Java
========================

What this does:
    * finds every Java on this PC (the Server1 runtime folder, JAVA_HOME, PATH and
      the usual install folders) and its major version;
    * picks the right one for a Minecraft server;
    * if none fits, downloads a portable Eclipse Temurin JRE (official Adoptium
      builds, checksum-verified) into <Server1>/runtime/temurin-<major>-jre.
      Nothing is installed into Windows: the runtime is just a folder, shared by
      every server that needs the same Java, and it moves with the Server1 folder.

Which Java fits:
    * the exact major version Minecraft asks for is always preferred;
    * a NEWER Java is accepted for Vanilla/Paper/Purpur/Fabric/Quilt (they run
      fine on it), but NOT for Forge/NeoForge or for Java-8 era versions, which
      often crash on a newer Java.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import net
import server_manager as sm  # java_major(), common_java_locations(), remove_tree(), long_path()

ADOPTIUM_ASSETS = "https://api.adoptium.net/v3/assets/latest/{major}/hotspot"
STRICT_SOFTWARE = ("forge", "neoforge")


@dataclass
class JavaInstall:
    path: Path          # .../bin/java.exe
    major: Optional[int]
    source: str         # "Server1 runtime", "JAVA_HOME", "PATH", "Program Files"

    def describe(self) -> str:
        v = f"Java {self.major}" if self.major else "Java (unknown version)"
        return f"{v} - {self.path} ({self.source})"


def java_exe_name() -> str:
    return "java.exe" if os.name == "nt" else "java"


def _major_by_running(java: Path) -> Optional[int]:
    """Ask java itself ('java -version'); slower than reading the release file."""
    try:
        r = subprocess.run([str(java), "-version"], capture_output=True, text=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'version "([^"]+)"', r.stderr + r.stdout)
    if not m:
        return None
    return sm._major_from_text(m.group(1))


def major_of(java: Path) -> Optional[int]:
    return sm.java_major(java) or _major_by_running(java)


def runtime_installs(runtime_dir: Path) -> list:
    out = []
    try:
        for home in sorted(Path(runtime_dir).iterdir()):
            exe = home / "bin" / java_exe_name()
            if home.is_dir() and not home.name.startswith(".") and exe.is_file():
                out.append(exe)
    except OSError:
        pass
    return out


def find_all(runtime_dir: Path) -> list:
    """Every Java found, without duplicates, Server1's own runtimes first."""
    seen, found = set(), []

    def add(path, source):
        try:
            p = Path(path).resolve()
        except OSError:
            return
        key = os.path.normcase(str(p))
        if key in seen or not p.is_file():
            return
        seen.add(key)
        found.append(JavaInstall(p, major_of(p), source))

    for exe in runtime_installs(runtime_dir):
        add(exe, "Server1 runtime")
    home = os.environ.get("JAVA_HOME")
    if home:
        add(Path(home) / "bin" / java_exe_name(), "JAVA_HOME")
    which = shutil.which("java")
    if which:
        add(which, "PATH")
    for exe in sm.common_java_locations():
        add(exe, "Program Files")
    return found


def is_suitable(j: JavaInstall, required: int, software: str) -> bool:
    if j.major is None:
        return False
    if j.major == required:
        return True
    strict = software in STRICT_SOFTWARE or required <= 8
    return not strict and j.major > required


def choose(installs: list, required: int, software: str) -> Optional[JavaInstall]:
    """The best Java for this server, or None. Exact version first (Server1's own
    runtime before others), then the closest newer one where that is safe."""
    exact = [j for j in installs if j.major == required]
    if exact:
        return exact[0]
    newer = sorted((j for j in installs if is_suitable(j, required, software)), key=lambda j: j.major)
    return newer[0] if newer else None


def _arch() -> str:
    m = platform.machine().lower()
    return {"amd64": "x64", "x86_64": "x64", "arm64": "aarch64", "aarch64": "aarch64"}.get(m, "x64")


def download_temurin(major: int, runtime_dir: Path, progress: Optional[Callable] = None,
                     log: Callable[[str], None] = print) -> JavaInstall:
    """Download + verify + unpack a Temurin JRE into runtime_dir/temurin-<major>-jre.

    SAFETY: unpacked into a temporary folder first; the final folder only appears
    once java.exe inside it has answered with the right version.
    """
    if os.name != "nt":
        raise net.NetError("Automatic Java download is only built for Windows. Install Java "
                           f"{major} yourself (adoptium.net) and run the installer again.")
    runtime_dir = Path(runtime_dir)
    final = runtime_dir / f"temurin-{major}-jre"
    exe = final / "bin" / java_exe_name()
    if exe.is_file() and major_of(exe) == major:
        return JavaInstall(exe.resolve(), major, "Server1 runtime")
    assets = None
    for image in ("jre", "jdk"):  # a JRE is smaller; fall back to a JDK if none exists
        url = (ADOPTIUM_ASSETS.format(major=major) +
               f"?architecture={_arch()}&image_type={image}&os=windows&vendor=eclipse")
        try:
            assets = net.get_json(url)
        except net.NetError:
            assets = None
        if assets:
            break
    if not assets:
        raise net.NetError(f"Adoptium has no Java {major} download for this PC right now.")
    pkg = assets[0]["binary"]["package"]
    log(f"  Downloading {pkg['name']} ({pkg['size'] / (1 << 20):.0f} MB) from Adoptium (Eclipse Temurin)...")
    runtime_dir.mkdir(parents=True, exist_ok=True)
    tmp = runtime_dir / f".download-{uuid.uuid4().hex[:8]}"
    tmp.mkdir()
    try:
        zpath = net.download(pkg["link"], tmp / pkg["name"], {"sha256": pkg.get("checksum")},
                             pkg.get("size"), progress)
        unpack = tmp / "unpacked"
        with zipfile.ZipFile(zpath) as zf:
            for info in zf.infolist():
                parts = Path(info.filename.replace("\\", "/")).parts
                if info.filename.startswith(("/", "\\")) or ".." in parts or ":" in info.filename:
                    raise net.NetError("The Java download contains an unsafe path. Nothing was installed.")
            zf.extractall(sm.long_path(unpack))
        homes = [p for p in unpack.iterdir() if (p / "bin" / java_exe_name()).is_file()]
        if len(homes) != 1:
            raise net.NetError("The Java download has an unexpected layout. Nothing was installed.")
        got = major_of(homes[0] / "bin" / java_exe_name())
        if got != major:
            raise net.NetError(f"The downloaded Java reports version {got}, not {major}. Nothing was installed.")
        if final.exists():  # a broken earlier runtime: keep it aside, never delete blindly
            final.rename(runtime_dir / f".broken-{final.name}-{uuid.uuid4().hex[:6]}")
        os.rename(homes[0], final)
    finally:
        try:
            sm.remove_tree(tmp)
        except OSError:
            pass
    return JavaInstall(exe.resolve(), major, "Server1 runtime")


# Minecraft -> Java, used only when Mojang's version file can't be read (offline).
def java_for_minecraft_offline(mc: str) -> int:
    nums = [int(x) for x in re.findall(r"\d+", mc)[:3]] + [0, 0, 0]
    a, b, c = nums[:3]
    if a >= 26:
        return 25
    if a == 1 and (b > 20 or (b == 20 and c >= 5)):
        return 21
    if a == 1 and b >= 18:
        return 17
    if a == 1 and b == 17:
        return 16
    return 8
