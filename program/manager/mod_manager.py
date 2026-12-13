#!/usr/bin/env python3
"""
Minecraft Mod Manager
=====================

A window (tkinter, same dark style as the Server Manager) to see, search,
install, update and remove server mods from Modrinth and CurseForge.

It uses the SAME config.json as server_manager.py and imports its code
(config loading, server detection, theme, the shared ServerFilesLock), so
nothing is configured twice.

    mod_api.py    Modrinth / CurseForge (search, versions, downloads)
    mod_files.py  paths, jar metadata, journaled install/remove, server log
    mod_deps.py   compatibility levels, version ranges, dependency resolution
    mod_manager.py  this file: ModService (all actions) + the window

SAFETY (data integrity comes first):
    * Mods are only changed while the server is verified STOPPED (java
      process check + RCON), and while holding the ServerFilesLock that the
      Server Manager also takes for starting the server and for backup copies.
      If the server state can't be verified, every change is disabled.
    * Downloads are verified (checksum + size + readable jar) in a staging
      folder first; the mods folder only ever sees verified files.
    * Every change is journaled and rolled back on failure or after a crash
      (see mod_files.py). Removed or replaced mods are moved to backups,
      never just deleted.
    * Replacing an existing mod and installing with warnings always needs an
      explicit tick in the install window.

Safe to change: texts, sizes, REFRESH_MS / STATUS_EVERY_S.
"""

from __future__ import annotations

import os
import queue
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Callable, Optional

import server_manager as sm
import mod_files as mf
import mod_deps as md
from mod_api import (ApiError, CurseForgeClient, ModrinthClient, PAGE_SIZE, RemoteProject, RemoteVersion,
                     curseforge_fingerprint, download_file)

APP_TITLE = "Minecraft Mod Manager"
LOG_FILE_NAME = "mod_manager.log"
INSTANCE_LOCK_NAME = "mod_manager.lock"
IDENTIFY_CACHE = "identify.json"
POSITIVE_CACHE_S = 30 * 86400   # a file Modrinth/CurseForge knows: re-check after 30 days
NEGATIVE_CACHE_S = 86400        # a file they don't know: re-check after 1 day


# =====================================================================
# MOD SERVICE - every action, without the window
# =====================================================================

