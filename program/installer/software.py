"""
Server1-Installer - server software catalog
===========================================

What this does: knows every supported server software, which Minecraft versions
each one offers (asked live from its OFFICIAL source, nothing hard-coded), and how
to install it into an empty server folder.

    Software   Source                                   Install
    ---------  ---------------------------------------  ---------------------------------
    Vanilla    Mojang (piston-meta.mojang.com)          server.jar (sha1-checked)
    Paper      PaperMC Fill API (fill.papermc.io)       paper-<mc>-<build>.jar (sha256)
    Purpur     Purpur API (api.purpurmc.org)            purpur-<mc>-<build>.jar (md5)
    Fabric     FabricMC meta (meta.fabricmc.net)        fabric-server-launch.jar + Mojang server.jar
    Quilt      QuiltMC meta (meta.quiltmc.org)          official quilt-installer (sha256), run once
    Forge      MinecraftForge maven + promotions        official installer (sha256), --installServer
    NeoForge   NeoForged maven                          official installer (sha256), --installServer

Every provider answers:
    supports(mc)        -> True if a build exists for that Minecraft version
    build(mc)           -> Build (which loader/build version would be installed)
    install(...)        -> InstallResult (the java arguments that start the server)

Safe to change: TITLES / DESCRIPTIONS texts, the order in PROVIDER_ORDER.
"""

from __future__ import annotations

import re
import subprocess
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import net

MOJANG_MANIFEST = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
PAPER_API = "https://fill.papermc.io/v3/projects/paper"
PURPUR_API = "https://api.purpurmc.org/v2/purpur"
FABRIC_META = "https://meta.fabricmc.net/v2"
QUILT_META = "https://meta.quiltmc.org/v3"
FORGE_PROMOS = "https://files.minecraftforge.net/net/minecraftforge/forge/promotions_slim.json"
FORGE_MAVEN = "https://maven.minecraftforge.net/net/minecraftforge/forge"
NEO_VERSIONS = "https://maven.neoforged.net/api/maven/versions/releases/net/neoforged/{artifact}"
NEO_MAVEN = "https://maven.neoforged.net/releases/net/neoforged/{artifact}"

INSTALLER_TIMEOUT_S = 1800  # Forge/NeoForge installers download many libraries


class SoftwareError(Exception):
    """Installing the server software failed. The message is meant for the user."""


@dataclass
class Build:
    software: str            # vanilla / paper / ...
    minecraft: str
    version: str = ""        # loader version or build number ("" for vanilla)
    stable: bool = True
    note: str = ""

    def label(self) -> str:
        v = f" {self.version}" if self.version else ""
        tag = "" if self.stable else " (beta/experimental)"
        return f"{TITLES[self.software]}{v}{tag}"


@dataclass
class InstallResult:
    java_tail: list                       # what follows the memory flags, e.g. ["-jar", "server.jar", "nogui"]
    software: dict                        # stored in the installation marker and the registry
    notes: list = field(default_factory=list)


TITLES = {"vanilla": "Vanilla", "paper": "Paper", "purpur": "Purpur", "fabric": "Fabric",
          "quilt": "Quilt", "forge": "Forge", "neoforge": "NeoForge"}
DESCRIPTIONS = {
    "vanilla": "the official Mojang server, no mods or plugins",
    "paper": "fast server with Bukkit/Spigot plugins (no mods)",
    "purpur": "Paper fork with extra settings, plugins (no mods)",
    "fabric": "lightweight mod loader (Fabric mods)",
    "quilt": "Fabric-compatible mod loader (Quilt + most Fabric mods)",
    "forge": "classic mod loader (Forge mods)",
    "neoforge": "modern Forge successor (NeoForge mods)",
}
KIND = {"vanilla": "vanilla", "paper": "plugins", "purpur": "plugins", "fabric": "mods",
        "quilt": "mods", "forge": "mods", "neoforge": "mods"}
PROVIDER_ORDER = ("vanilla", "paper", "purpur", "fabric", "quilt", "forge", "neoforge")


def version_tuple(v: str) -> tuple:
    """'1.20.1' -> (1, 20, 1); '26.1' -> (26, 1, 0). Non-numbers count as 0."""
    nums = [int(x) for x in re.findall(r"\d+", v.split("-")[0])[:3]]
    return tuple(nums + [0] * (3 - len(nums)))


