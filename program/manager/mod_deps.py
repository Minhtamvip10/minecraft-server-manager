"""
Mod Manager - compatibility checks and dependencies
===================================================

What this does:
    * compares version numbers and version ranges (">=1.2", "~1.20.1",
      "1.20.x", "[47,)", "[1.20.1,1.21)" ...);
    * checks a SET of mod jars against the server (loader, Minecraft
      version, required mods + their versions, declared conflicts,
      duplicates) using the metadata inside the jars;
    * checks an online version (Modrinth/CurseForge metadata);
    * resolves the dependencies of a mod you want to install into an
      install plan (what to download, what is already there, what can't be
      resolved).

Compatibility levels (shown in the window):
    COMPATIBLE   "Compatible (metadata)" - the metadata of loader, Minecraft
                 version and dependencies all match. This is NOT a promise
                 that the mod works: start the server and use "Check server log".
    UNKNOWN      metadata is missing or can't be compared.
    POTENTIAL    "Potentially incompatible" - something doesn't match or is risky.
    INCOMPATIBLE the mod can't work like this (wrong loader / Minecraft
                 version, conflict, duplicate, missing required mod).
A matching Minecraft version alone is never reported as compatible.

Safe to change: texts. The rules are deliberately simple (metadata only).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Callable, Optional

from mod_api import ApiError, ApiNotFound, RemoteProject, RemoteVersion, loader_family

COMPATIBLE, UNKNOWN, POTENTIAL, INCOMPATIBLE = "compatible", "unknown", "potential", "incompatible"
_ORDER = {COMPATIBLE: 0, UNKNOWN: 1, POTENTIAL: 2, INCOMPATIBLE: 3}
LEVEL_TEXT = {COMPATIBLE: "Compatible (metadata)", UNKNOWN: "Unknown",
              POTENTIAL: "Potentially incompatible", INCOMPATIBLE: "Incompatible"}
COMPAT_NOTE = ("'Compatible (metadata)' means the loader, Minecraft version and dependencies in the "
               "mod's metadata match this server. It is not a guarantee: start the server and use "
               "'Check server log' afterwards.")

# Mod ids that are the game/loader itself, not mods you install.
LOADER_IDS = {"fabricloader", "fabric-loader", "quilt_loader", "forge", "neoforge", "fml", "javafml",
              "lowcodefml", "mclanguage"}
SERVER_LOADER_IDS = {"fabric": ("fabricloader", "fabric-loader"),
                     "quilt": ("quilt_loader", "fabricloader", "fabric-loader"),
                     "forge": ("forge", "fml", "javafml", "lowcodefml", "mclanguage"),
                     "neoforge": ("neoforge", "fml", "javafml", "lowcodefml", "mclanguage")}
MAX_PLAN_ITEMS = 40  # safety stop for very long dependency chains


@dataclass
class Issue:
    level: str
    text: str
    kind: str = ""  # "missing_dep" = can be accepted by the user (they add the mod later)


def worst(levels) -> str:
    levels = list(levels)
    return max(levels, key=lambda lv: _ORDER[lv]) if levels else COMPATIBLE


def level_of(issues: list) -> str:
    return worst(i.level for i in issues)


# =====================================================================
# VERSIONS
# =====================================================================

def parse_version(text: str) -> Optional[tuple]:
    """'1.20.1' -> ((1, 20, 1), ''), '0.5.3-beta.2+mc1.20' -> ((0, 5, 3), 'beta.2').
    None if it doesn't start with numbers (e.g. '23w13a', '${version}')."""
    s = str(text).strip().lstrip("vV")
    s = s.split("+", 1)[0]
    core, _, pre = s.partition("-")
    parts = core.split(".")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    if "-" in s and pre == "":
        pre = "\0"  # "1.20-" = the lowest pre-release of 1.20 (Fabric notation)
    return tuple(int(p) for p in parts), pre