class ModService:
    LOCK_WAIT_S = 5.0  # how long a mod change waits for the shared files lock

    def __init__(self, cfg, settings: mf.ModSettings, events):
        self.cfg = cfg
        self.s = settings
        self.events = events
        self.rcon = sm.RconClient(cfg.rcon_host, cfg.rcon_port, cfg.rcon_password, cfg.rcon_timeout_s)
        self.state_file = cfg.manager_dir / sm.STATE_FILE_NAME
        self.files_lock = sm.ServerFilesLock(cfg.manager_dir, "Mod Manager")
        self.clients = {"modrinth": ModrinthClient(), "curseforge": CurseForgeClient(settings.curseforge_key)}
        self._jar_cache: dict = {}
        self.jars: list = []
        self.manifest: dict = {}
        self.identified: dict = {}     # (source, project_id) -> JarInfo
        self.ident_versions: dict = {}  # (source, project_id) -> installed version id
        self.sources: dict = {}        # file name -> "Modrinth" / "CurseForge" / ...
        self.issues: dict = {}         # file name -> [Issue]
        self._ident = mf.read_json(settings.cache_dir / IDENTIFY_CACHE) or {}
        for key in ("modrinth", "curseforge", "cf_fp"):
            self._ident.setdefault(key, {})

    # ----- server state ----------------------------------------------------------
    def server_check(self, thorough: bool) -> tuple:
        """(safe_to_change_mods, explanation). thorough=True also asks RCON (slower)."""
        if sm.psutil is None:
            return False, "psutil is missing, so the server state can't be checked. Changes are disabled."
        try:
            det, pid = sm.detect_running_server(self.cfg, self.rcon, self.state_file, use_rcon=thorough)
        except Exception as e:  # never assume "stopped" when the check itself failed
            return False, f"Can't check whether the server is running ({e}). Changes are disabled."
        if det is sm.Detect.NONE:
            return True, "Server is stopped."
        if det is sm.Detect.FOUND:
            where = f" (PID {pid})" if pid else " (RCON answers)"
            return False, (f"The server is running, starting or stopping{where}. Mods can only be changed "
                           "while it is stopped - stop it in the Server Manager first.")
        return False, ("Can't tell whether the server is running: a Java process exists that Windows won't "
                       "let this program inspect. Changes are disabled to be safe.")

    def verify_server(self, thorough: bool) -> None:
        ok, why = self.server_check(thorough)
        if not ok:
            raise mf.FileOpError(why + " Nothing was changed.")

    def _with_lock(self, operation: str, fn: Callable):
        """SAFETY: every change to the mods folder runs inside the shared lock."""
        if not self.files_lock.acquire(operation, timeout=self.LOCK_WAIT_S):
            raise mf.FileOpError(f"Not now: {self.files_lock.describe_holder()} is using the server files. "
                                 "Nothing was changed. Try again when it has finished.")
        try:
            return fn()
        finally:
            self.files_lock.release()

    def lock_holder(self) -> Optional[str]:
        """Who is busy with the server files right now (None = nobody). The lock
        itself decides; the info file only provides the name for the message."""
        return None if self.files_lock.is_free() else self.files_lock.describe_holder()

    # ----- installed mods -------------------------------------------------------------
    def refresh(self) -> list:
        self.jars = mf.scan_mods(self.s.mods_dir, self._jar_cache)
        self.manifest = mf.load_manifest(self.s)
        self._rebuild_identified()
        self.issues = md.check_jars(self.jars, self.s.loader, self.s.mc_version) if self.s.loader else {}
        return self.jars

    def identify_online(self) -> str:
        """Ask Modrinth (and CurseForge, if enabled) which installed jars they know
        (by checksum). Results are cached in <mod_data_dir>/cache/identify.json."""
        now, notes = time.time(), []

        def stale(entry) -> bool:
            if not isinstance(entry, dict):
                return True
            age = now - float(entry.get("t", 0))
            return age > (NEGATIVE_CACHE_S if entry.get("none") else POSITIVE_CACHE_S)

        jars = list(self.jars)
        need = [j.sha1 for j in jars if stale(self._ident["modrinth"].get(j.sha1))]
        if need:
            try:
                found = self.clients["modrinth"].identify(need)
                for sha1 in need:
                    v = found.get(sha1)
                    self._ident["modrinth"][sha1] = ({"project_id": v.project_id, "version_id": v.id,
                                                      "version": v.version_number, "t": now} if v
                                                     else {"none": True, "t": now})
            except ApiError as e:
                notes.append(f"Modrinth: {e}")
        cf = self.clients["curseforge"]
        if cf.enabled:
            fps = {}
            for j in jars:
                fp = self._ident["cf_fp"].get(j.sha1)
                if fp is None:
                    try:
                        fp = curseforge_fingerprint(j.path.read_bytes())
                    except OSError:
                        continue
                    self._ident["cf_fp"][j.sha1] = fp
                fps[j.sha1] = int(fp)
            need = [s for s in fps if stale(self._ident["curseforge"].get(s))]
            if need:
                try:
                    found = cf.identify([fps[s] for s in need])
                    for sha1 in need:
                        v = found.get(fps[sha1])
                        self._ident["curseforge"][sha1] = ({"project_id": v.project_id, "version_id": v.id,
                                                            "version": v.version_number, "t": now} if v
                                                           else {"none": True, "t": now})
                except ApiError as e:
                    notes.append(f"CurseForge: {e}")
        try:
            mf.write_json_atomic(self.s.cache_dir / IDENTIFY_CACHE, self._ident)
        except OSError:
            pass  # only a cache
        self._rebuild_identified()
        known = sum(1 for j in jars if self.sources.get(j.filename))
        text = f"Identified {known} of {len(jars)} installed mods online (by checksum)."
        return text + (" Problems: " + "; ".join(notes) if notes else "")

    def _rebuild_identified(self) -> None:
        ident, versions, sources = {}, {}, {}
        for j in self.jars:
            labels = []
            e = mf.manifest_entry_for(self.manifest, j)
            if e and e.get("source") and e.get("project_id"):
                ident[(e["source"], str(e["project_id"]))] = j
                versions[(e["source"], str(e["project_id"]))] = e.get("version_id", "")
                labels.append({"modrinth": "Modrinth", "curseforge": "CurseForge"}.get(e["source"], e["source"]))
            for source, label in (("modrinth", "Modrinth"), ("curseforge", "CurseForge")):
                hit = self._ident[source].get(j.sha1)
                if isinstance(hit, dict) and hit.get("project_id"):
                    ident[(source, str(hit["project_id"]))] = j
                    versions[(source, str(hit["project_id"]))] = hit.get("version_id", "")
                    if label not in labels:
                        labels.append(label)
            sources[j.filename] = " + ".join(labels)
        self.identified, self.ident_versions, self.sources = ident, versions, sources

    def index(self) -> md.InstalledIndex:
        return md.InstalledIndex(self.jars, self.identified, self.ident_versions)

    # ----- browsing ----------------------------------------------------------------------
    def client(self, source: str):
        c = self.clients[source]
        if not c.enabled:
            raise ApiError(c.disabled_reason)
        return c

    def search(self, source: str, query: str, page: int, hide_client_only: bool) -> tuple:
        self._require_platform()
        return self.client(source).search(query, self.s.loader, self.s.mc_version, page, hide_client_only)

    def versions(self, project: RemoteProject) -> list:
        """[(RemoteVersion, [Issue])] for this server's loader + Minecraft version."""
        self._require_platform()
        vs = self.client(project.source).versions(project.id, self.s.loader, self.s.mc_version)
        return [(v, md.check_remote_version(v, project, self.s.loader, self.s.mc_version)) for v in vs]

    def _require_platform(self) -> None:
        if self.s.install_problems:
            raise mf.FileOpError(" ".join(self.s.install_problems))

    # ----- installing ----------------------------------------------------------------------
    def prepare_install(self, project: RemoteProject, version: RemoteVersion,
                        progress: Callable, cancel: threading.Event) -> md.InstallPlan:
        """Resolve dependencies, download + verify every file into the staging
        folder and check the result. Does NOT touch the mods folder."""
        self._require_platform()
        progress("reading the mods folder", 0.0)
        self.refresh()
        progress("identifying installed mods online", 0.0)
        note = self.identify_online()
        if "Problems:" in note:
            self.events.post("warn", note + " Dependency checks rely on mod ids instead.")
        client = self.client(project.source)
        index = self.index()
        plan = md.resolve_plan(client, project, version, index, self.s.loader, self.s.mc_version,
                               progress=lambda text: progress(text, 0.0))
        todo = []
        for it in plan.items:
            if it.version.file is None or not it.version.file.url:
                continue
            same = index.by_sha1.get((it.version.file.hashes.get("sha1") or "").lower())
            if same is not None:  # the identical file is already installed: no download
                it.sha1, it.jar = same.sha1, same
                continue
            todo.append(it)
        for n, it in enumerate(todo, 1):
            if cancel.is_set():
                raise ApiError("Cancelled.")
            label = f"downloading {it.filename} ({n}/{len(todo)})"
            try:
                path, sha1 = download_file(
                    it.version.file, self.s.staging_dir,
                    lambda done, total, lb=label: progress(lb, done / total if total else 0.0), cancel)
                mf.validate_download(path)
                it.staged, it.sha1 = path, sha1
                it.jar = mf.read_jar(path, filename=it.filename, sha1=sha1)
                if not mf.safe_jar_name(it.filename):
                    it.issues.append(md.Issue(md.INCOMPATIBLE, f"Unsafe file name {it.filename!r}."))
            except (ApiError, mf.FileOpError) as e:
                if cancel.is_set():
                    raise ApiError("Cancelled.") from None
                it.issues.append(md.Issue(md.INCOMPATIBLE, f"Download failed: {e}"))
        progress("checking compatibility", 1.0)
        md.finalize_plan(plan, self.index(), self.s.loader, self.s.mc_version)
        return plan

    def apply_plan(self, plan: md.InstallPlan, progress: Callable) -> str:
        items = [it for it in plan.to_install() if it.staged is not None]
        if not items:
            return "Nothing to install: everything in this plan is already installed."
        blocking = plan.blocking()
        if blocking:
            raise mf.FileOpError("Not installing: " + " | ".join(blocking))
        add = [mf.AddFile(it.filename, it.sha1, Path(it.staged)) for it in items]
        remove = list({os.path.normcase(j.filename): mf.RemoveFile(j.filename, j.sha1)
                       for it in items for j in it.replaces}.values())

        def work() -> str:
            backup = mf.apply_changes(self.s, "install", add, remove, self.verify_server,
                                      lambda text: progress(text, 0.0))
            entries = [{"file": it.filename, "sha1": it.sha1, "source": it.project.source,
                        "project_id": it.project.id, "version_id": it.version.id,
                        "version_number": it.version.version_number, "title": it.project.title,
                        "installed": mf.now_iso(), "reason": it.reason} for it in items]
            try:
                mf.update_manifest(self.s, entries, [r.name for r in remove])
            except OSError as e:  # installed.json is only advice; the files are already verified
                sm.get_log().warning("Could not update %s: %s", self.s.manifest_path, e)
            mf.finish_changes(self.s)
            return backup

        backup = self._with_lock("installing mods", work)
        for it in items:
            try:
                Path(it.staged).unlink()
            except OSError:
                pass
        names = ", ".join(it.filename for it in items)
        msg = f"Installed {len(items)} file(s): {names}."
        if remove:
            msg += f" Replaced {len(remove)} old file(s); they are kept in {backup}."
        return msg + " Start the server and use 'Check server log' to confirm everything loads."

    # ----- removing --------------------------------------------------------------------------
    def removal_effects(self, jars: list) -> list:
        """Problems the OTHER mods would get if these jars were removed."""
        if not self.s.loader:
            return []
        names = {j.filename for j in jars}
        before = md.check_jars(self.jars, self.s.loader, self.s.mc_version)
        after = md.check_jars([j for j in self.jars if j.filename not in names], self.s.loader, self.s.mc_version)
        out = []
        for fname, issues in after.items():
            old = {i.text for i in before.get(fname, [])}
            out += [f"{fname}: {i.text}" for i in issues if i.text not in old]
        return out

    def remove(self, jars: list, progress: Callable) -> str:
        remove = [mf.RemoveFile(j.filename, j.sha1) for j in jars]

        def work() -> str:
            backup = mf.apply_changes(self.s, "remove", [], remove, self.verify_server,
                                      lambda text: progress(text, 0.0))
            try:
                mf.update_manifest(self.s, [], [r.name for r in remove])
            except OSError as e:
                sm.get_log().warning("Could not update %s: %s", self.s.manifest_path, e)
            mf.finish_changes(self.s)
            return backup

        backup = self._with_lock("removing mods", work)
        return (f"Removed {len(remove)} file(s): {', '.join(r.name for r in remove)}. "
                f"They are kept in {backup} (copy them back into the mods folder to undo).")

    def recover(self) -> str:
        def work() -> str:
            self.verify_server(True)
            return mf.recover(self.s)
        return self._with_lock("recovering an interrupted mod change", work)


