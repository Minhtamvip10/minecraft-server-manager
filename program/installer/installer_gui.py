"""
Server1-Installer - the window
==============================

A simple window around the SAME steps as the text menu in server1_installer.py
(run_create / run_import / run_register / run_check). Nothing is installed by this
file itself: it collects the answers in a form, runs the step in a background
thread, and turns the step's remaining questions (download Java? install now?)
into small dialogs.

    Create          name, Minecraft version, software (only what offers that
                    version), RAM, EULA  -> then "Finish the setup" (open
                    server.properties / config.json / eula.txt)
    Import          a .zip of a server folder
    Add existing    a folder that already has manager/config.json
    Check           Python packages and every server's Java

New servers always go into <Server1>/servers.
Safe to change: texts, sizes and colours (colours come from the managers' THEME).
"""

from __future__ import annotations

import os
import queue
import threading
import traceback
import webbrowser
from pathlib import Path
from typing import Callable, Optional

import tkinter as tk
from tkinter import filedialog, ttk
from tkinter import font as tkfont

import server1_installer as inst

c, sm, software, env, net, zip_import = inst.c, inst.sm, inst.software, inst.env, inst.net, inst.zip_import
T = sm.THEME
EULA_URL = "https://aka.ms/MinecraftEULA"
PAD = 10
LOG_LINES = 4      # the step log under the tabs (kept small: the window must fit a 720 px high screen)


# =====================================================================
# THE STEPS' QUESTIONS AS DIALOGS
# =====================================================================

class GuiUI(inst.UI):
    """The installer's UI for the window. Its methods are called from the worker
    thread; every dialog is shown by the window's own (main) thread."""

    def __init__(self, app: "InstallerApp"):
        super().__init__(interactive=True)
        self.ask_details = False   # e.g. no "Ports ... OK?": the automatic answer is right
        self.app = app
        self._context: list = []   # what was said since the last question (shown in the dialog)

    # ----- output ------------------------------------------------------------------
    def say(self, text: str = "") -> None:
        if text.strip() == "Summary":   # a question after a summary shows only the summary
            self._context = []
        self._context.append(text)
        self.app.post("log", text)

    def header(self, title: str) -> None:
        self._context = []
        self.app.post("log", "")
        self.app.post("log", f"== {title} ==")

    def progress(self, done: int, total: int, text: str) -> None:
        self.app.post("progress", (done, total, text.strip()))

    def progress_end(self) -> None:
        self.app.post("progress", None)

    def pause(self) -> None:
        pass

    # ----- questions -----------------------------------------------------------------
    def _take_context(self) -> str:
        lines = [line.strip() for line in self._context if line.strip()]
        self._context = []
        return "\n".join(lines[-14:])

    def ask(self, prompt: str, default: Optional[str] = None, option: str = "",
            check: Optional[Callable[[str], Optional[str]]] = None) -> str:
        context = self._take_context()
        while True:
            answer = self.app.call_in_ui(self.app.ask_text, context, prompt.strip(), default)
            if answer is None:
                raise inst.Cancelled()
            answer = answer.strip().strip('"')
            if not answer and default is not None:
                answer = default
            problem = check(answer) if check else (None if answer else "Please type something.")
            if not problem:
                return answer
            context = f"! {problem}"

    def yes_no(self, prompt: str, default: bool, option: str = "", cli_value: Optional[bool] = None) -> bool:
        return bool(self.app.call_in_ui(self.app.ask_yes_no, self._take_context(), prompt.strip(), default))

    def choose(self, title: str, options: list, back_label: str = "Back") -> int:
        index = self.app.call_in_ui(self.app.ask_choice, self._take_context(), title, options)
        if index is None:
            raise inst.Cancelled()
        return index


# =====================================================================
# SMALL DIALOGS (dark, like the managers)
# =====================================================================