def compare_versions(a: str, b: str) -> Optional[int]:
    """-1 / 0 / 1, or None if one of them can't be read."""
    pa, pb = parse_version(a), parse_version(b)
    if pa is None or pb is None:
        return None
    (na, ra), (nb, rb) = pa, pb
    n = max(len(na), len(nb))
    na, nb = na + (0,) * (n - len(na)), nb + (0,) * (n - len(nb))
    if na != nb:
        return -1 if na < nb else 1
    if ra == rb:
        return 0
    if not ra:
        return 1   # release > pre-release
    if not rb:
        return -1
    return -1 if _pre_key(ra) < _pre_key(rb) else 1


def _pre_key(pre: str) -> tuple:
    return tuple((0, int(x), "") if x.isdigit() else (1, 0, x) for x in pre.split("."))


def _match_semver(version: str, spec: str) -> Optional[bool]:
    """Fabric/Quilt style: '*', '>=1.2 <2', '~1.20.1', '^1.2', '1.20.x', '=1.0', '1.0'."""
    spec = spec.strip()
    if spec in ("", "*"):
        return True
    result: Optional[bool] = True
    for token in spec.split():
        m = re.fullmatch(r"(>=|<=|>|<|=|~|\^)?\s*(.+)", token)
        op, ref = m.group(1) or "", m.group(2)
        if ref in ("*", "x", "X"):
            continue
        if re.search(r"\.[xX*](\.|$)", ref):  # wildcard: 1.20.x
            prefix = re.split(r"\.[xX*]", ref)[0]
            pv, pp = parse_version(version), parse_version(prefix)
            if pv is None or pp is None:
                return None
            ok = pv[0][:len(pp[0])] == pp[0]
        else:
            c = compare_versions(version, ref)
            if c is None:
                return None
            pr = parse_version(ref)
            if op == "~":   # same major.minor, at least ref
                n = pr[0]
                upper = f"{n[0]}.{n[1] + 1}" if len(n) >= 2 else f"{n[0] + 1}"
                ok = c >= 0 and compare_versions(version, upper + "-") < 0
            elif op == "^":  # same major (0.x: same minor), at least ref
                n = pr[0]
                upper = f"{n[0] + 1}" if n[0] > 0 or len(n) < 2 else f"0.{n[1] + 1}"
                ok = c >= 0 and compare_versions(version, upper + "-") < 0
            else:
                ok = {">=": c >= 0, "<=": c <= 0, ">": c > 0, "<": c < 0, "=": c == 0, "": c == 0}[op]
        if not ok:
            result = False
    return result


def _match_maven(version: str, spec: str) -> Optional[bool]:
    """Forge/NeoForge style: '[1.20.1,1.21)', '[47,)', '(,2.0]', '[1.0]', '1.0' (= any), '*'."""
    spec = spec.strip()
    if spec in ("", "*") or not spec.startswith(("[", "(")):
        return True  # a bare version is only a "recommendation" in Maven ranges
    ranges = re.findall(r"([\[(])([^\[\]()]*)([\])])", spec)
    if not ranges:
        return None
    for lo_b, body, hi_b in ranges:
        if "," not in body:
            c = compare_versions(version, body.strip())
            if c is None:
                return None
            if c == 0:
                return True
            continue
        lo, hi = (x.strip() for x in body.split(",", 1))
        ok = True
        if lo:
            c = compare_versions(version, lo)
            if c is None:
                return None
            ok = ok and (c >= 0 if lo_b == "[" else c > 0)
        if hi:
            c = compare_versions(version, hi)
            if c is None:
                return None
            ok = ok and (c <= 0 if hi_b == "]" else c < 0)
        if ok:
            return True
    return False


def match_any(version: Optional[str], specs: list, maven: bool = False) -> Optional[bool]:
    """True if version matches ANY of the ranges, False if none, None if it can't tell."""
    if not specs:
        return True
    if not version:
        return None
    fn = _match_maven if maven else _match_semver
    results = [fn(version, s) for s in specs]
    if any(r is True for r in results):
        return True
    return None if any(r is None for r in results) else False