def is_jar(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as zf:
            return "META-INF/MANIFEST.MF" in zf.namelist()
    except (zipfile.BadZipFile, OSError):
        return False


# =====================================================================
# CATALOG
# =====================================================================

class Catalog:
    """Answers from the official APIs, cached for the run of the installer."""

    def __init__(self):
        self._cache: dict = {}

    def _get(self, url: str):
        if url not in self._cache:
            self._cache[url] = net.get_json(url)
        return self._cache[url]

    # ----- Mojang --------------------------------------------------------------
    def manifest(self) -> dict:
        return self._get(MOJANG_MANIFEST)

    def releases(self) -> list:
        """Every Minecraft release, newest first."""
        return [v["id"] for v in self.manifest()["versions"] if v.get("type") == "release"]

    def latest_release(self) -> str:
        return self.manifest()["latest"]["release"]

    def mojang_version(self, mc: str) -> dict:
        entry = next((v for v in self.manifest()["versions"] if v["id"] == mc), None)
        if entry is None:
            raise SoftwareError(f"Minecraft {mc} is not a version Mojang knows.")
        return self._get(entry["url"])

    def java_required(self, mc: str) -> int:
        """The Java major version Mojang ships with this Minecraft version."""
        info = self.mojang_version(mc)
        return int((info.get("javaVersion") or {}).get("majorVersion") or 8)

    def vanilla_server(self, mc: str) -> Optional[dict]:
        return (self.mojang_version(mc).get("downloads") or {}).get("server")

    # ----- what can be installed for one Minecraft version -------------------------
    def builds_for(self, mc: str, errors: Optional[dict] = None) -> list:
        """[Build] of every software that offers this Minecraft version. A source that
        can't be reached is left out and its error is put into `errors`."""
        out = []
        for key in PROVIDER_ORDER:
            try:
                b = PROVIDERS[key].build(self, mc)
            except (net.NetError, SoftwareError, KeyError, ValueError, TypeError) as e:
                if errors is not None:
                    errors[key] = str(e)
                continue
            if b is not None:
                out.append(b)
        return out

    def build(self, key: str, mc: str) -> Build:
        if key not in PROVIDERS:
            raise SoftwareError(f"Unknown server software '{key}'. Choose one of: {', '.join(PROVIDER_ORDER)}.")
        b = PROVIDERS[key].build(self, mc)
        if b is None:
            raise SoftwareError(f"{TITLES[key]} has no build for Minecraft {mc}.")
        return b

    def java_for(self, b: Build) -> int:
        need = self.java_required(b.minecraft)
        extra = getattr(PROVIDERS[b.software], "java_minimum", None)
        if extra is not None:
            try:
                need = max(need, extra(self, b.minecraft) or 0)
            except (net.NetError, KeyError, ValueError, TypeError):
                pass
        return need


ProgressFn = Optional[Callable[[int, int], None]]
LogFn = Callable[[str], None]


def _download_vanilla(cat: Catalog, mc: str, server_dir: Path, progress: ProgressFn, name: str = "server.jar") -> Path:
    srv = cat.vanilla_server(mc)
    if not srv:
        raise SoftwareError(f"Mojang publishes no server download for Minecraft {mc}.")
    return net.download(srv["url"], server_dir / name, {"sha1": srv.get("sha1")}, srv.get("size"), progress)


def run_java_installer(java: Path, args: list, cwd: Path, log_file: Path, log: LogFn) -> None:
    """Run an official installer jar (Quilt/Forge/NeoForge) and keep its output in log_file."""
    log("  Running the official installer (this downloads libraries, it can take a few minutes)...")
    try:
        with open(log_file, "w", encoding="utf-8", errors="replace") as out:
            r = subprocess.run([str(java), *args], cwd=str(cwd), stdout=out, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, timeout=INSTALLER_TIMEOUT_S,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise SoftwareError(f"The installer did not finish within {INSTALLER_TIMEOUT_S // 60} minutes. "
                            f"See {log_file}.") from None
    except OSError as e:
        raise SoftwareError(f"Could not run Java ({java}): {e}") from None
    if r.returncode != 0:
        raise SoftwareError(f"The installer failed (exit code {r.returncode}). Last lines:\n{log_tail(log_file)}")


def log_tail(log_file: Path, lines: int = 12) -> str:
    try:
        return "\n".join(log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return "(no installer log)"


def java_args_from_run_script(server_dir: Path) -> Optional[list]:
    """Forge/NeoForge write run.bat with the exact java arguments; read them from there.
    'java @user_jvm_args.txt @libraries/.../win_args.txt %*' -> ['@user_jvm_args.txt', ..., 'nogui']."""
    for script in ("run.bat", "run.sh"):
        try:
            lines = (server_dir / script).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            s = line.strip()
            if re.match(r'^"?java(\.exe)?"?\s', s, re.I):
                parts = s.split()[1:]
                tail = []
                for p in parts:
                    p = p.strip('"')
                    if p in ("%*", '"$@"', "$@"):
                        continue
                    if p.endswith("unix_args.txt"):
                        win = p.replace("unix_args.txt", "win_args.txt")
                        if (server_dir / win.lstrip("@")).is_file():
                            p = win
                    tail.append(p)
                if tail:
                    return tail + ["nogui"]
    return None


def _forge_style_tail(server_dir: Path, family: str) -> list:
    tail = java_args_from_run_script(server_dir)
    if tail:
        return tail
    jars = sorted(p.name for p in server_dir.glob(f"{family}-*.jar") if "installer" not in p.name)
    if jars:
        return ["-jar", jars[-1], "nogui"]
    raise SoftwareError(f"The {TITLES.get(family, family)} installer finished, but no start file was found "
                        "(no run.bat and no server jar).")


# =====================================================================
# PROVIDERS
# =====================================================================

class Vanilla:
    @staticmethod
    def build(cat: Catalog, mc: str) -> Optional[Build]:
        if mc not in cat.releases():
            return None
        return Build("vanilla", mc) if cat.vanilla_server(mc) else None

    @staticmethod
    def install(cat: Catalog, b: Build, server_dir: Path, java: Path, progress: ProgressFn, log: LogFn,
                work_dir: Path) -> InstallResult:
        log(f"  Downloading the Minecraft {b.minecraft} server from Mojang...")
        _download_vanilla(cat, b.minecraft, server_dir, progress)
        return InstallResult(["-jar", "server.jar", "nogui"],
                             {"type": "vanilla", "minecraft_version": b.minecraft})


class Paper:
    @staticmethod
    def versions(cat: Catalog) -> list:
        groups = cat._get(PAPER_API)["versions"]
        return [v for vs in groups.values() for v in vs]

    @staticmethod
    def _builds(cat: Catalog, mc: str) -> list:
        return cat._get(f"{PAPER_API}/versions/{mc}/builds")

    @staticmethod
    def build(cat: Catalog, mc: str) -> Optional[Build]:
        if mc not in Paper.versions(cat):
            return None
        builds = Paper._builds(cat, mc)
        if not builds:
            return None
        stable = [x for x in builds if str(x.get("channel", "")).upper() == "STABLE"]
        pick = (stable or builds)[0]
        return Build("paper", mc, str(pick["id"]), stable=bool(stable))

    @staticmethod
    def java_minimum(cat: Catalog, mc: str) -> int:
        info = cat._get(f"{PAPER_API}/versions/{mc}")
        return int(info["version"]["java"]["version"]["minimum"])

    @staticmethod
    def install(cat, b, server_dir, java, progress, log, work_dir) -> InstallResult:
        build = next(x for x in Paper._builds(cat, b.minecraft) if str(x["id"]) == b.version)
        dl = build["downloads"]["server:default"]
        log(f"  Downloading Paper {b.minecraft} build {b.version} from PaperMC...")
        net.download(dl["url"], server_dir / dl["name"], dl.get("checksums"), dl.get("size"), progress)
        return InstallResult(["-jar", dl["name"], "nogui"],
                             {"type": "paper", "minecraft_version": b.minecraft, "build": b.version})


class Purpur:
    @staticmethod
    def build(cat: Catalog, mc: str) -> Optional[Build]:
        if mc not in cat._get(PURPUR_API)["versions"]:
            return None
        info = cat._get(f"{PURPUR_API}/{mc}/latest")
        if str(info.get("result", "SUCCESS")).upper() != "SUCCESS":
            return None
        return Build("purpur", mc, str(info["build"]))

    @staticmethod
    def install(cat, b, server_dir, java, progress, log, work_dir) -> InstallResult:
        info = cat._get(f"{PURPUR_API}/{b.minecraft}/{b.version}")
        name = f"purpur-{b.minecraft}-{b.version}.jar"
        log(f"  Downloading Purpur {b.minecraft} build {b.version} from PurpurMC...")
        net.download(f"{PURPUR_API}/{b.minecraft}/{b.version}/download", server_dir / name,
                     {"md5": info.get("md5")}, None, progress)
        if not is_jar(server_dir / name):
            raise SoftwareError("The Purpur download is not a valid jar file.")
        return InstallResult(["-jar", name, "nogui"],
                             {"type": "purpur", "minecraft_version": b.minecraft, "build": b.version})


class Fabric:
    @staticmethod
    def build(cat: Catalog, mc: str) -> Optional[Build]:
        games = {g["version"] for g in cat._get(f"{FABRIC_META}/versions/game") if g.get("stable")}
        if mc not in games or not cat.vanilla_server(mc):
            return None
        loaders = cat._get(f"{FABRIC_META}/versions/loader/{mc}")
        if not loaders:
            return None
        stable = [x for x in loaders if x["loader"].get("stable")]
        pick = (stable or loaders)[0]["loader"]
        return Build("fabric", mc, pick["version"], stable=bool(stable))

    @staticmethod
    def install(cat, b, server_dir, java, progress, log, work_dir) -> InstallResult:
        installers = cat._get(f"{FABRIC_META}/versions/installer")
        inst = next((i for i in installers if i.get("stable")), installers[0])["version"]
        log(f"  Downloading the Minecraft {b.minecraft} server from Mojang...")
        _download_vanilla(cat, b.minecraft, server_dir, progress)
        log(f"  Downloading the Fabric {b.version} server launcher from FabricMC...")
        url = f"{FABRIC_META}/versions/loader/{b.minecraft}/{b.version}/{inst}/server/jar"
        net.download(url, server_dir / "fabric-server-launch.jar", None, None, progress)
        if not is_jar(server_dir / "fabric-server-launch.jar"):
            raise SoftwareError("The Fabric server launcher download is not a valid jar file.")
        (server_dir / "fabric-server-launcher.properties").write_text("serverJarPath=server.jar\n",
                                                                       encoding="utf-8")
        return InstallResult(["-jar", "fabric-server-launch.jar", "nogui"],
                             {"type": "fabric", "minecraft_version": b.minecraft, "loader_version": b.version},
                             ["Fabric downloads its libraries the first time the server starts "
                              "(an internet connection is needed then)."])


class Quilt:
    @staticmethod
    def build(cat: Catalog, mc: str) -> Optional[Build]:
        games = {g["version"] for g in cat._get(f"{QUILT_META}/versions/game") if g.get("stable")}
        if mc not in games or not cat.vanilla_server(mc):
            return None
        loaders = cat._get(f"{QUILT_META}/versions/loader/{mc}")
        if not loaders:
            return None
        stable = [x for x in loaders if "beta" not in x["loader"]["version"] and "pre" not in x["loader"]["version"]]
        pick = (stable or loaders)[0]["loader"]
        return Build("quilt", mc, pick["version"], stable=bool(stable))

    @staticmethod
    def install(cat, b, server_dir, java, progress, log, work_dir) -> InstallResult:
        inst = cat._get(f"{QUILT_META}/versions/installer")[0]
        log(f"  Downloading the Quilt installer {inst['version']} from QuiltMC...")
        jar = net.download(inst["url"], work_dir / "quilt-installer.jar",
                           {"sha256": (inst.get("hashes") or {}).get("sha256")}, inst.get("file_size"), progress)
        # The Quilt installer splits --install-dir at spaces (and still exits with 0), so it
        # runs INSIDE the server folder with "." - no space ever reaches it.
        run_java_installer(java, ["-jar", str(jar), "install", "server", b.minecraft, b.version,
                                  "--download-server", "--install-dir=."],
                           server_dir, work_dir / "quilt-installer.log", log)
        if not (server_dir / "quilt-server-launch.jar").is_file():
            raise SoftwareError("The Quilt installer finished, but quilt-server-launch.jar is missing. Last lines:\n"
                                + log_tail(work_dir / "quilt-installer.log"))
        return InstallResult(["-jar", "quilt-server-launch.jar", "nogui"],
                             {"type": "quilt", "minecraft_version": b.minecraft, "loader_version": b.version})


class Forge:
    MIN_MC = (1, 12, 2)  # older Forge versions use installers this program does not handle

    @staticmethod
    def build(cat: Catalog, mc: str) -> Optional[Build]:
        if version_tuple(mc) < Forge.MIN_MC:
            return None
        promos = cat._get(FORGE_PROMOS)["promos"]
        rec, latest = promos.get(f"{mc}-recommended"), promos.get(f"{mc}-latest")
        if not (rec or latest):
            return None
        return Build("forge", mc, rec or latest, stable=bool(rec),
                     note="" if rec else "no 'recommended' Forge build yet, using the latest")

    @staticmethod
    def install(cat, b, server_dir, java, progress, log, work_dir) -> InstallResult:
        full = f"{b.minecraft}-{b.version}"
        url = f"{FORGE_MAVEN}/{full}/forge-{full}-installer.jar"
        log(f"  Downloading the Forge {full} installer from MinecraftForge...")
        jar = net.download(url, work_dir / f"forge-{full}-installer.jar", net.maven_checksum(url), None, progress)
        run_java_installer(java, ["-jar", str(jar), "--installServer", str(server_dir)],
                           server_dir, work_dir / "forge-installer.log", log)
        _cleanup_installer_leftovers(server_dir)
        return InstallResult(_forge_style_tail(server_dir, "forge"),
                             {"type": "forge", "minecraft_version": b.minecraft, "loader_version": b.version})


class NeoForge:
    @staticmethod
    def _artifact_and_prefix(mc: str) -> Optional[tuple]:
        a, b_, c = version_tuple(mc)
        if (a, b_, c) == (1, 20, 1):
            return "forge", "1.20.1-"           # NeoForge's 1.20.1 builds kept the old Forge naming
        if a == 1 and (b_ > 20 or (b_ == 20 and c >= 2)):
            return "neoforge", f"{b_}.{c}."     # 1.21.1 -> 21.1.x, 1.21 -> 21.0.x
        if a >= 26:
            return "neoforge", f"{a}.{b_}.{c}."  # 26.1.2 -> 26.1.2.x, 26.2 -> 26.2.0.x
        return None

    @staticmethod
    def build(cat: Catalog, mc: str) -> Optional[Build]:
        ap = NeoForge._artifact_and_prefix(mc)
        if ap is None:
            return None
        artifact, prefix = ap
        versions = cat._get(NEO_VERSIONS.format(artifact=artifact)).get("versions", [])
        def rest(v: str) -> str:  # "21.1.200" -> "200", "1.20.1-47.1.106" -> "47.1.106"
            return v[len(prefix):].split("-")[0]
        mine = [v for v in versions if v.startswith(prefix) and re.fullmatch(r"\d+(\.\d+)*", rest(v))]
        if not mine:
            return None
        key = lambda v: tuple(int(x) for x in rest(v).split("."))
        stable = [v for v in mine if "beta" not in v and "alpha" not in v]
        pick = max(stable or mine, key=key)
        return Build("neoforge", mc, pick, stable=bool(stable))

    @staticmethod
    def install(cat, b, server_dir, java, progress, log, work_dir) -> InstallResult:
        artifact, _prefix = NeoForge._artifact_and_prefix(b.minecraft)
        base = NEO_MAVEN.format(artifact=artifact)
        url = f"{base}/{b.version}/{artifact}-{b.version}-installer.jar"
        log(f"  Downloading the NeoForge {b.version} installer from NeoForged...")
        jar = net.download(url, work_dir / f"neoforge-{b.version}-installer.jar", net.maven_checksum(url),
                           None, progress)
        run_java_installer(java, ["-jar", str(jar), "--installServer", str(server_dir)],
                           server_dir, work_dir / "neoforge-installer.log", log)
        _cleanup_installer_leftovers(server_dir)
        return InstallResult(_forge_style_tail(server_dir, artifact),
                             {"type": "neoforge", "minecraft_version": b.minecraft, "loader_version": b.version})


def _cleanup_installer_leftovers(server_dir: Path) -> None:
    """The Forge/NeoForge installers may leave their own log and jar in the server folder."""
    for p in list(server_dir.glob("*installer.jar*")) + list(server_dir.glob("installer.log")):
        try:
            p.unlink()
        except OSError:
            pass


PROVIDERS = {"vanilla": Vanilla, "paper": Paper, "purpur": Purpur, "fabric": Fabric,
             "quilt": Quilt, "forge": Forge, "neoforge": NeoForge}


def install(cat: Catalog, b: Build, server_dir: Path, java: Path, progress: ProgressFn, log: LogFn,
            work_dir: Path) -> InstallResult:
    work_dir.mkdir(parents=True, exist_ok=True)
    server_dir.mkdir(parents=True, exist_ok=True)
    return PROVIDERS[b.software].install(cat, b, server_dir, java, progress, log, work_dir)