# =====================================================================
# WINDOW
# =====================================================================

tk, ttk, messagebox = sm.tk, sm.ttk, sm.messagebox
THEME = sm.THEME
LEVEL_TAG = {md.COMPATIBLE: "ok", md.UNKNOWN: "unknown", md.POTENTIAL: "warn", md.INCOMPATIBLE: "bad"}


def fmt_count(n: int) -> str:
    for div, unit in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "k")):
        if n >= div:
            return f"{n / div:.1f}{unit}"
    return str(n)


def short_level(issues: list) -> str:
    return md.LEVEL_TEXT[md.level_of(issues)]


def open_folder(path: Path) -> None:
    if not path.is_dir():  # SAFETY: opening a folder never creates it (a typo stays visible)
        raise OSError("this folder does not exist yet")
    if sm.IS_WINDOWS:
        os.startfile(str(path))  # type: ignore[attr-defined]


if tk is not None:

    def _style_tree_tags(tree) -> None:
        tree.tag_configure("ok", foreground=sm.STATE_COLORS["RUNNING"])
        tree.tag_configure("warn", foreground=THEME["warn"])
        tree.tag_configure("bad", foreground=THEME["error"])
        tree.tag_configure("unknown", foreground=THEME["fg_dim"])

    def _scrolled_tree(parent, columns: tuple, headings: tuple, widths: tuple, height: int, select="browse"):
        frame = ttk.Frame(parent)
        tree = ttk.Treeview(frame, columns=columns, show="headings", height=height, selectmode=select)
        for col, text, width in zip(columns, headings, widths):
            tree.heading(col, text=text)
            tree.column(col, width=width, minwidth=40, anchor="w", stretch=True)
        sb = ttk.Scrollbar(frame, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        _style_tree_tags(tree)
        return frame, tree

    def _text_box(parent, height: int, width: int = 80):
        frame = ttk.Frame(parent)
        text = tk.Text(frame, height=height, width=width, wrap="word", state="disabled")
        sm.style_text(text)
        sb = ttk.Scrollbar(frame, command=text.yview)
        text.configure(yscrollcommand=sb.set)
        text.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        for tag, color in (("ok", sm.STATE_COLORS["RUNNING"]), ("warn", THEME["warn"]), ("bad", THEME["error"]),
                           ("unknown", THEME["fg_dim"]), ("dim", THEME["fg_dim"])):
            text.tag_configure(tag, foreground=color)
        text.tag_configure("head", font=("Segoe UI", 10, "bold"))
        return frame, text

    def _set_text(text, parts: list) -> None:
        """parts: [(string, tag or "")]"""
        text.configure(state="normal")
        text.delete("1.0", "end")
        for s, tag in parts:
            text.insert("end", s, tag)
        text.configure(state="disabled")

    class PlanDialog(tk.Toplevel):
        """Shows the install plan and asks for confirmation. on_confirm(plan) runs on Install."""

        def __init__(self, app, plan: md.InstallPlan, on_confirm: Callable):
            super().__init__(app)
            self.plan, self.on_confirm = plan, on_confirm
            root = plan.items[0]
            self.title(f"Install {root.project.title}")
            self.configure(bg=THEME["bg"])
            self.transient(app)
            self.minsize(820, 520)
            body = ttk.Frame(self, padding=12)
            body.pack(fill="both", expand=True)
            body.columnconfigure(0, weight=1)
            body.rowconfigure(1, weight=1)
            body.rowconfigure(2, weight=1)
            ttk.Label(body, text=f"{root.project.title} {root.version.version_number}  -  server: "
                                 f"{plan.loader} {plan.mc}", font=("Segoe UI", 11, "bold")).grid(
                row=0, column=0, sticky="w")
            frame, tree = _scrolled_tree(body, ("action", "mod", "version", "file", "check", "why"),
                                         ("Action", "Mod", "Version", "File", "Check", "Why"),
                                         (150, 160, 110, 220, 150, 160), 8)
            frame.grid(row=1, column=0, sticky="nsew", pady=6)
            for it in plan.items:
                if it.already_installed is not None:
                    action, file = "already installed", it.already_installed.filename
                elif it.replaces:
                    action, file = "UPDATE / REPLACE", it.filename
                else:
                    action, file = "install", it.filename
                tree.insert("", "end", values=(action, it.project.title, it.version.version_number, file,
                                               short_level(it.issues) if it.already_installed is None else "-",
                                               it.reason), tags=(LEVEL_TAG[it.level],))
            for title, jar, how in plan.satisfied:
                tag = "warn" if "not verified" in how else "ok"
                tree.insert("", "end", values=("keep installed", title, jar.version, jar.filename, "-", how),
                            tags=(tag,))
            for title, why in plan.unresolved:
                tree.insert("", "end", values=("MISSING", title, "-", "-", "Unknown", why), tags=("bad",))
            tframe, text = _text_box(body, 10)
            tframe.grid(row=2, column=0, sticky="nsew")
            parts = []
            replaced = [(it, j) for it in plan.to_install() for j in it.replaces]
            if replaced:
                parts.append(("Files that will be REPLACED (the old file is kept in the mod backups folder):\n", "head"))
                parts += [(f"  {j.filename}  ->  {it.filename}\n", "warn") for it, j in replaced]
            blocking = plan.blocking()
            if blocking:
                parts.append(("\nCan't install (incompatible):\n", "head"))
                parts += [(f"  - {b}\n", "bad") for b in blocking]
            warnings = plan.warnings()
            if warnings:
                parts.append(("\nWarnings - read before installing:\n", "head"))
                parts += [(f"  - {w}\n", "warn") for w in warnings]
            if plan.optional:
                parts.append(("\nOptional mods that are NOT installed automatically: ", "head"))
                parts.append((", ".join(plan.optional) + "\n", "dim"))
            if not plan.to_install():
                parts.append(("\nEverything in this plan is already installed - nothing to do.\n", "ok"))
            elif not blocking and not warnings:
                parts.append(("\nNo problems found in the metadata.\n", "ok"))
            parts.append(("\n" + md.COMPAT_NOTE + "\n", "dim"))
            _set_text(text, parts)
            opts = ttk.Frame(body)
            opts.grid(row=3, column=0, sticky="we", pady=(8, 0))
            self.replace_var = tk.BooleanVar(value=False)
            self.accept_var = tk.BooleanVar(value=False)
            self.need_replace, self.need_accept = bool(replaced), bool(warnings)
            if replaced:
                ttk.Checkbutton(opts, text="Replace the files listed above (old files go to the mod backups folder)",
                                variable=self.replace_var, command=self._update).pack(anchor="w")
            if warnings:
                ttk.Checkbutton(opts, text="I have read the warnings and want to install anyway",
                                variable=self.accept_var, command=self._update).pack(anchor="w")
            btns = ttk.Frame(body)
            btns.grid(row=4, column=0, sticky="e", pady=(8, 0))
            self.install_btn = ttk.Button(btns, text="Install", command=self._on_install)
            self.install_btn.pack(side="left", padx=4)
            ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="left")
            self.blocked = bool(blocking) or not any(it.staged for it in plan.to_install())
            self._update()
            sm.dark_title_bar(self)
            self.grab_set()

        def _update(self) -> None:
            ok = (not self.blocked and (not self.need_replace or self.replace_var.get())
                  and (not self.need_accept or self.accept_var.get()))
            self.install_btn.state(["!disabled"] if ok else ["disabled"])

        def _on_install(self) -> None:
            if self.install_btn.instate(["disabled"]):
                return
            self.destroy()
            self.on_confirm(self.plan)

    class LogDialog(tk.Toplevel):
        def __init__(self, app, result: dict, last_change: Optional[float]):
            super().__init__(app)
            self.title("Server log check")
            self.configure(bg=THEME["bg"])
            self.transient(app)
            self.minsize(760, 420)
            body = ttk.Frame(self, padding=12)
            body.pack(fill="both", expand=True)
            body.columnconfigure(0, weight=1)
            body.rowconfigure(0, weight=1)
            frame, text = _text_box(body, 22, 100)
            frame.grid(row=0, column=0, sticky="nsew")
            parts = []
            if result["log"] is None:
                parts.append(("No logs/latest.log yet - start the server once first.\n", "warn"))
            else:
                parts.append((f"{result['log']}  (written {mf.fmt_time(result['log_time'])})\n", "head"))
                if last_change and result["log_time"] and result["log_time"] < last_change:
                    parts.append(("This log is OLDER than the last mod change - start the server to test "
                                  "the current mods.\n", "warn"))
                findings = result["findings"]
                if not findings:
                    parts.append(("No mod loading problems found in this log.\n", "ok"))
                for no, lvl, line in findings:
                    parts.append((f"  line {no}: {line}\n", {"error": "bad", "warn": "warn"}.get(lvl, "dim")))
            if result.get("crash"):
                parts.append((f"\nNewest crash report: {result['crash']} ({mf.fmt_time(result['crash_time'])})\n",
                              "head"))
                for no, lvl, line in result.get("crash_findings", []):
                    parts.append((f"  line {no}: {line}\n", "bad" if lvl == "error" else "dim"))
            parts.append(("\nOnly known patterns are shown. The full log is in the server's logs folder.\n", "dim"))
            _set_text(text, parts)
            ttk.Button(body, text="Close", command=self.destroy).grid(row=1, column=0, sticky="e", pady=(8, 0))
            sm.dark_title_bar(self)

    class ModManagerApp(tk.Tk):
        REFRESH_MS = 150
        STATUS_EVERY_S = 2.0
        MAX_MESSAGE_LINES = 500

        def __init__(self, svc: ModService):
            super().__init__()
            self.svc = svc
            self.s = svc.s
            self.title(sm.window_title(svc.cfg, APP_TITLE))
            self.minsize(1000, 700)
            sm.apply_dark_theme(self)
            self._extra_styles()
            self._jobs: "queue.Queue" = queue.Queue()
            self._busy: Optional[str] = None
            self._busy_writes = False
            self._cancel = threading.Event()
            self._stop = threading.Event()
            self._recheck = threading.Event()  # wakes the status thread early (a job just ended)
            self._status =(False, "Checking the server state...", None, None)
            self._projects: dict = {}
            self._versions: dict = {}
            self._page, self._total = 0, 0
            self._search_args: Optional[tuple] = None
            self._last_change: Optional[float] = None
            self._build()
            sm.dark_title_bar(self)
            self.protocol("WM_DELETE_WINDOW", self.on_close)
            threading.Thread(target=self._status_loop, name="status", daemon=True).start()
            self.after(self.REFRESH_MS, self._tick)
            self.after(50, self.on_identify)  # read the mods folder + identify them online

        # ----- layout ------------------------------------------------------------------
        def _extra_styles(self) -> None:
            t = THEME
            style = ttk.Style(self)
            style.configure("TNotebook", background=t["bg"], bordercolor=t["border"])
            style.configure("TNotebook.Tab", background=t["button"], foreground=t["fg"], padding=(12, 4))
            style.map("TNotebook.Tab", background=[("selected", t["select"]), ("active", t["button_hot"])])

        def _build(self) -> None:
            root = ttk.Frame(self, padding=10)
            root.pack(fill="both", expand=True)
            root.columnconfigure(0, weight=1)
            root.rowconfigure(1, weight=3)
            root.rowconfigure(3, weight=1)
            # Status
            st = ttk.LabelFrame(root, text="Status", padding=8)
            st.grid(row=0, column=0, sticky="we")
            st.columnconfigure(1, weight=1)
            self.dot = tk.Canvas(st, width=14, height=14, highlightthickness=0, bg=THEME["bg"])
            self.dot.grid(row=0, column=0, sticky="w")
            self.server_var = tk.StringVar()
            ttk.Label(st, textvariable=self.server_var, font=("Segoe UI", 11, "bold"), wraplength=900).grid(
                row=0, column=1, sticky="w")
            self.recover_btn = ttk.Button(st, text="Recover...", command=self.on_recover)
            self.platform_var = tk.StringVar()
            ttk.Label(st, textvariable=self.platform_var, wraplength=950).grid(row=1, column=1, sticky="w")
            self.problem_var = tk.StringVar()
            ttk.Label(st, textvariable=self.problem_var, foreground=THEME["error"], wraplength=950).grid(
                row=2, column=1, sticky="w")
            # Tabs
            self.tabs = ttk.Notebook(root)
            self.tabs.grid(row=1, column=0, sticky="nsew", pady=(8, 0))
            self._build_installed_tab()
            self._build_browse_tab()
            # Progress
            pf = ttk.Frame(root)
            pf.grid(row=2, column=0, sticky="we", pady=(6, 0))
            pf.columnconfigure(1, weight=1)
            self.progress = ttk.Progressbar(pf, length=260, maximum=100)
            self.progress.grid(row=0, column=0, sticky="w")
            self.op_var = tk.StringVar(value="Ready.")
            ttk.Label(pf, textvariable=self.op_var).grid(row=0, column=1, sticky="w", padx=8)
            self.cancel_btn = ttk.Button(pf, text="Cancel download", command=self._cancel.set)
            self.cancel_btn.grid(row=0, column=2, sticky="e")
            # Messages
            mfr = ttk.LabelFrame(root, text="Messages", padding=4)
            mfr.grid(row=3, column=0, sticky="nsew", pady=(6, 0))
            mfr.columnconfigure(0, weight=1)
            mfr.rowconfigure(0, weight=1)
            frame, self.messages = _text_box(mfr, 6)
            frame.grid(row=0, column=0, sticky="nsew")

        def _build_installed_tab(self) -> None:
            tab = ttk.Frame(self.tabs, padding=8)
            self.tabs.add(tab, text="Installed mods")
            tab.columnconfigure(0, weight=1)
            tab.rowconfigure(1, weight=3)
            tab.rowconfigure(2, weight=1)
            bar = ttk.Frame(tab)
            bar.grid(row=0, column=0, sticky="we", pady=(0, 6))
            self.btn = {}
            for key, text, cmd in (("refresh", "Refresh", self.on_refresh),
                                   ("identify", "Identify online", self.on_identify),
                                   ("remove", "Remove selected...", self.on_remove),
                                   ("log", "Check server log...", self.on_check_log),
                                   ("mods", "Open mods folder", lambda: self._open(self.s.mods_dir)),
                                   ("backups", "Open mod backups", lambda: self._open(self.s.backups_dir))):
                b = ttk.Button(bar, text=text, command=cmd)
                b.pack(side="left", padx=(0, 4))
                self.btn[key] = b
            self.count_var = tk.StringVar()
            ttk.Label(bar, textvariable=self.count_var).pack(side="right")
            frame, self.inst_tree = _scrolled_tree(
                tab, ("file", "name", "version", "loader", "mc", "source", "check"),
                ("File", "Name", "Version", "Loader", "Minecraft", "Source", "Check"),
                (240, 170, 120, 70, 110, 110, 150), 14, select="extended")
            frame.grid(row=1, column=0, sticky="nsew")
            self.inst_tree.bind("<<TreeviewSelect>>", lambda e: self._show_installed_details())
            dframe, self.inst_details = _text_box(tab, 6)
            dframe.grid(row=2, column=0, sticky="nsew", pady=(6, 0))

        def _build_browse_tab(self) -> None:
            tab = ttk.Frame(self.tabs, padding=8)
            self.tabs.add(tab, text="Browse & install")
            tab.columnconfigure(0, weight=3)
            tab.columnconfigure(1, weight=2)
            tab.rowconfigure(1, weight=3)
            tab.rowconfigure(3, weight=1)
            bar = ttk.Frame(tab)
            bar.grid(row=0, column=0, columnspan=2, sticky="we", pady=(0, 6))
            ttk.Label(bar, text="Source:").pack(side="left")
            self.source_var = tk.StringVar(value="Modrinth")
            ttk.Combobox(bar, textvariable=self.source_var, values=("Modrinth", "CurseForge"), width=12,
                         state="readonly").pack(side="left", padx=(4, 10))
            ttk.Label(bar, text="Search:").pack(side="left")
            self.query_var = tk.StringVar()
            entry = ttk.Entry(bar, textvariable=self.query_var, width=36)
            entry.pack(side="left", padx=4)
            entry.bind("<Return>", lambda e: self.on_search())
            self.btn["search"] = ttk.Button(bar, text="Search", command=self.on_search)
            self.btn["search"].pack(side="left")
            self.hide_client_var = tk.BooleanVar(value=True)
            ttk.Checkbutton(bar, text="Hide client-only mods (Modrinth)", variable=self.hide_client_var).pack(
                side="left", padx=10)
            frame, self.res_tree = _scrolled_tree(tab, ("name", "author", "downloads", "server"),
                                                  ("Mod", "Author", "Downloads", "Server side"),
                                                  (230, 120, 80, 90), 12)
            frame.grid(row=1, column=0, sticky="nsew", padx=(0, 6))
            self.res_tree.bind("<<TreeviewSelect>>", lambda e: self.on_project_selected())
            frame, self.ver_tree = _scrolled_tree(tab, ("version", "type", "mc", "loaders", "date", "check"),
                                                  ("Version", "Type", "Minecraft", "Loaders", "Published", "Check"),
                                                  (120, 55, 90, 80, 80, 140), 12)
            frame.grid(row=1, column=1, sticky="nsew")
            self.ver_tree.bind("<<TreeviewSelect>>", lambda e: self._show_version_details())
            pages = ttk.Frame(tab)
            pages.grid(row=2, column=0, sticky="we", pady=4)
            self.btn["prev"] = ttk.Button(pages, text="< Prev", command=lambda: self._go_page(-1))
            self.btn["prev"].pack(side="left")
            self.page_var = tk.StringVar(value="")
            ttk.Label(pages, textvariable=self.page_var).pack(side="left", padx=8)
            self.btn["next"] = ttk.Button(pages, text="Next >", command=lambda: self._go_page(1))
            self.btn["next"].pack(side="left")
            self.btn["install"] = ttk.Button(tab, text="Install selected version...", command=self.on_install)
            self.btn["install"].grid(row=2, column=1, sticky="e", pady=4)
            dframe, self.browse_details = _text_box(tab, 7)
            dframe.grid(row=3, column=0, columnspan=2, sticky="nsew")

        # ----- background jobs ------------------------------------------------------------
        def run_job(self, label: str, fn: Callable, on_done: Optional[Callable] = None,
                    writes: bool = False) -> bool:
            """Run fn in a worker thread (one job at a time). on_done(result) runs in the window."""
            if self._busy:
                self.msg("warn", f"Please wait: {self._busy} is still running.")
                return False
            self._busy, self._busy_writes = label, writes
            self._cancel.clear()
            self.op_var.set(label + "...")
            self.progress["value"] = 0

            def work():
                try:
                    res, err = fn(), None
                except (mf.FileOpError, ApiError, sm.ManagerError) as e:
                    res, err = None, str(e)
                except Exception as e:
                    sm.get_log().error("Unexpected error in %s:\n%s", label, traceback.format_exc())
                    res, err = None, f"Unexpected error in {label}: {e}. See {LOG_FILE_NAME}."
                self._jobs.put((label, on_done, res, err))

            # SAFETY: a job that writes files is a non-daemon thread, so Python
            # never cuts it off in the middle when the program exits.
            threading.Thread(target=work, name=f"job-{label}", daemon=not writes).start()
            self._update_buttons()
            return True

        def _progress(self, text: str, frac: float) -> None:
            """Called from worker threads: goes through the EventBus to the window."""
            self.svc.events.post("progress", phase=text, fraction=frac)

        def _status_loop(self) -> None:
            """Background: is the server running? is the files lock taken? (every 2 s)"""
            while not self._stop.is_set():
                try:
                    ok, text = self.svc.server_check(thorough=False)
                    holder = self.svc.lock_holder()
                    journal = mf.pending_journal(self.s)
                    self._status = (ok, text, holder, journal)
                except Exception as e:  # never let the status check die silently
                    self._status = (False, f"Status check failed: {e}", None, None)
                self._recheck.wait(self.STATUS_EVERY_S)
                self._recheck.clear()

        def _tick(self) -> None:
            if self._stop.is_set():
                return
            try:
                for ev in self.svc.events.drain():
                    if ev.kind == "progress":
                        self.op_var.set(ev.data.get("phase", ""))
                        self.progress["value"] = 100 * float(ev.data.get("fraction", 0.0))
                    elif ev.message:
                        self._add_message(ev.kind, ev.message)
                while True:
                    try:
                        label, on_done, res, err = self._jobs.get_nowait()
                    except queue.Empty:
                        break
                    self._busy, self._busy_writes = None, False
                    self._recheck.set()  # the job's files lock is released: refresh the status now
                    self.progress["value"] = 0
                    if err:
                        self.op_var.set(f"{label}: failed.")
                        self.msg("error", err)
                    else:
                        self.op_var.set("Ready.")
                        if on_done:
                            on_done(res)
                self._update_status()
            except Exception:
                sm.get_log().error("Window refresh failed:\n%s", traceback.format_exc())
            self.after(self.REFRESH_MS, self._tick)

        # ----- status + buttons ------------------------------------------------------------
        def can_change(self) -> tuple:
            """(allowed, reason) for installing/removing right now (the real check
            happens again under the lock, just before the change)."""
            ok, text, holder, journal = self._status
            if self.s.problems:
                return False, " ".join(self.s.problems)
            if journal is not None:
                return False, "An earlier mod change was interrupted - press Recover first."
            if not ok:
                return False, text
            if holder:
                return False, f"Busy: {holder} is using the server files."
            if self._busy:
                return False, f"Busy: {self._busy}."
            return True, ""

        def _update_status(self) -> None:
            ok, text, holder, journal = self._status
            if journal is not None:
                color = THEME["error"]
                line = (f"Interrupted mod change found ({journal.get('op', '?')}, started "
                        f"{journal.get('started', '?')}). Press Recover to undo it safely.")
                if not self.recover_btn.winfo_manager():
                    self.recover_btn.grid(row=0, column=2, sticky="e")
            else:
                if self.recover_btn.winfo_manager():
                    self.recover_btn.grid_remove()
                if not ok:
                    color, line = THEME["error"], text
                elif holder:
                    color, line = THEME["warn"], f"Server is stopped. Busy: {holder} is using the server files."
                else:
                    color, line = sm.STATE_COLORS["RUNNING"], "Server is stopped - mods can be changed."
            self.server_var.set(line)
            self.dot.delete("all")
            self.dot.create_oval(2, 2, 12, 12, fill=color, outline="")
            s = self.s
            mc = f"{s.mc_version} ({s.mc_from})" if s.mc_version else "unknown"
            ld = f"{s.loader} ({s.loader_from})" if s.loader else "unknown"
            cf = "on" if self.svc.clients["curseforge"].enabled else "off (no API key)"
            self.platform_var.set(f"Minecraft {mc}   |   Loader {ld}   |   Mods folder {s.mods_dir}   |   "
                                  f"Modrinth on, CurseForge {cf}")
            self.problem_var.set(" ".join(s.problems + s.install_problems))
            self._update_buttons()

        def _update_buttons(self) -> None:
            allowed, _ = self.can_change()
            busy = bool(self._busy)
            platform_ok = not self.s.install_problems
            self._enable("remove", allowed and bool(self.inst_tree.selection()))
            self._enable("install", allowed and platform_ok and bool(self.ver_tree.selection()))
            for key in ("refresh", "identify", "search", "log"):
                self._enable(key, not busy)
            self._enable("search", not busy and platform_ok)
            self._enable("prev", not busy and self._search_args is not None and self._page > 0)
            self._enable("next", not busy and self._search_args is not None
                         and (self._page + 1) * PAGE_SIZE < self._total)
            if self._busy and not self._busy_writes and self._busy.startswith("Preparing"):
                self.cancel_btn.state(["!disabled"])
            else:
                self.cancel_btn.state(["disabled"])
            self.recover_btn.state(["!disabled"] if not busy else ["disabled"])

        def _enable(self, key: str, on: bool) -> None:
            self.btn[key].state(["!disabled"] if on else ["disabled"])

        def msg(self, kind: str, text: str) -> None:
            self.svc.events.post(kind, text)

        def _add_message(self, kind: str, text: str) -> None:
            self.messages.configure(state="normal")
            tag = {"warn": "warn", "error": "bad"}.get(kind, "")
            self.messages.insert("end", f"{time.strftime('%H:%M:%S')}  {text}\n", tag)
            lines = int(self.messages.index("end-1c").split(".")[0])
            if lines > self.MAX_MESSAGE_LINES:
                self.messages.delete("1.0", f"{lines - self.MAX_MESSAGE_LINES}.0")
            self.messages.see("end")
            self.messages.configure(state="disabled")

        def report_callback_exception(self, exc, val, tb) -> None:
            sm.get_log().error("Error in the window:\n%s", "".join(traceback.format_exception(exc, val, tb)))
            self.msg("error", f"Internal error in the window: {val}. See {LOG_FILE_NAME}.")

        def _open(self, path: Path) -> None:
            try:
                open_folder(path)
            except OSError as e:
                self.msg("error", f"Can't open {path}: {e}")

        # ----- installed tab ------------------------------------------------------------
        def on_refresh(self) -> None:
            self.run_job("Reading the mods folder", self.svc.refresh, self._show_installed)

        def on_identify(self) -> None:
            def work():
                self.svc.refresh()
                return self.svc.identify_online()
            self.run_job("Identifying mods online", work, lambda text: (self.msg("info", text),
                                                                        self._show_installed(self.svc.jars)))

        def _show_installed(self, jars: list) -> None:
            selected = set(self.inst_tree.selection())
            self.inst_tree.delete(*self.inst_tree.get_children())
            loader = self.s.loader
            for j in jars:
                top = j.top_mods(loader)
                mc = md.fmt_ranges(top[0].depends.get("minecraft", [])) if top and \
                    top[0].depends.get("minecraft") else ""
                issues = self.svc.issues.get(j.filename, [])
                level = md.level_of(issues) if loader else md.UNKNOWN
                self.inst_tree.insert("", "end", iid=j.filename, values=(
                    j.filename, j.title, j.version, ", ".join(j.loaders) or "?", mc,
                    self.svc.sources.get(j.filename) or "-", md.LEVEL_TEXT[level]), tags=(LEVEL_TAG[level],))
            for iid in selected:
                if self.inst_tree.exists(iid):
                    self.inst_tree.selection_add(iid)
            problems = sum(1 for j in jars if md.level_of(self.svc.issues.get(j.filename, [])) == md.INCOMPATIBLE)
            self.count_var.set(f"{len(jars)} mod files" + (f", {problems} with problems" if problems else ""))
            self._show_installed_details()

        def _selected_jars(self) -> list:
            by_name = {j.filename: j for j in self.svc.jars}
            return [by_name[i] for i in self.inst_tree.selection() if i in by_name]

        def _show_installed_details(self) -> None:
            jars = self._selected_jars()
            if not jars:
                _set_text(self.inst_details, [("Select a mod to see details. " + md.COMPAT_NOTE, "dim")])
                self._update_buttons()
                return
            j = jars[0]
            parts = [(f"{j.title}  {j.version}\n", "head"),
                     (f"File {j.filename}  ({j.size / 1024:.0f} KB, sha1 {j.sha1[:12]}...)\n", "dim")]
            for m in j.top_mods(self.s.loader):
                deps = ", ".join(f"{k} {md.fmt_ranges(v)}" for k, v in m.depends.items()) or "none"
                parts.append((f"Mod id '{m.id}' ({m.loader}), requires: {deps}\n", ""))
            issues = self.svc.issues.get(j.filename, [])
            if not issues:
                parts.append(("No problems found in the metadata.\n", "ok"))
            for i in issues:
                parts.append((f"[{md.LEVEL_TEXT[i.level]}] {i.text}\n", LEVEL_TAG[i.level]))
            if len(jars) > 1:
                parts.append((f"\n{len(jars)} files selected.\n", "dim"))
            _set_text(self.inst_details, parts)
            self._update_buttons()

        def on_remove(self) -> None:
            jars = self._selected_jars()
            allowed, why = self.can_change()
            if not jars:
                return
            if not allowed:
                self.msg("error", f"Can't remove now: {why}")
                return
            effects = self.svc.removal_effects(jars)
            text = "Remove these mod files?\n\n" + "\n".join(f"  {j.filename}" for j in jars[:15])
            if len(jars) > 15:
                text += f"\n  ... and {len(jars) - 15} more"
            text += ("\n\nThey are MOVED to the mod backups folder (not deleted), so you can put them back.")
            if effects:
                text += "\n\nWARNING - other mods will be affected:\n" + "\n".join(f"  {e}" for e in effects[:10])
            if not messagebox.askyesno("Remove mods", text, icon="warning" if effects else "question", parent=self):
                return
            self.run_job("Removing mods", lambda: self.svc.remove(jars, self._progress), self._after_change,
                         writes=True)

        def _after_change(self, message: str) -> None:
            self._last_change = time.time()
            self.msg("info", message)
            self.on_refresh_later()

        def on_refresh_later(self) -> None:
            self.after(10, self.on_refresh)

        def on_check_log(self) -> None:
            self.run_job("Reading the server log", lambda: mf.analyze_server_log(self.s.server_dir),
                         lambda res: LogDialog(self, res, self._last_change))

        def on_recover(self) -> None:
            if not messagebox.askyesno(
                    "Recover", "A mod change was interrupted (crash or power cut).\n\nUndo it now? Every file "
                    "it touched is put back as it was before (from the mod backups). The server must be stopped.",
                    parent=self):
                return
            self.run_job("Recovering", self.svc.recover, self._after_change, writes=True)

        # ----- browse tab ------------------------------------------------------------------
        def _source(self) -> str:
            return "curseforge" if self.source_var.get() == "CurseForge" else "modrinth"

        def on_search(self) -> None:
            self._search_args = (self._source(), self.query_var.get().strip(), self.hide_client_var.get())
            self._page = 0
            self._run_search()

        def _go_page(self, delta: int) -> None:
            if self._search_args is None:
                return
            self._page = max(0, self._page + delta)
            self._run_search()

        def _run_search(self) -> None:
            source, query, hide = self._search_args
            page = self._page
            self.run_job("Searching", lambda: self.svc.search(source, query, page, hide), self._show_results)

        def _show_results(self, res: tuple) -> None:
            projects, total = res
            self._total = total
            self._projects = {p.id: p for p in projects}
            self.res_tree.delete(*self.res_tree.get_children())
            self.ver_tree.delete(*self.ver_tree.get_children())
            self._versions = {}
            for p in projects:
                if self.res_tree.exists(p.id):
                    continue
                side = {"unsupported": "client only"}.get(p.server_side, p.server_side or "?")
                self.res_tree.insert("", "end", iid=p.id, values=(p.title, p.author, fmt_count(p.downloads), side),
                                     tags=("bad",) if p.server_side == "unsupported" else ())
            pages = max(1, -(-total // PAGE_SIZE))
            self.page_var.set(f"Page {self._page + 1} of {pages}  ({total} results)" if total else "No results")
            _set_text(self.browse_details, [("Select a mod to see its versions for this server.", "dim")])

        def on_project_selected(self) -> None:
            sel = self.res_tree.selection()
            p = self._projects.get(sel[0]) if sel else None
            if p is None:
                return
            parts = [(f"{p.title}", "head"), (f"  by {p.author}\n" if p.author else "\n", "dim"),
                     (p.summary + "\n", ""), (p.url + "\n", "dim")]
            _set_text(self.browse_details, parts)
            self.run_job("Loading versions", lambda: self.svc.versions(p), lambda vs: self._show_versions(p, vs))

        def _show_versions(self, project: RemoteProject, versions: list) -> None:
            self.ver_tree.delete(*self.ver_tree.get_children())
            self._versions = {}
            for v, issues in versions:
                self._versions[v.id] = (project, v, issues)
                lvl = md.level_of(issues)
                self.ver_tree.insert("", "end", iid=v.id, values=(
                    v.version_number, v.version_type, ", ".join(v.game_versions[:3]),
                    ", ".join(v.loaders), v.published[:10], md.LEVEL_TEXT[lvl]), tags=(LEVEL_TAG[lvl],))
            if not versions:
                self.msg("warn", f"{project.title}: no version for {self.s.loader} {self.s.mc_version}.")
            self._update_buttons()

        def _show_version_details(self) -> None:
            sel = self.ver_tree.selection()
            entry = self._versions.get(sel[0]) if sel else None
            if entry is None:
                return
            p, v, issues = entry
            req = [d for d in v.dependencies if d.kind == "required"]
            opt = [d for d in v.dependencies if d.kind == "optional"]
            parts = [(f"{p.title} {v.version_number}", "head"),
                     (f"  ({v.version_type}, {v.file.filename if v.file else 'no file'})\n", "dim"),
                     (f"Minecraft: {', '.join(v.game_versions) or '?'}   Loaders: {', '.join(v.loaders) or '?'}\n", ""),
                     (f"Dependencies: {len(req)} required, {len(opt)} optional (resolved when you press Install)\n", "")]
            if not issues:
                parts.append(("No problems in the online metadata. The downloaded jar is checked too before "
                              "anything is installed.\n", "ok"))
            for i in issues:
                parts.append((f"[{md.LEVEL_TEXT[i.level]}] {i.text}\n", LEVEL_TAG[i.level]))
            _set_text(self.browse_details, parts)
            self._update_buttons()

        def on_install(self) -> None:
            sel = self.ver_tree.selection()
            entry = self._versions.get(sel[0]) if sel else None
            if entry is None:
                return
            allowed, why = self.can_change()
            if not allowed:
                self.msg("error", f"Can't install now: {why}")
                return
            project, version, _ = entry
            self.run_job("Preparing the install", lambda: self.svc.prepare_install(
                project, version, self._progress, self._cancel), self._show_plan)

        def _show_plan(self, plan: md.InstallPlan) -> None:
            PlanDialog(self, plan, self._confirm_plan)

        def _confirm_plan(self, plan: md.InstallPlan) -> None:
            allowed, why = self.can_change()
            if not allowed:
                self.msg("error", f"Not installing: {why}")
                return
            self.run_job("Installing", lambda: self.svc.apply_plan(plan, self._progress), self._after_change,
                         writes=True)

        # ----- closing ------------------------------------------------------------------------
        def on_close(self) -> None:
            if self._busy_writes:
                messagebox.showinfo(APP_TITLE, "A mod change is being written right now. Please wait a "
                                               "moment and close the window afterwards.", parent=self)
                return
            self._cancel.set()
            self._stop.set()
            self._recheck.set()
            self.destroy()


# =====================================================================
# STARTUP
# =====================================================================

def show_error(text: str) -> None:
    """Error popup (the program usually runs without a console window)."""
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


def main(argv: Optional[list] = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description=APP_TITLE)
    parser.add_argument("--config", default=str(Path(__file__).resolve().parent / "config.json"),
                        help="path to the server's manager/config.json (ServerStarter passes it; "
                             "default: next to this file)")
    args = parser.parse_args(argv)
    config_path = Path(args.config).resolve()
    # SAFETY: no config = no server. Stop before any log/lock file is written into
    # the shared program folder.
    if not config_path.is_file():
        show_error(sm.config_missing_text(config_path, APP_TITLE))
        return 2
    log = sm.setup_logging(config_path.parent / LOG_FILE_NAME)
    log.info("===== %s starting (Python %s, config %s) =====", APP_TITLE, sys.version.split()[0],
             config_path)
    lock = sm.acquire_instance_lock(config_path.parent / INSTANCE_LOCK_NAME)
    if lock is None:
        show_error(f"The Mod Manager for {sm.installation_name(config_path)} is already open. "
                   "Use the window that is already running.")
        return 4
    try:
        return _main_locked(config_path, log)
    except Exception as e:
        log.error("Unexpected error:\n%s", traceback.format_exc())
        show_error(f"The Mod Manager stopped because of an unexpected error:\n{e}\n\n"
                              f"Details are in {LOG_FILE_NAME}. No mod files were changed by this error.")
        return 1
    finally:
        sm.release_instance_lock(lock)


def _main_locked(config_path: Path, log) -> int:
    if sm.MISSING_DEPENDENCIES:
        text = sm.missing_packages_text(sm.MISSING_DEPENDENCIES)
        log.error(text)
        show_error(text)
        return 3
    if tk is None:
        print("tkinter is missing. Reinstall Python from python.org with 'tcl/tk and IDLE' ticked.",
              file=sys.stderr)
        return 3
    try:
        cfg = sm.load_config(config_path)
    except sm.ConfigError as e:
        log.error("%s", e)
        show_error(str(e))
        return 2
    settings = mf.build_settings(cfg)
    sm.register_secret(settings.curseforge_key)  # SAFETY: also a key from the environment -> **** in logs
    if not settings.problems:
        try:
            for d in (settings.data_dir, settings.staging_dir, settings.backups_dir, settings.cache_dir):
                d.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            settings.problems.append(f"Cannot create the mod data folder {settings.data_dir}: {e}")
    removed = mf.cleanup_staging(settings)
    events = sm.EventBus()
    svc = ModService(cfg, settings, events)
    for p in settings.problems:
        events.post("error", p)
    for p in settings.install_problems:
        events.post("warn", p)
    for n in settings.notes:
        events.post("info", n)
    if removed:
        events.post("info", f"Removed {removed} unfinished download(s) from the staging folder.")
    if mf.pending_journal(settings) is not None:
        events.post("error", "An earlier mod change was interrupted (crash or power cut). Press Recover "
                             "(server must be stopped) to put the mods folder back as it was.")
    if not svc.clients["curseforge"].enabled:
        events.post("info", svc.clients["curseforge"].disabled_reason)
    app = ModManagerApp(svc)
    try:
        app.mainloop()
    except KeyboardInterrupt:
        pass
    log.info("Mod Manager window closed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