def fmt_ranges(specs: list) -> str:
    return " or ".join(s for s in specs if s) or "*"


# =====================================================================
# CHECKS ON MOD JARS (local metadata)
# =====================================================================

def loader_issue(jar, loader: str) -> Optional[Issue]:
    """Is this jar made for the server's loader?"""
    if jar.error and not jar.mods:
        return Issue(UNKNOWN, jar.error)
    if loader in jar.loaders:
        return None
    if loader == "quilt" and "fabric" in jar.loaders:
        return Issue(POTENTIAL, "Fabric mod on a Quilt server (most work, not all).")
    if loader == "neoforge" and "forge" in jar.loaders:
        return Issue(POTENTIAL, "Forge mod on a NeoForge server (only works on NeoForge for 1.20.1).")
    made_for = ", ".join(jar.loaders) or "an unknown loader"
    return Issue(INCOMPATIBLE, f"Made for {made_for}, but the server runs {loader}.")


def build_provided(jars: list, loader: str, mc: str) -> dict:
    """mod id -> [(version, file name)] for everything the server would load."""
    provided = {"minecraft": [(mc, "<server>")], "java": [("", "<server>")]}
    for lid in SERVER_LOADER_IDS.get(loader, ()):
        provided[lid] = [("", "<server>")]
    wanted = {"fabric": {"fabric"}, "quilt": {"quilt", "fabric"}, "forge": {"forge"},
              "neoforge": {"neoforge", "forge"}}.get(loader, {loader})
    for jar in jars:
        for m in jar.mods:
            if m.loader not in wanted:
                continue
            provided.setdefault(m.id, []).append((m.version, jar.filename))
            for p in m.provides:
                provided.setdefault(p, []).append((m.version, jar.filename))
    return provided


def check_jars(jars: list, loader: str, mc: str) -> dict:
    """file name -> list of Issue for every jar in this set (as the server would see it)."""
    provided = build_provided(jars, loader, mc)
    owners: dict = {}
    for jar in jars:
        for m in jar.top_mods(loader):
            owners.setdefault(m.id, set()).add(jar.filename)
    out = {}
    for jar in jars:
        issues = []
        li = loader_issue(jar, loader)
        if li:
            issues.append(li)
        if li is None or li.level != INCOMPATIBLE:
            for m in jar.top_mods(loader):
                issues += _mod_issues(m, provided, loader, mc, jar.filename)
                others = sorted(owners.get(m.id, set()) - {jar.filename})
                if others:
                    issues.append(Issue(INCOMPATIBLE, f"Duplicate: mod '{m.id}' is also in {', '.join(others)}."))
        out[jar.filename] = issues
    return out


def _mod_issues(m, provided: dict, loader: str, mc: str, own_file: str) -> list:
    issues = []
    if m.environment == "client":
        issues.append(Issue(POTENTIAL, "Client-only mod: it does nothing on a server (the loader skips it)."))
    for dep, specs in m.depends.items():
        if dep == "java" or dep in LOADER_IDS:
            continue
        if dep == "minecraft":
            ok = match_any(mc, specs, m.maven_ranges)
            if ok is False:
                issues.append(Issue(INCOMPATIBLE, f"Needs Minecraft {fmt_ranges(specs)}, the server runs {mc}."))
            elif ok is None:
                issues.append(Issue(UNKNOWN, f"Can't compare its Minecraft requirement ({fmt_ranges(specs)})."))
            continue
        found = provided.get(dep, [])  # may be inside the mod's own jar (jar-in-jar)
        if not found:
            issues.append(Issue(INCOMPATIBLE, f"Needs mod '{dep}' ({fmt_ranges(specs)}), which is not installed.",
                                kind="missing_dep"))
            continue
        results = [match_any(v, specs, m.maven_ranges) for v, _ in found]
        if not any(r is True for r in results) and any(r is False for r in results):
            have = ", ".join(f"{v} ({f})" for v, f in found[:2])
            issues.append(Issue(POTENTIAL, f"Needs '{dep}' {fmt_ranges(specs)}, installed: {have}."))
    for dep, specs in m.breaks.items():
        if dep in LOADER_IDS or dep in ("minecraft", "java"):
            continue  # loader / game versions are checked elsewhere
        found = [(v, f) for v, f in provided.get(dep, []) if f != own_file]
        # Only a CONFIRMED match is a conflict (an unreadable version is not proof).
        if found and any(match_any(v, specs, m.maven_ranges) is True for v, _ in found):
            issues.append(Issue(INCOMPATIBLE, f"Declares itself incompatible with '{dep}' "
                                              f"({fmt_ranges(specs)}), which is installed ({found[0][1]})."))
    return issues