class Dialog(tk.Toplevel):
    """A modal dialog: optional context text, a question, a body, buttons."""

    def __init__(self, app: "InstallerApp", title: str, context: str = "", question: str = ""):
        super().__init__(app)
        self.app = app
        self.result = None
        self.title(title)
        self.configure(bg=T["bg"])
        self.transient(app)
        self.resizable(False, False)
        self.body = ttk.Frame(self, padding=PAD)
        self.body.pack(fill="both", expand=True)
        if context:
            ttk.Label(self.body, text=context, wraplength=520, justify="left",
                      foreground=T["fg_dim"]).pack(anchor="w", pady=(0, 8))
            for url in [w.rstrip(".,:;)") for w in context.split() if w.startswith("https://")]:
                link = ttk.Label(self.body, text=f"Open {url}", style="Link.TLabel", cursor="hand2")
                link.pack(anchor="w", pady=(0, 8))
                link.bind("<Button-1>", lambda _e, u=url: webbrowser.open(u))
        if question:
            ttk.Label(self.body, text=question, wraplength=520, justify="left",
                      style="Strong.TLabel").pack(anchor="w", pady=(0, 8))
        self.buttons = ttk.Frame(self.body)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda _e: self.cancel())

    def add_buttons(self, specs: list, default_index: int = 0) -> None:
        """specs = [(text, value)]; the default button gets the focus and Enter."""
        self.buttons.pack(anchor="e", pady=(8, 0))
        for i, (text, value) in enumerate(specs):
            b = ttk.Button(self.buttons, text=text, command=lambda v=value: self.finish(v),
                           style="Accent.TButton" if i == default_index else "TButton")
            b.pack(side="left", padx=(6, 0))
            if i == default_index:
                b.focus_set()
                self.bind("<Return>", lambda _e, v=value: self.finish(v))

    def finish(self, value) -> None:
        self.result = value() if callable(value) else value
        self.destroy()

    def cancel(self) -> None:
        self.result = None
        self.destroy()

    def show(self):
        sm.dark_title_bar(self)
        self.update_idletasks()
        x = self.app.winfo_rootx() + (self.app.winfo_width() - self.winfo_width()) // 2
        y = self.app.winfo_rooty() + (self.app.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self.grab_set()
        self.wait_window()
        return self.result


# =====================================================================
# THE WINDOW
# =====================================================================

class InstallerApp(tk.Tk):
    PUMP_MS = 50

    def __init__(self, root_dir: Path):
        super().__init__()
        self.root_dir = Path(root_dir)
        self.servers_dir = c.root_paths(self.root_dir)["servers"]
        self.title("Server1-Installer")
        sm.apply_dark_theme(self)
        self._styles()
        self._queue: "queue.Queue" = queue.Queue()
        self.busy = False
        self.catalog = software.Catalog()
        self._builds: list = []
        self._builds_token = 0
        self._name_auto = ""          # the import name we filled in ourselves
        self._build()
        sm.dark_title_bar(self)
        self._fit()   # never smaller than what the pages need (nothing may be cut off)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(self.PUMP_MS, self._pump)
        self.after(200, self._startup)

    # ----- look ------------------------------------------------------------------------
    def _styles(self) -> None:
        style = ttk.Style(self)
        style.configure("TNotebook", background=T["bg"], bordercolor=T["border"])
        style.configure("TNotebook.Tab", background=T["button"], foreground=T["fg"], padding=(14, 6))
        style.map("TNotebook.Tab", background=[("selected", T["select"]), ("active", T["button_hot"])])
        style.configure("Title.TLabel", font=("Segoe UI", 16, "bold"))
        style.configure("Strong.TLabel", font=("Segoe UI", 10, "bold"))
        style.configure("Dim.TLabel", foreground=T["fg_dim"])
        style.configure("Error.TLabel", foreground=T["error"])
        style.configure("Ok.TLabel", foreground=T["ram_line"])
        style.configure("Link.TLabel", foreground=T["accent"], font=("Segoe UI", 9, "underline"))
        style.configure("Accent.TButton", background=T["accent"], foreground="#ffffff")
        style.map("Accent.TButton", background=[("disabled", T["panel"]), ("active", "#6aa2fa")],
                  foreground=[("disabled", T["fg_dim"])])
        style.configure("Card.TFrame", background=T["panel"])
        style.configure("Card.TLabel", background=T["panel"])
        style.configure("CardDim.TLabel", background=T["panel"], foreground=T["fg_dim"])
        style.configure("CardStrong.TLabel", background=T["panel"], font=("Segoe UI", 10, "bold"))
        style.configure("Card.TRadiobutton", background=T["panel"], foreground=T["fg"])
        style.map("Card.TRadiobutton", background=[("active", T["panel"])],
                  indicatorbackground=[("selected", T["accent"])])
        # The default fonts, a little larger. (Not option_add("*Font"): that would set every
        # ttk label's own font and hide the styles' fonts, e.g. the title's.)
        for name in ("TkDefaultFont", "TkTextFont"):
            tkfont.nametofont(name).configure(family="Segoe UI", size=10)

    def _build(self) -> None:
        outer = ttk.Frame(self, padding=PAD)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)

        head = ttk.Frame(outer)
        head.grid(row=0, column=0, sticky="ew", pady=(0, PAD))
        ttk.Label(head, text="Server1-Installer", style="Title.TLabel").pack(side="left")
        ttk.Label(head, text="create, import and add Minecraft servers", style="Dim.TLabel").pack(
            side="left", padx=(10, 0), pady=(6, 0))

        self.tabs = ttk.Notebook(outer)
        self.tabs.grid(row=1, column=0, sticky="nsew")
        self._build_create()
        self._build_import()
        self._build_register()
        self._build_check()

        bottom = ttk.Frame(outer)
        bottom.grid(row=2, column=0, sticky="ew", pady=(PAD, 0))
        bottom.columnconfigure(0, weight=1)
        self.status_var = tk.StringVar(value="Ready.")
        self.status = ttk.Label(bottom, textvariable=self.status_var)
        self.status.grid(row=0, column=0, sticky="w")
        self.progress = ttk.Progressbar(bottom, mode="determinate", maximum=1000)
        self.progress.grid(row=1, column=0, sticky="ew", pady=(4, 6))
        log_frame = ttk.Frame(bottom)
        log_frame.grid(row=2, column=0, sticky="ew")
        log_frame.columnconfigure(0, weight=1)
        self.log = tk.Text(log_frame, height=LOG_LINES, wrap="word", state="disabled")
        sm.style_text(self.log)
        self.log.configure(font=("Consolas", 9))
        self.log.grid(row=0, column=0, sticky="ew")
        scroll = ttk.Scrollbar(log_frame, command=self.log.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=scroll.set)

    def _page(self, title: str, intro: str) -> ttk.Frame:
        page = ttk.Frame(self.tabs, padding=PAD)
        self.tabs.add(page, text=title)
        page.columnconfigure(1, weight=1)
        ttk.Label(page, text=intro, style="Dim.TLabel", wraplength=700, justify="left").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 4))
        return page

    @staticmethod
    def _row_label(page, row: int, text: str) -> None:
        ttk.Label(page, text=text).grid(row=row, column=0, sticky="nw", padx=(0, PAD), pady=4)

    # ----- Create ------------------------------------------------------------------------
    def _build_create(self) -> None:
        p = self._page("Create", "Download and set up a brand-new server. Everything is configured for you; "
                                 "afterwards you look through its settings before the first start.")
        self._row_label(p, 1, "Name")
        self.c_name = tk.StringVar()
        e = ttk.Entry(p, textvariable=self.c_name, width=34)
        e.grid(row=1, column=1, sticky="w", pady=(4, 0))
        self.c_name_hint = ttk.Label(p, text="Letters, digits, spaces and - _ . ( )", style="Dim.TLabel",
                                     wraplength=560, justify="left")
        self.c_name_hint.grid(row=2, column=1, sticky="w")
        self.c_name.trace_add("write", lambda *_: self._validate_create())

        self._row_label(p, 3, "Minecraft version")
        self.c_version = tk.StringVar()
        self.c_version_box = ttk.Combobox(p, textvariable=self.c_version, width=14, state="disabled")
        self.c_version_box.grid(row=3, column=1, sticky="w", pady=4)
        self.c_version_box.bind("<<ComboboxSelected>>", lambda _e: self._load_builds())
        self.c_version_box.bind("<Return>", lambda _e: self._load_builds())
        self.c_version_box.bind("<FocusOut>", lambda _e: self._load_builds())

        self._row_label(p, 4, "Software")
        self.c_software = tk.StringVar()
        self.c_soft_card = ttk.Frame(p, style="Card.TFrame", padding=(8, 4))
        self.c_soft_card.grid(row=4, column=1, columnspan=2, sticky="ew", pady=4)
        self.c_soft_card.columnconfigure(1, weight=1)
        ttk.Label(self.c_soft_card, text="Loading the Minecraft versions...", style="CardDim.TLabel").grid(
            row=0, column=0, sticky="w")

        self._row_label(p, 5, "RAM")
        ram_row = ttk.Frame(p)
        ram_row.grid(row=5, column=1, sticky="w", pady=4)
        self.total_ram = env.total_ram_gb()
        self.c_ram = tk.IntVar(value=env.suggested_ram_gb("vanilla", self.total_ram))
        ttk.Spinbox(ram_row, from_=1, to=max(1, self.total_ram), textvariable=self.c_ram, width=5).pack(side="left")
        ttk.Label(ram_row, text=f"GB at most (this PC has {self.total_ram} GB)", style="Dim.TLabel").pack(
            side="left", padx=(8, 0))

        self._row_label(p, 6, "EULA")
        self.c_eula = tk.BooleanVar(value=False)
        self._eula_row(p, 6, self.c_eula, "I accept the Minecraft EULA")

        self.c_button = ttk.Button(p, text="Create server", style="Accent.TButton", command=self.on_create,
                                   state="disabled")
        self.c_button.grid(row=7, column=1, sticky="w", pady=(PAD, 0))

    def _eula_row(self, page, row: int, var: tk.BooleanVar, text: str) -> None:
        box = ttk.Frame(page)
        box.grid(row=row, column=1, columnspan=2, sticky="w", pady=4)
        ttk.Checkbutton(box, text=text, variable=var).pack(side="left")
        link = ttk.Label(box, text="read it", style="Link.TLabel", cursor="hand2")
        link.pack(side="left", padx=(8, 0))
        link.bind("<Button-1>", lambda _e: webbrowser.open(EULA_URL))
        ttk.Label(box, text="(without it the server waits until you set eula=true)", style="Dim.TLabel").pack(
            side="left", padx=(8, 0))

    def _name_problem(self, name: str) -> Optional[str]:
        problem = c.name_problem(name)
        if problem:
            return problem
        try:
            return c.target_problem(self.servers_dir, name, c.Registry(self.root_dir))
        except c.Server1Error as e:
            return str(e)

    def _show_name_hint(self, label: ttk.Label, name: str) -> bool:
        problem = self._name_problem(name) if name.strip() else None
        if not name.strip():
            label.configure(text="Letters, digits, spaces and - _ . ( )", style="Dim.TLabel")
        elif problem:
            label.configure(text=problem, style="Error.TLabel")
        else:
            label.configure(text=f"Folder: {self.servers_dir / name}", style="Dim.TLabel")
        return bool(name.strip()) and not problem

    def _validate_create(self) -> None:
        ok = self._show_name_hint(self.c_name_hint, self.c_name.get())
        ok = ok and bool(self.c_software.get()) and not self.busy
        self.c_button.configure(state="normal" if ok else "disabled")

    def _load_versions(self) -> None:
        def work():
            try:
                releases = self.catalog.releases()
                self.post("call", lambda: self._versions_loaded(releases, None))
            except Exception as e:  # network
                self.post("call", lambda: self._versions_loaded([], e))
        threading.Thread(target=work, name="versions", daemon=True).start()

    def _versions_loaded(self, releases: list, error) -> None:
        if error is not None:
            self._software_message(f"The Minecraft version list can't be downloaded: {error}", retry=self._load_versions)
            return
        self.c_version_box.configure(values=releases, state="normal")
        if releases and not self.c_version.get():
            self.c_version.set(releases[0])
        self._load_builds()

    def _software_message(self, text: str, retry: Optional[Callable] = None) -> None:
        for w in self.c_soft_card.winfo_children():
            w.destroy()
        ttk.Label(self.c_soft_card, text=text, style="CardDim.TLabel", wraplength=520, justify="left").grid(
            row=0, column=0, columnspan=2, sticky="w")
        if retry:
            ttk.Button(self.c_soft_card, text="Try again", command=retry).grid(row=1, column=0, sticky="w", pady=(6, 0))

    def _load_builds(self) -> None:
        mc = self.c_version.get().strip()
        if not mc or getattr(self, "_builds_for", None) == mc:
            return
        self._builds_for = mc
        self._builds_token += 1
        token = self._builds_token
        self.c_software.set("")
        self._validate_create()
        self._software_message(f"Checking which server software offers Minecraft {mc}...")

        def work():
            errors: dict = {}
            try:
                if mc not in self.catalog.releases():
                    raise c.Server1Error(f"Minecraft {mc} is not a release version Mojang publishes.")
                builds = self.catalog.builds_for(mc, errors)
                self.post("call", lambda: self._builds_loaded(token, mc, builds, errors, None))
            except Exception as e:
                self.post("call", lambda: self._builds_loaded(token, mc, [], errors, e))
        threading.Thread(target=work, name="builds", daemon=True).start()

    def _builds_loaded(self, token: int, mc: str, builds: list, errors: dict, error) -> None:
        if token != self._builds_token:
            return  # an older answer: the version was changed meanwhile
        if error is not None:
            self._builds_for = None
            self._software_message(str(error), retry=self._load_builds)
            return
        for w in self.c_soft_card.winfo_children():
            w.destroy()
        self._builds = builds
        if not builds:
            self._software_message(f"No server software is available for Minecraft {mc}.")
            return
        for i, b in enumerate(builds):
            ttk.Radiobutton(self.c_soft_card, text=b.label(), value=b.software, variable=self.c_software,
                            style="Card.TRadiobutton", command=self._software_chosen).grid(
                row=i, column=0, sticky="w")
            note = software.DESCRIPTIONS[b.software]
            ttk.Label(self.c_soft_card, text=note, style="CardDim.TLabel").grid(row=i, column=1, sticky="w", padx=(12, 0))
        row = len(builds)
        for key, err in errors.items():
            ttk.Label(self.c_soft_card, text=f"{software.TITLES[key]} can't be checked right now: {err}",
                      style="CardDim.TLabel", wraplength=520).grid(row=row, column=0, columnspan=2, sticky="w")
            row += 1
        self.c_software.set(builds[0].software)
        self._software_chosen()
        self._fit()

    def _fit(self) -> None:
        """Grow the window when a page grew (e.g. the software list), within the screen."""
        self.update_idletasks()
        high = min(self.winfo_reqheight(), self.winfo_screenheight() - 60)
        self.minsize(max(760, self.winfo_reqwidth()), high)
        if self.winfo_height() < high:
            self.geometry(f"{max(self.winfo_width(), self.winfo_reqwidth())}x{high}")

    def _software_chosen(self) -> None:
        self.c_ram.set(env.suggested_ram_gb(self.c_software.get() or "vanilla", self.total_ram))
        self._validate_create()

    def on_create(self) -> None:
        name = self.c_name.get().strip()
        problem = self._name_problem(name)
        if problem:
            self.message("Create a server", problem, error=True)
            return
        try:
            ram = int(self.c_ram.get())
        except (tk.TclError, ValueError):
            self.message("Create a server", "Type the RAM as a whole number of GB.", error=True)
            return
        args = inst.blank_args(name=name, minecraft=self.c_version.get().strip(), software=self.c_software.get(),
                               ram=ram, accept_eula=self.c_eula.get(), eula_decided=True)
        self.run_job(f"Creating '{name}'", inst.run_create, args, on_success=self._created)

    def _created(self, entry) -> None:
        self.c_name.set("")
        self.finish_setup(entry)

    # ----- Import ------------------------------------------------------------------------
    def _build_import(self) -> None:
        p = self._page("Import", "Turn a zipped server folder into a Server1 server. The zip is checked first; "
                                 "the software, version and start command are detected, and the world, "
                                 "mods and settings are kept.")
        self._row_label(p, 1, "Server .zip")
        self.i_zip = tk.StringVar()
        ttk.Entry(p, textvariable=self.i_zip, width=60).grid(row=1, column=1, sticky="ew", pady=6)
        ttk.Button(p, text="Browse...", command=self._pick_zip).grid(row=1, column=2, sticky="w", padx=(6, 0))
        self.i_zip.trace_add("write", lambda *_: self._validate_import())

        self._row_label(p, 2, "Name")
        self.i_name = tk.StringVar()
        ttk.Entry(p, textvariable=self.i_name, width=34).grid(row=2, column=1, sticky="w", pady=6)
        self.i_name_hint = ttk.Label(p, text="", style="Dim.TLabel", wraplength=560, justify="left")
        self.i_name_hint.grid(row=3, column=1, sticky="w")
        self.i_name.trace_add("write", lambda *_: self._validate_import())

        self._row_label(p, 4, "EULA")
        self.i_eula = tk.BooleanVar(value=False)
        self._eula_row(p, 4, self.i_eula, "I accept the Minecraft EULA")
        ttk.Label(p, text="Only used if the zipped server hasn't accepted it already.", style="Dim.TLabel").grid(
            row=5, column=1, sticky="w")

        self.i_button = ttk.Button(p, text="Import server", style="Accent.TButton", command=self.on_import,
                                   state="disabled")
        self.i_button.grid(row=6, column=1, sticky="w", pady=(PAD, 0))

    def _pick_zip(self) -> None:
        path = filedialog.askopenfilename(parent=self, title="Choose the server .zip",
                                          filetypes=[("Zip files", "*.zip"), ("All files", "*.*")])
        if path:
            self.i_zip.set(path)

    def _validate_import(self) -> None:
        zip_path = self.i_zip.get().strip().strip('"')
        if zip_path and (not self.i_name.get().strip() or self.i_name.get() == self._name_auto):
            stem = "".join(ch if ch.isalnum() or ch in " -_.()" else "-" for ch in Path(zip_path).stem)
            self._name_auto = stem[:c.NAME_MAX_LEN].strip(" .-") or "ImportedServer"
            if self.i_name.get() != self._name_auto:
                self.i_name.set(self._name_auto)  # triggers this method again
                return
        ok = self._show_name_hint(self.i_name_hint, self.i_name.get())
        ok = ok and bool(zip_path) and Path(zip_path).is_file() and not self.busy
        self.i_button.configure(state="normal" if ok else "disabled")

    def on_import(self) -> None:
        name = self.i_name.get().strip()
        args = inst.blank_args(name=name, zip=self.i_zip.get().strip().strip('"'),
                               accept_eula=self.i_eula.get(), eula_decided=True)
        self.run_job(f"Importing '{name}'", inst.run_import, args, on_success=self._imported)

    def _imported(self, entry) -> None:
        self.i_zip.set("")
        self.i_name.set("")
        self.finish_setup(entry)

    # ----- Add existing ------------------------------------------------------------------
    def _build_register(self) -> None:
        p = self._page("Add existing", "Add a server folder that already has a Server1 manager (manager\\config.json) "
                                       "- for example an older MC-SERVER package, a copy of a server, or a server "
                                       "that was removed from the list. The folder stays where it is.")
        self._row_label(p, 1, "Folder")
        self.r_folder = tk.StringVar()
        ttk.Entry(p, textvariable=self.r_folder, width=60).grid(row=1, column=1, sticky="ew", pady=6)
        ttk.Button(p, text="Browse...", command=self._pick_folder).grid(row=1, column=2, sticky="w", padx=(6, 0))
        self.r_folder.trace_add("write", lambda *_: self._validate_register())
        self._row_label(p, 2, "Name")
        self.r_name = tk.StringVar()
        ttk.Entry(p, textvariable=self.r_name, width=34).grid(row=2, column=1, sticky="w", pady=6)
        ttk.Label(p, text="Shown in ServerStarter. Empty = ask (suggests the folder's name).",
                  style="Dim.TLabel").grid(row=3, column=1, sticky="w")
        self.r_button = ttk.Button(p, text="Add to the list", style="Accent.TButton", command=self.on_register,
                                   state="disabled")
        self.r_button.grid(row=4, column=1, sticky="w", pady=(PAD, 0))

    def _pick_folder(self) -> None:
        path = filedialog.askdirectory(parent=self, title="Choose the server's folder (the one with manager\\)")
        if path:
            self.r_folder.set(path)

    def _validate_register(self) -> None:
        folder = self.r_folder.get().strip().strip('"')
        ok = bool(folder) and Path(folder).is_dir() and not self.busy
        self.r_button.configure(state="normal" if ok else "disabled")

    def on_register(self) -> None:
        args = inst.blank_args(folder=self.r_folder.get().strip().strip('"'), name=self.r_name.get().strip() or None)
        self.run_job("Adding an existing server", inst.run_register, args, on_success=self._registered)

    def _registered(self, entry) -> None:
        self.r_folder.set("")
        self.r_name.set("")
        if entry is not None:
            self.message("Added", f"'{entry.name}' now appears in ServerStarter.")

    # ----- Check -------------------------------------------------------------------------
    def _build_check(self) -> None:
        p = self._page("Check", "Checks Python, the Python packages the managers need, and whether every server "
                                "has a Java that fits its Minecraft version. It asks before it installs or fixes "
                                "anything. Useful after moving Server1 to another PC.")
        self.k_button = ttk.Button(p, text="Check now", style="Accent.TButton", command=self.on_check)
        self.k_button.grid(row=1, column=0, sticky="w")

    def on_check(self) -> None:
        self.run_job("Checking", inst.run_check, inst.blank_args(), on_success=self._checked)

    def _checked(self, problems) -> None:
        if problems:
            self.message("Check", "Some problems are left - see the details below.", error=True)
        else:
            self.message("Check", "Everything is OK.")

    # ----- finish the setup ----------------------------------------------------------------
    def finish_setup(self, entry) -> None:
        target = self.servers_dir / entry.name
        if entry is not None:
            try:
                target = c.Registry(self.root_dir).install_dir(entry)
            except c.Server1Error:
                pass
        eula = env.eula_accepted(target / c.SERVER_SUBDIR)
        props = c.parse_properties(target / c.SERVER_SUBDIR / "server.properties")
        d = Dialog(self, f"Finish setting up {entry.name}")
        ttk.Label(d.body, text=f"'{entry.name}' is ready", style="Title.TLabel").pack(anchor="w")
        ttk.Label(d.body, text=f"{c.describe_software(entry.software)}  -  players connect on port "
                               f"{props.get('server-port', '?')}", style="Dim.TLabel").pack(anchor="w", pady=(0, PAD))
        ttk.Label(d.body, text="Before the first start, look through its settings. Change what you like, "
                               "save, and close Notepad.", wraplength=560, justify="left").pack(anchor="w", pady=(0, 8))
        for title, path, what in inst.finish_setup_items(target, eula):
            card = ttk.Frame(d.body, style="Card.TFrame", padding=10)
            card.pack(fill="x", pady=4)
            card.columnconfigure(0, weight=1)
            ttk.Label(card, text=title, style="CardStrong.TLabel").grid(row=0, column=0, sticky="w")
            ttk.Label(card, text=what, style="CardDim.TLabel", wraplength=440, justify="left").grid(
                row=1, column=0, sticky="w")
            ttk.Button(card, text=f"Open {title}", command=lambda p=path: self.open_file(p)).grid(
                row=0, column=1, rowspan=2, sticky="e", padx=(PAD, 0))
        ttk.Label(d.body, text="Then start it: ServerStarter.bat -> choose the server -> Server Manager -> 1 Start.",
                  style="Dim.TLabel", wraplength=560).pack(anchor="w", pady=(PAD, 0))
        row = ttk.Frame(d.body)
        row.pack(anchor="e", pady=(PAD, 0))
        ttk.Button(row, text="Open the server folder", command=lambda: self.open_file(target)).pack(side="left")
        done = ttk.Button(row, text="Done", style="Accent.TButton", command=d.destroy)
        done.pack(side="left", padx=(6, 0))
        done.focus_set()
        # Not modal: the user may keep Notepad open next to it while editing.
        sm.dark_title_bar(d)
        d.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - d.winfo_width()) // 2
        # Just below the installer's top, but always fully on screen (its buttons are at the
        # bottom; 80 px are left for the title bar and the taskbar).
        y = min(self.winfo_rooty() + 40, d.winfo_screenheight() - d.winfo_reqheight() - 80)
        d.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self.setup_dialog = d

    def open_file(self, path: Path) -> None:
        try:
            if Path(path).is_dir():
                os.startfile(str(path))  # type: ignore[attr-defined]
            else:
                inst.open_in_editor(Path(path))
        except OSError as e:
            self.message("Open", f"Could not open {path}: {e}", error=True)

    # ----- dialogs used by GuiUI (main thread) --------------------------------------------
    def ask_yes_no(self, context: str, question: str, default: bool) -> bool:
        d = Dialog(self, "Server1-Installer", context, question)
        d.add_buttons([("Yes", True), ("No", False)], default_index=0 if default else 1)
        return bool(d.show())

    def ask_text(self, context: str, question: str, default: Optional[str]) -> Optional[str]:
        d = Dialog(self, "Server1-Installer", context, question)
        var = tk.StringVar(value=default or "")
        entry = ttk.Entry(d.body, textvariable=var, width=40)
        entry.pack(anchor="w")
        d.add_buttons([("OK", "ok"), ("Cancel", None)])
        entry.focus_set()
        entry.select_range(0, "end")
        return var.get() if d.show() == "ok" else None

    def ask_choice(self, context: str, title: str, options: list) -> Optional[int]:
        d = Dialog(self, "Server1-Installer", context, title)
        lb = tk.Listbox(d.body, height=min(10, max(3, len(options))), width=60, exportselection=False)
        sm.style_text(lb)
        for o in options:
            lb.insert("end", o)
        lb.selection_set(0)
        lb.pack(anchor="w", fill="x")
        # The result is the chosen row (read before the dialog and its list are destroyed).
        d.add_buttons([("OK", lambda: lb.curselection()), ("Cancel", None)])
        lb.bind("<Double-Button-1>", lambda _e: d.finish(lambda: lb.curselection()))
        picked = d.show()
        return int(picked[0]) if picked else None

    def message(self, title: str, text: str, error: bool = False) -> None:
        d = Dialog(self, title)
        ttk.Label(d.body, text=text, wraplength=520, justify="left",
                  style="Error.TLabel" if error else "TLabel").pack(anchor="w")
        d.add_buttons([("OK", True)])
        d.show()

    # ----- running a step ----------------------------------------------------------------
    def post(self, kind: str, data=None) -> None:
        """Thread-safe: hand something to the window's thread."""
        self._queue.put((kind, data))

    def call_in_ui(self, fn: Callable, *args):
        """From the worker thread: run fn in the window's thread and wait for its result."""
        box: dict = {}
        done = threading.Event()

        def run():
            try:
                box["value"] = fn(*args)
            except BaseException as e:  # handed back to the worker
                box["error"] = e
            finally:
                done.set()
        self.post("call", run)
        done.wait()
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _pump(self) -> None:
        try:
            while True:
                try:
                    kind, data = self._queue.get_nowait()
                except queue.Empty:
                    break
                if kind == "log":
                    self._log(data)
                elif kind == "progress":
                    self._progress(data)
                elif kind == "call":
                    data()
                elif kind == "done":
                    self._job_done(*data)
        except Exception:
            self._log("Internal error in the window:\n" + traceback.format_exc())
        finally:
            self.after(self.PUMP_MS, self._pump)

    def _log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")
        if text.strip() and not text.startswith("=="):
            self.status_var.set(text.strip()[:140])

    def _progress(self, data) -> None:
        if data is None:
            self.progress.configure(mode="determinate", value=0)
            self.progress.stop()
            return
        done, total, text = data
        if total:
            self.progress.configure(mode="determinate", value=1000 * done / total)
        else:
            self.progress.configure(mode="indeterminate")
            self.progress.start(15)
        self.status_var.set(text)

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        for i in range(len(self.tabs.tabs())):
            if i != self.tabs.index("current"):
                self.tabs.tab(i, state="disabled" if busy else "normal")
        self.k_button.configure(state="disabled" if busy else "normal")
        self._validate_create()
        self._validate_import()
        self._validate_register()

    def run_job(self, title: str, step: Callable, args, on_success: Optional[Callable] = None) -> None:
        if self.busy:
            return
        self.set_busy(True)
        self.status.configure(style="TLabel")
        self.status_var.set(f"{title}...")
        self.progress.configure(mode="indeterminate")
        self.progress.start(15)

        def work():
            ui = GuiUI(self)
            result, error, cancelled = None, None, False
            try:
                result = step(ui, args, self.root_dir)
            except inst.Cancelled:
                cancelled = True
            except (c.Server1Error, net.NetError, software.SoftwareError, zip_import.ImportProblem) as e:
                error = f"{e}\n\nNothing was changed (unfinished files were removed)."
            except Exception as e:
                ui.say(traceback.format_exc())
                error = f"Unexpected error: {e}\n\nNothing was changed (unfinished files were removed)."
            self.post("done", (title, result, error, cancelled, on_success))
        threading.Thread(target=work, name="installer-step", daemon=True).start()

    def _job_done(self, title: str, result, error, cancelled: bool, on_success) -> None:
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)
        self.set_busy(False)
        if cancelled:
            self.status.configure(style="TLabel")
            self.status_var.set("Cancelled. Nothing was changed.")
            self._log("Cancelled. Nothing was changed.")
        elif error:
            self.status.configure(style="Error.TLabel")
            self.status_var.set(error.splitlines()[0][:140])
            self._log("ERROR: " + error)
            self.message(title, error, error=True)
        else:
            self.status.configure(style="Ok.TLabel")
            self.status_var.set(f"{title}: done.")
            if on_success:
                on_success(result)

    # ----- start / close -----------------------------------------------------------------
    def _startup(self) -> None:
        removed = env.cleanup_stale_staging(self.servers_dir)
        if removed:
            self._log(f"Removed unfinished installation folder(s) from an interrupted run: {', '.join(removed)}")
        missing, _tk_ok = c.missing_python_packages()
        if missing:
            self.run_job("Installing Python packages", lambda ui, _a, _r: inst.ensure_python_packages(ui), None)
        self._load_versions()

    def on_close(self) -> None:
        if self.busy:
            self.message("Server1-Installer", "A step is still running. Please wait until it has finished - "
                                              "closing now could leave a half-made server behind.", error=True)
            return
        self.destroy()


def run(root_dir: Path) -> int:
    app = InstallerApp(root_dir)
    app.mainloop()
    return 0