# =====================================================================
# CHECKS ON ONLINE METADATA
# =====================================================================

def check_remote_version(v: RemoteVersion, project: Optional[RemoteProject], loader: str, mc: str) -> list:
    """Issues found in the Modrinth/CurseForge metadata of one version (no download needed)."""
    issues = []
    if v.file is None:
        issues.append(Issue(INCOMPATIBLE, "This version has no file to download."))
    elif not v.file.url:
        issues.append(Issue(INCOMPATIBLE, "The author does not allow downloads through other programs. "
                                          "Download it from the website and add it by hand.", kind="no_download"))
    family = loader_family(loader)
    if v.loaders and not any(x in v.loaders for x in family):
        issues.append(Issue(POTENTIAL, f"Listed for {', '.join(v.loaders)}, not {loader}."))
    elif loader == "quilt" and v.loaders and "quilt" not in v.loaders:
        issues.append(Issue(POTENTIAL, "Listed for Fabric only (Quilt runs most Fabric mods)."))
    elif not v.loaders:
        issues.append(Issue(UNKNOWN, "No loader listed."))
    if v.game_versions and mc not in v.game_versions:
        issues.append(Issue(POTENTIAL, f"Listed for Minecraft {', '.join(v.game_versions[:6])}, not {mc}."))
    elif not v.game_versions:
        issues.append(Issue(UNKNOWN, "No Minecraft version listed."))
    env = (v.environment or "").lower()
    if (project is not None and project.server_side == "unsupported") or env in ("client_only", "singleplayer_only"):
        issues.append(Issue(INCOMPATIBLE, "Client-only mod: it is not meant to run on a server."))
    if v.version_type in ("beta", "alpha"):
        issues.append(Issue(POTENTIAL, f"This is a {v.version_type} version (may be unstable)."))
    return issues


# =====================================================================
# INSTALLED MODS INDEX + DEPENDENCY RESOLUTION
# =====================================================================

class InstalledIndex:
    """Answers "is project X / mod id Y already installed?".

    identified: {(source, project_id): JarInfo} from checksums (Modrinth/CurseForge
    lookups) and from installed.json - these are certain. Mod-id matches are only
    a guess and are reported as such.
    """

    def __init__(self, jars: list, identified: dict, versions: Optional[dict] = None):
        self.jars = jars
        self.identified = identified
        self.versions = versions or {}  # (source, project_id) -> version id of the installed file
        self.by_sha1 = {j.sha1: j for j in jars}

    def find_project(self, source: str, project_id: str):
        return self.identified.get((source, str(project_id)))

    def find_mod_id(self, candidates: list):
        cands = {c.lower() for c in candidates if c}
        for j in self.jars:
            for m in j.top_mods():
                if m.id.lower() in cands or any(p.lower() in cands for p in m.provides):
                    return j, m.id
        return None


def _id_guesses(project: RemoteProject) -> list:
    slug = project.slug or ""
    title = re.sub(r"[^a-z0-9]+", "", project.title.lower())
    return [slug, slug.replace("-", "_"), slug.replace("-", ""), title]


@dataclass
class PlanItem:
    project: RemoteProject
    version: RemoteVersion
    reason: str                                  # "selected" or "required by <mod>"
    issues: list = field(default_factory=list)
    staged: object = None                        # Path of the verified download
    sha1: str = ""
    jar: object = None                           # JarInfo of the download
    replaces: list = field(default_factory=list)  # installed JarInfo that this file replaces
    already_installed: object = None             # identical file already in the mods folder

    @property
    def level(self) -> str:
        return level_of(self.issues)

    @property
    def filename(self) -> str:
        return self.version.file.filename if self.version.file else ""


@dataclass
class InstallPlan:
    loader: str
    mc: str
    items: list = field(default_factory=list)       # PlanItem, the selected mod first
    satisfied: list = field(default_factory=list)   # (title, JarInfo, how)
    unresolved: list = field(default_factory=list)  # (title, reason)
    optional: list = field(default_factory=list)    # titles of optional dependencies (not installed)
    conflicts: list = field(default_factory=list)   # Issue
    effects: list = field(default_factory=list)     # Issue: what changes for mods already installed

    def to_install(self) -> list:
        return [i for i in self.items if i.already_installed is None]

    def blocking(self) -> list:
        """Problems the user can NOT accept (only 'missing mod' problems can be accepted)."""
        out = [f"{i.project.title}: {x.text}" for i in self.items for x in i.issues
               if x.level == INCOMPATIBLE and x.kind != "missing_dep"]
        out += [x.text for x in self.conflicts + self.effects if x.level == INCOMPATIBLE and x.kind != "missing_dep"]
        return out

    def warnings(self) -> list:
        """Everything the user must accept explicitly before installing."""
        out = [f"{i.project.title}: {x.text}" for i in self.items for x in i.issues
               if x.level != COMPATIBLE and not (x.level == INCOMPATIBLE and x.kind != "missing_dep")]
        out += [x.text for x in self.conflicts + self.effects
                if not (x.level == INCOMPATIBLE and x.kind != "missing_dep")]
        out += [f"Required mod '{t}' could not be resolved: {why}" for t, why in self.unresolved]
        out += [f"'{t}' was matched to {j.filename} by its mod id only - not verified."
                for t, j, how in self.satisfied if "not verified" in how]
        return out


def pick_version(versions: list) -> Optional[RemoteVersion]:
    """Newest release; else newest beta; else newest alpha (the list is newest first)."""
    for kind in ("release", "beta", "alpha"):
        for v in versions:
            if v.version_type == kind and v.file is not None:
                return v
    return None


def resolve_plan(client, project: RemoteProject, version: RemoteVersion, index: InstalledIndex,
                 loader: str, mc: str, progress: Callable[[str], None] = lambda s: None) -> InstallPlan:
    """Build the install plan: the selected version + every REQUIRED dependency
    (recursively) that is not installed yet. Nothing is downloaded here."""
    plan = InstallPlan(loader=loader, mc=mc)
    root = PlanItem(project, version, "selected")
    plan.items.append(root)
    seen = {project.id}
    queue = [root]
    while queue:
        item = queue.pop(0)
        for dep in item.version.dependencies:
            if dep.kind in ("embedded", "tool"):
                continue  # already inside the jar / not a game mod
            pid = dep.project_id
            try:
                if not pid and dep.version_id:
                    pid = client.version(dep.version_id).project_id
                if not pid:
                    continue
                dproj = client.project(pid)
            except ApiNotFound:
                if dep.kind == "required":
                    plan.unresolved.append((f"project {pid or dep.version_id}", "it no longer exists online"))
                continue
            except ApiError as e:
                if dep.kind == "required":
                    plan.unresolved.append((f"project {pid}", str(e)))
                continue
            if dep.kind == "incompatible":
                inst = index.find_project(dproj.source, dproj.id)
                if inst is not None:
                    plan.conflicts.append(Issue(INCOMPATIBLE, f"{item.project.title} is marked incompatible with "
                                                              f"{dproj.title}, which is installed ({inst.filename})."))
                elif dproj.id in seen:
                    plan.conflicts.append(Issue(INCOMPATIBLE, f"{item.project.title} is marked incompatible with "
                                                              f"{dproj.title}, which is also in this plan."))
                continue
            if dep.kind == "optional":
                if dproj.title not in plan.optional and index.find_project(dproj.source, dproj.id) is None:
                    plan.optional.append(dproj.title)
                continue
            if dproj.id in seen:
                continue
            seen.add(dproj.id)
            progress(f"checking dependency {dproj.title}")
            inst = index.find_project(dproj.source, dproj.id)
            if inst is not None:
                plan.satisfied.append((dproj.title, inst, "installed (identified by checksum)"))
                have = index.versions.get((dproj.source, dproj.id))
                if dep.version_id and have and have != dep.version_id:
                    item.issues.append(Issue(POTENTIAL, f"Asks for one specific version of {dproj.title}; a "
                                                        f"different version is installed ({inst.filename})."))
                continue
            guess = index.find_mod_id(_id_guesses(dproj))
            if guess is not None:
                jar, mid = guess
                plan.satisfied.append((dproj.title, jar, f"matched by mod id '{mid}' (not verified)"))
                continue
            if len(plan.items) >= MAX_PLAN_ITEMS:
                plan.unresolved.append((dproj.title, "too many dependencies in one plan"))
                continue
            try:
                dv = client.version(dep.version_id) if dep.version_id else pick_version(
                    client.versions(dproj.id, loader, mc))
            except ApiError as e:
                plan.unresolved.append((dproj.title, str(e)))
                continue
            if dv is None:
                plan.unresolved.append((dproj.title, f"no version for {loader} {mc} online"))
                continue
            new = PlanItem(dproj, dv, f"required by {item.project.title}")
            plan.items.append(new)
            queue.append(new)
    for it in plan.items:
        it.issues = check_remote_version(it.version, it.project, loader, mc) + it.issues
    return plan


def finalize_plan(plan: InstallPlan, index: InstalledIndex, loader: str, mc: str) -> None:
    """After the downloads were read (item.jar set): find files this plan
    replaces, and check the whole mods folder as it WOULD be after installing."""
    jars = index.jars
    for item in plan.items:
        if item.jar is None:
            continue
        same = index.by_sha1.get(item.sha1)
        if same is not None:
            item.already_installed = same
            continue
        ids = {m.id for m in item.jar.top_mods(loader)}
        reps = []
        inst = index.find_project(item.project.source, item.project.id)
        if inst is not None:
            reps.append(inst)
        for j in jars:
            if os.path.normcase(j.filename) == os.path.normcase(item.filename) or \
                    ids & {m.id for m in j.top_mods(loader)}:
                reps.append(j)
        reps = list({j.filename: j for j in reps}.values())
        if reps and item.reason != "selected":
            # A dependency that is already installed (same mod id inside the jar):
            # keep the installed file - never replace a mod the user didn't select.
            item.already_installed = reps[0]
            plan.satisfied.append((item.project.title, reps[0], "installed (same mod id inside the jar)"))
            continue
        item.replaces = reps
    replaced = {j.filename for it in plan.to_install() for j in it.replaces}
    new_jars = [it.jar for it in plan.to_install() if it.jar is not None]
    after = [j for j in jars if j.filename not in replaced] + new_jars
    before_issues = check_jars(jars, loader, mc)
    after_issues = check_jars(after, loader, mc)
    for item in plan.to_install():
        if item.jar is not None:
            item.issues += after_issues.get(item.jar.filename, [])
    # Mods that are already installed and get a NEW problem through this change.
    for j in jars:
        if j.filename in replaced:
            continue
        old = {x.text for x in before_issues.get(j.filename, [])}
        for x in after_issues.get(j.filename, []):
            if x.text not in old:
                plan.effects.append(Issue(x.level, f"{j.filename}: {x.text}", x.kind))
