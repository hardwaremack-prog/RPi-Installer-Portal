#!/usr/bin/env python3
"""Launch Fixer - stop the "Execute File" prompt on Raspberry Pi desktop shortcuts.

- Lists .desktop shortcuts on ~/Desktop and in every folder on it (Games,
  Office Apps, Pi Tools...) and shows which ones will prompt
- Fixes them (removes the execute mark + marks them trusted)
- Toggles libfm's "don't ask on launch" setting (quick_exec)
- Restarts the desktop so changes take effect
- Creates new shortcuts that open with no prompt
"""
import os
import re
import sys
import threading
import urllib.request
import shlex
import stat
import subprocess
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

__version__ = "1.2.0"
REPO = "hardwaremack-prog/RPi-Installer-Portal"
UPDATE_URL = f"https://raw.githubusercontent.com/{REPO}/main/bundled/launch-fixer/launch-fixer.py"

HOME = Path.home()
DESKTOP = HOME / "Desktop"
LIBFM_CONF = HOME / ".config" / "libfm" / "libfm.conf"
APP_DIRS = [DESKTOP, HOME / ".local" / "share" / "applications"]
MAX_DEPTH = 4                      # folders inside folders, this far down
SKIP_DIRS = {"node_modules", "__pycache__", "venv"}

BG = "#1e1f22"
PANEL = "#2b2d31"
FG = "#e6e6e6"
MUTED = "#9aa0a6"
ACCENT = "#e8743b"
OK = "#4caf50"
WARN = "#f0b429"


# ---------------------------------------------------------------- helpers
def run(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)


def is_exec(p: Path) -> bool:
    try:
        return bool(p.stat().st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))
    except OSError:
        return False


def is_trusted(p: Path) -> bool:
    code, out, _ = run(["gio", "info", "-a", "metadata::trust", str(p)])
    return code == 0 and "metadata::trust: true" in out


def desktop_name(p: Path) -> str:
    try:
        for line in p.read_text(errors="ignore").splitlines():
            if line.startswith("Name="):
                return line[5:].strip()
    except OSError:
        pass
    return p.stem


def find_shortcuts(top: Path):
    """[(folder, [shortcuts])] for the desktop itself and every folder on it.

    Looks inside linked folders too, but each real folder only once, and never
    in one that contains the desktop (a link to the home folder, say). Hidden
    folders are skipped, and so are folders with no shortcuts.
    """
    found, seen = [], set()
    try:
        above = {top.resolve(), *top.resolve().parents}
    except OSError:
        return found

    def look(d: Path, depth: int):
        try:
            real = d.resolve()
            if real in seen or (depth and real in above):
                return
            seen.add(real)
            items = sorted(d.iterdir(), key=lambda x: x.name.lower())
        except (OSError, RuntimeError):      # gone, not readable, or a link loop
            return
        files, dirs = [], []
        for x in items:
            try:
                if x.is_dir():
                    if not x.name.startswith(".") and x.name not in SKIP_DIRS:
                        dirs.append(x)
                elif x.suffix == ".desktop" and x.is_file():
                    files.append(x)
            except OSError:
                pass
        if files:
            found.append((d, files))
        if depth < MAX_DEPTH:
            for x in dirs:
                look(x, depth + 1)

    if top.is_dir():
        look(top, 0)
    return found


def folder_label(d: Path) -> str:
    return "On the desktop" if d == DESKTOP else str(d.relative_to(DESKTOP))


def fix_shortcut(p: Path) -> str:
    errors = []
    try:
        mode = p.stat().st_mode
        x = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        if mode & x:                         # (a link to a system app has none)
            p.chmod(mode & ~x)
    except OSError as e:
        errors.append(f"chmod: {e}")
    code, _, err = run(["gio", "set", str(p), "metadata::trust", "true"])
    if code != 0:
        errors.append(f"trust: {err}")
    return "; ".join(errors)


SYSTEM_DIRS = [Path(d) for d in
               os.environ.get("XDG_CONFIG_DIRS", "/etc/xdg").split(":") if d]


def running_profile():
    args = pcmanfm_desktop_args()
    if "--profile" in args:
        i = args.index("--profile")
        if i + 1 < len(args):
            return args[i + 1]
    for a in args:
        if a.startswith("--profile="):
            return a.split("=", 1)[1]
    return "default"


def profiles():
    """Every PCManFM profile that exists for this user, system-wide, or is running."""
    names = {running_profile()}
    for base in [HOME / ".config"] + SYSTEM_DIRS:
        names.update(p.parent.name for p in (base / "pcmanfm").glob("*/pcmanfm.conf"))
    return sorted(names)


def config_files():
    """The user's libfm.conf plus a user pcmanfm.conf for every profile.

    PCManFM loads libfm.conf (system, then user), then the profile's pcmanfm.conf
    (system, then user), so the last quick_exec line it sees wins. If the user
    has no profile file, the system one in /etc/xdg/pcmanfm/<profile>/ decides,
    so we create a user file for each profile rather than only editing ones
    that already exist.
    """
    return [LIBFM_CONF] + [HOME / ".config" / "pcmanfm" / n / "pcmanfm.conf"
                           for n in profiles()]


def _file_quick_exec(path: Path):
    try:
        m = re.search(r"^\s*quick_exec\s*=\s*(\d)\s*$", path.read_text(), re.M)
    except OSError:
        return None
    return None if not m else m.group(1) == "1"


def _effective(rel: str):
    """Value PCManFM ends up with for one file: user copy, else system copy."""
    v = _file_quick_exec(HOME / ".config" / rel)
    if v is None:
        for d in SYSTEM_DIRS:
            v = _file_quick_exec(d / rel)
            if v is not None:
                break
    return v


def read_quick_exec() -> bool:
    """True only if quick_exec ends up on for every profile."""
    base = _effective("libfm/libfm.conf")
    vals = []
    for n in profiles():
        v = _effective(f"pcmanfm/{n}/pcmanfm.conf")
        vals.append(base if v is None else v)
    return bool(vals) and all(bool(v) for v in vals)


def write_quick_exec(on: bool):
    for path in config_files():
        _write_quick_exec_file(path, on)


def _write_quick_exec_file(path: Path, on: bool):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        lines = path.read_text().splitlines()
    except OSError:
        lines = []
    val = "1" if on else "0"
    out, in_config, seen_config, done = [], False, False, False
    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            if in_config and not done:
                out.append(f"quick_exec={val}")
                done = True
            in_config = s == "[config]"
            seen_config = seen_config or in_config
        elif in_config and re.match(r"quick_exec\s*=", s):
            if not done:
                out.append(f"quick_exec={val}")
                done = True
            continue
        out.append(line)
    if not done:
        if not seen_config:
            out.append("[config]")
        out.append(f"quick_exec={val}")
    path.write_text("\n".join(out) + "\n")


def pcmanfm_desktop_args():
    """Return the args the running desktop pcmanfm was started with."""
    code, out, _ = run(["ps", "-o", "args=", "-C", "pcmanfm"])
    if code == 0:
        for line in out.splitlines():
            if "--desktop" in line:
                parts = shlex.split(line)
                # drop any wrapper before pcmanfm (e.g. lwrespawn)
                for i, part in enumerate(parts):
                    if part.endswith("pcmanfm"):
                        return parts[i:]
    return ["pcmanfm", "--desktop", "--profile", "LXDE-pi"]


def restart_desktop():
    args = pcmanfm_desktop_args()
    # "pcmanfm --desktop-off" only hides the desktop; the same process keeps its
    # cached file info and old settings. Stop the process for a real restart.
    # SIGKILL so it can't save its old in-memory settings over the new ones.
    run(["pkill", "-KILL", "-x", "pcmanfm"])
    # On labwc the desktop is respawned automatically (lwrespawn); wait for it.
    for _ in range(6):
        time.sleep(0.5)
        _, out, _ = run(["ps", "-o", "args=", "-C", "pcmanfm"])
        if "--desktop" in out:
            return
    # Nothing respawned it: start it ourselves with the original arguments.
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def safe_filename(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-")
    return s or "shortcut"


def parse_version(text: str):
    m = re.search(r'^__version__\s*=\s*["\']([\d.]+)["\']', text, re.M)
    return m.group(1) if m else None


def vtuple(v: str):
    return tuple(int(x) for x in v.split(".") if x.isdigit())


def fetch_latest():
    req = urllib.request.Request(UPDATE_URL, headers={"Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read().decode("utf-8")


# ---------------------------------------------------------------- app
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"Launch Fixer v{__version__}")
        self.geometry("800x600")
        self.minsize(640, 440)
        self.configure(bg=BG)
        self._style()

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=10, pady=10)
        self.tab_fix = ttk.Frame(nb, padding=10)
        self.tab_new = ttk.Frame(nb, padding=10)
        nb.add(self.tab_fix, text="  Fix shortcuts  ")
        nb.add(self.tab_new, text="  New shortcut  ")
        self._build_fix()
        self._build_new()

        foot = ttk.Frame(self)
        foot.pack(fill="x", padx=14, pady=(0, 8))
        # pack the right-hand items first so long status text can't hide them
        self.update_btn = ttk.Button(foot, text="Check for update",
                                     command=self.check_update)
        self.update_btn.pack(side="right")
        ttk.Label(foot, text=f"v{__version__}", style="Muted.TLabel").pack(
            side="right", padx=(8, 8))
        self.status = tk.StringVar(value="Ready.")
        ttk.Label(foot, textvariable=self.status, style="Muted.TLabel",
                  wraplength=520).pack(side="left", fill="x", expand=True)
        self.refresh()

    # ---- style
    def _style(self):
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure(".", background=BG, foreground=FG, fieldbackground=PANEL,
                     bordercolor=PANEL, font=("DejaVu Sans", 10))
        st.configure("TFrame", background=BG)
        st.configure("TLabel", background=BG, foreground=FG)
        st.configure("Muted.TLabel", foreground=MUTED)
        st.configure("H.TLabel", font=("DejaVu Sans", 12, "bold"))
        st.configure("TNotebook", background=BG, borderwidth=0)
        st.configure("TNotebook.Tab", background=PANEL, foreground=MUTED, padding=(10, 5))
        st.map("TNotebook.Tab", background=[("selected", BG)],
               foreground=[("selected", FG)])
        st.configure("TButton", background=PANEL, foreground=FG, padding=(10, 5),
                     borderwidth=0)
        st.map("TButton", background=[("active", "#3a3d43")])
        st.configure("Accent.TButton", background=ACCENT, foreground="#ffffff")
        st.map("Accent.TButton", background=[("active", "#f08a55")])
        st.configure("TCheckbutton", background=BG, foreground=FG)
        st.map("TCheckbutton", background=[("active", BG)])
        st.configure("Treeview", background=PANEL, fieldbackground=PANEL,
                     foreground=FG, rowheight=26, borderwidth=0)
        st.configure("Treeview.Heading", background="#33363b", foreground=FG,
                     borderwidth=0)
        st.map("Treeview", background=[("selected", "#44474e")])
        st.configure("TEntry", foreground=FG, insertcolor=FG)
        st.configure("TCombobox", foreground=FG, background=PANEL, arrowcolor=FG)
        st.map("TCombobox", fieldbackground=[("readonly", PANEL)],
               foreground=[("readonly", FG)], selectforeground=[("readonly", FG)],
               selectbackground=[("readonly", PANEL)])
        self.option_add("*TCombobox*Listbox.background", PANEL)
        self.option_add("*TCombobox*Listbox.foreground", FG)
        st.configure("Vertical.TScrollbar", background="#44474e", troughcolor=BG,
                     bordercolor=BG, arrowcolor=FG)
        st.map("Vertical.TScrollbar", background=[("disabled", BG)],
               arrowcolor=[("disabled", BG)])

    # ---- updates
    def check_update(self):
        self.update_btn.state(["disabled"])
        self.status.set("Checking for updates\u2026")

        def work():
            try:
                text = fetch_latest()
                err = None
            except Exception as e:  # noqa: BLE001
                text, err = None, str(e)
            self.after(0, lambda: self._update_result(text, err))

        threading.Thread(target=work, daemon=True).start()

    def _update_result(self, text, err):
        self.update_btn.state(["!disabled"])
        if err:
            self.status.set("Couldn't check for updates.")
            messagebox.showerror("Update", f"Couldn't reach GitHub:\n{err}")
            return
        latest = parse_version(text or "")
        if not latest:
            self.status.set("Update check failed: no version found.")
            return
        if vtuple(latest) <= vtuple(__version__):
            self.status.set(f"You're up to date (v{__version__}).")
            return
        if not messagebox.askyesno(
                "Update available",
                f"Launch Fixer v{latest} is available (you have v{__version__}).\n\n"
                "Update and restart now?"):
            self.status.set(f"v{latest} is available.")
            return
        try:
            compile(text, "launch-fixer.py", "exec")  # don't install a broken file
            me = Path(os.path.realpath(__file__))
            tmp = me.with_name(me.name + ".new")
            tmp.write_text(text)
            try:
                me.with_name(me.name + ".bak").write_text(me.read_text())
            except OSError:
                pass
            os.replace(tmp, me)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Update failed", str(e))
            return
        self.destroy()
        os.execv(sys.executable, [sys.executable, str(me)])

    # ---- fix tab
    def _build_fix(self):
        f = self.tab_fix
        ttk.Label(f, text="Desktop shortcuts", style="H.TLabel").pack(anchor="w")
        ttk.Label(f, text="Covers the desktop and every folder on it. Shortcuts marked "
                          "\u26a0 will show the \u201cExecute File\u201d prompt. Tick folders or "
                          "single shortcuts for Fix ticked, or use Fix all. It turns on the file manager's \u201cdon't ask\u201d setting in every "
                          "config file and tidies each shortcut (no execute mark, trusted).",
                  style="Muted.TLabel", wraplength=700).pack(anchor="w", pady=(2, 8))

        # pack the buttons from the bottom up first, so the list gets what's left
        self.quick = tk.BooleanVar(value=read_quick_exec())
        ttk.Checkbutton(f, text="Don't ask before running executable scripts "
                                "(file manager setting)",
                        variable=self.quick, command=self.toggle_quick).pack(
            side="bottom", anchor="w", pady=(10, 0))
        row = ttk.Frame(f)
        row.pack(side="bottom", fill="x", pady=(8, 0))

        box = ttk.Frame(f)
        box.pack(fill="both", expand=True)
        cols = ("file", "exec", "trust", "state")
        self.tree = ttk.Treeview(box, columns=cols, show="tree headings",
                                 selectmode="extended")
        for c, label, w in [("#0", "Folder / name", 230), ("file", "File", 190),
                            ("exec", "Executable", 85), ("trust", "Trusted", 75),
                            ("state", "Status", 140)]:
            self.tree.heading(c, text=label, anchor="w")
            self.tree.column(c, width=w, anchor="w")
        bar = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.groups = {}                     # folder row -> its shortcuts
        self.ticked = set()                  # the shortcuts with a tick
        self.boxes = {k: self._box(k) for k in ("off", "on", "some")}
        self.tree.heading("#0", image=self.boxes["off"], command=self.tick_all)
        self.tree.bind("<Button-1>", self._click)
        self.tree.bind("<space>", self._space)
        self.tree.tag_configure("bad", foreground=WARN)
        self.tree.tag_configure("good", foreground=OK)
        self.tree.tag_configure("folder", font=("DejaVu Sans", 10, "bold"))
        for ev in ("<<TreeviewOpen>>", "<<TreeviewClose>>"):
            self.tree.bind(ev, lambda e: self.after_idle(self._open_label))
        self.tree.pack(side="left", fill="both", expand=True)

        ttk.Button(row, text="Fix all", style="Accent.TButton",
                   command=self.fix_all).pack(side="left")
        self.tick_btn = ttk.Button(row, text="Fix ticked", command=self.fix_ticked)
        self.tick_btn.pack(side="left", padx=6)
        ttk.Button(row, text="Refresh", command=self.refresh).pack(side="left")
        self.open_btn = ttk.Button(row, text="Open all folders", command=self.open_all)
        self.open_btn.pack(side="left", padx=6)
        ttk.Button(row, text="Restart desktop", command=self.do_restart).pack(side="right")

    def refresh(self):
        opened = {g for g in self.groups if self.tree.item(g, "open")}
        first = not self.groups
        picked = set(self.tree.selection())
        self.tree.delete(*self.tree.get_children())
        self.groups = {}
        found = find_shortcuts(DESKTOP)
        files = [p for _, ps in found for p in ps]
        quick = read_quick_exec()
        # PCManFM asks about every shortcut unless quick_exec is on
        state, tag = (("✓ opens directly", "good") if quick
                      else ("⚠ will prompt", "bad"))
        with ThreadPoolExecutor(8) as ex:    # (one "gio" each: slow in a row)
            trusted = dict(zip(files, ex.map(is_trusted, files)))
        for d, ps in found:
            g = f"folder:{d}"
            self.groups[g] = [str(p) for p in ps]
            n = len(ps)
            self.tree.insert("", "end", iid=g, text=f"{folder_label(d)}  ({n})",
                             open=(d == DESKTOP) if first else g in opened,
                             values=("", "", "", state), tags=(tag, "folder"))
            for p in ps:
                self.tree.insert(g, "end", iid=str(p), text=desktop_name(p), values=(
                    p.name, "yes" if is_exec(p) else "no",
                    "yes" if trusted[p] else "no", state), tags=(tag,))
        keep = [i for i in picked if self.tree.exists(i)]
        if keep:
            self.tree.selection_set(keep)
        self.quick.set(quick)
        self.ticked &= {str(p) for p in files}
        self._show_ticks()
        self._open_label()
        if hasattr(self, "where_box"):
            self._fill_where()
        if not files:
            self.status.set(f"No .desktop shortcuts found in {DESKTOP}.")
        else:
            inside = len([d for d, _ in found if d != DESKTOP])
            self.status.set(f"{len(files)} shortcuts ({inside} "
                            f"folder{'' if inside == 1 else 's'}), "
                            f"{0 if quick else len(files)} will prompt.")

    def _open_label(self):
        shut = any(not self.tree.item(g, "open") for g in self.groups)
        self.open_btn.configure(text="Open all folders" if shut or not self.groups
                                else "Close all folders")

    def open_all(self):
        shut = any(not self.tree.item(g, "open") for g in self.groups)
        for g in self.groups:
            self.tree.item(g, open=shut)
        self._open_label()

    # ---- check boxes
    def _box(self, kind):
        """A 16-pixel check box: off, on (a tick) or some (a dash)."""
        edge, fill = (MUTED, PANEL) if kind == "off" else (ACCENT, ACCENT)
        im = tk.PhotoImage(master=self, width=22, height=18)
        im.put(edge, to=(1, 1, 17, 17))
        im.put(fill, to=(2, 2, 16, 16))
        if kind == "some":
            im.put("#ffffff", to=(5, 8, 13, 10))
        elif kind == "on":
            for x, y in [(4, 8), (5, 9), (6, 10), (7, 11), (8, 10), (9, 9),
                         (10, 8), (11, 7), (12, 6), (13, 5)]:
                im.put("#ffffff", to=(x, y, x + 1, y + 3))
        return im

    def _kind(self, paths):
        n = sum(p in self.ticked for p in paths)
        return "off" if not n else "on" if n == len(paths) else "some"

    def _show_ticks(self):
        for g, ps in self.groups.items():
            self.tree.item(g, image=self.boxes[self._kind(ps)])
            for p in ps:
                self.tree.item(p, image=self.boxes[self._kind([p])])
        every = [p for ps in self.groups.values() for p in ps]
        self.tree.heading("#0", image=self.boxes[self._kind(every)])
        n = len(self.ticked)
        self.tick_btn.configure(text=f"Fix ticked ({n})" if n else "Fix ticked")

    def _toggle(self, rows):
        """Tick these rows, or clear them if they're all ticked already."""
        paths = {p for i in rows for p in self.groups.get(i, [i])}
        if paths <= self.ticked:
            self.ticked -= paths
        else:
            self.ticked |= paths
        self._show_ticks()

    def tick_all(self):
        if self.groups:
            self._toggle(list(self.groups))

    def _click(self, e):
        # only on the box itself: the arrow and the name work as usual
        if "image" in self.tree.identify_element(e.x, e.y):
            row = self.tree.identify_row(e.y)
            if row:
                self._toggle([row])
                return "break"
        return None

    def _space(self, _e):
        if self.tree.selection():
            self._toggle(self.tree.selection())
        return "break"

    def _fix(self, paths):
        errs = []
        try:
            write_quick_exec(True)
        except OSError as e:
            errs.append(f"setting: {e}")
        self.status.set(f"Fixing {len(paths)} shortcut(s)\u2026")
        self.update_idletasks()
        with ThreadPoolExecutor(8) as ex:
            for p, e in zip(paths, ex.map(fix_shortcut, map(Path, paths))):
                if e:
                    errs.append(f"{Path(p).name}: {e}")
        self.refresh()
        if errs:
            more = f"\n...and {len(errs) - 12} more" if len(errs) > 12 else ""
            messagebox.showwarning("Some fixes failed", "\n".join(errs[:12]) + more)
        else:
            self.status.set(f"Fixed {len(paths)} shortcut(s). Now click "
                            "Restart desktop so the desktop picks up the change.")

    def fix_all(self):
        self._fix([p for ps in self.groups.values() for p in ps])

    def fix_ticked(self):
        if not self.ticked:
            self.status.set("Tick a folder or one or more shortcuts first.")
            return
        self._fix(sorted(self.ticked))

    def toggle_quick(self):
        try:
            write_quick_exec(self.quick.get())
            self.status.set("Setting saved. Restart desktop to apply.")
        except OSError as e:
            messagebox.showerror("Couldn't save", str(e))
            self.quick.set(read_quick_exec())

    def do_restart(self):
        self.status.set("Restarting desktop…")
        self.update_idletasks()
        restart_desktop()
        self.after(1500, lambda: self.status.set("Desktop restarted."))

    # ---- new shortcut tab
    def _build_new(self):
        f = self.tab_new
        ttk.Label(f, text="Make a shortcut that opens with no prompt",
                  style="H.TLabel").grid(row=0, column=0, columnspan=3, sticky="w")
        f.columnconfigure(1, weight=1)

        self.n_name = tk.StringVar()
        self.n_cmd = tk.StringVar()
        self.n_icon = tk.StringVar()
        self.n_dir = tk.StringVar()
        self.n_term = tk.BooleanVar(value=False)
        self.n_desk = tk.BooleanVar(value=True)
        self.n_menu = tk.BooleanVar(value=False)

        def row(r, label, var, browse=None):
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", pady=6, padx=(0, 10))
            ttk.Entry(f, textvariable=var).grid(row=r, column=1, sticky="ew", pady=6)
            if browse:
                ttk.Button(f, text="Browse…", command=browse).grid(
                    row=r, column=2, padx=(6, 0))

        row(1, "Name", self.n_name)
        row(2, "Program / script", self.n_cmd, self.pick_cmd)
        row(3, "Icon (optional)", self.n_icon, self.pick_icon)
        row(4, "Run in folder (optional)", self.n_dir, self.pick_dir)

        ttk.Checkbutton(f, text="Open in a terminal (for scripts that print output "
                                "or ask questions)", variable=self.n_term).grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(10, 2))
        where = ttk.Frame(f)
        where.grid(row=6, column=0, columnspan=3, sticky="w", pady=2)
        ttk.Checkbutton(where, text="Put it on the Desktop, in",
                        variable=self.n_desk).pack(side="left")
        self.n_where = tk.StringVar()
        self.where_box = ttk.Combobox(where, textvariable=self.n_where,
                                      state="readonly", width=28)
        self.where_box.pack(side="left", padx=8)
        self._fill_where()
        ttk.Checkbutton(f, text="Add it to the applications menu",
                        variable=self.n_menu).grid(
            row=7, column=0, columnspan=3, sticky="w", pady=2)

        ttk.Label(f, text="Tip: a Python script is run as “python3 script.py”, "
                          "so it doesn't need to be executable.",
                  style="Muted.TLabel").grid(row=8, column=0, columnspan=3,
                                             sticky="w", pady=(10, 0))
        ttk.Button(f, text="Create shortcut", style="Accent.TButton",
                   command=self.create).grid(row=9, column=0, columnspan=3,
                                             sticky="w", pady=(14, 0))

    def _fill_where(self):
        """The desktop and the folders on it, for a new shortcut."""
        self.wheres = {"the desktop itself": DESKTOP}
        try:
            for d in sorted(DESKTOP.iterdir(), key=lambda x: x.name.lower()):
                if (d.is_dir() and not d.name.startswith(".")
                        and d.name not in SKIP_DIRS):
                    self.wheres[d.name] = d
        except OSError:
            pass
        self.where_box.configure(values=list(self.wheres))
        if self.n_where.get() not in self.wheres:
            self.n_where.set("the desktop itself")

    def pick_cmd(self):
        p = filedialog.askopenfilename(initialdir=str(HOME), title="Choose program")
        if p:
            self.n_cmd.set(p)
            if not self.n_name.get():
                self.n_name.set(Path(p).stem.replace("-", " ").replace("_", " ").title())
            if not self.n_dir.get():
                self.n_dir.set(str(Path(p).parent))

    def pick_icon(self):
        p = filedialog.askopenfilename(
            initialdir=str(HOME), title="Choose icon",
            filetypes=[("Images", "*.png *.svg *.xpm *.ico"), ("All files", "*")])
        if p:
            self.n_icon.set(p)

    def pick_dir(self):
        p = filedialog.askdirectory(initialdir=str(HOME))
        if p:
            self.n_dir.set(p)

    def create(self):
        name = self.n_name.get().strip()
        cmd = self.n_cmd.get().strip()
        if not name or not cmd:
            messagebox.showwarning("Missing info", "Name and program are required.")
            return
        if not (self.n_desk.get() or self.n_menu.get()):
            messagebox.showwarning("Nowhere to put it",
                                   "Tick Desktop and/or applications menu.")
            return

        target = Path(cmd).expanduser()
        if target.exists():
            if target.suffix == ".py":
                exec_line = f"python3 {shlex.quote(str(target))}"
            elif target.suffix == ".sh" and not is_exec(target):
                exec_line = f"bash {shlex.quote(str(target))}"
            else:
                exec_line = shlex.quote(str(target))
                if not is_exec(target):
                    try:
                        target.chmod(target.stat().st_mode | stat.S_IXUSR)
                    except OSError:
                        pass
        else:
            exec_line = cmd  # treat as a command, e.g. "chromium --kiosk ..."

        lines = ["[Desktop Entry]", "Type=Application", f"Name={name}",
                 f"Exec={exec_line}",
                 f"Terminal={'true' if self.n_term.get() else 'false'}"]
        if self.n_icon.get().strip():
            lines.append(f"Icon={self.n_icon.get().strip()}")
        if self.n_dir.get().strip():
            lines.append(f"Path={self.n_dir.get().strip()}")
        lines.append("Categories=Utility;")
        content = "\n".join(lines) + "\n"

        made = []
        fname = safe_filename(name) + ".desktop"
        dests = []
        if self.n_desk.get():
            dests.append(self.wheres.get(self.n_where.get(), DESKTOP))
        if self.n_menu.get():
            dests.append(HOME / ".local" / "share" / "applications")
        for d in dests:
            try:
                d.mkdir(parents=True, exist_ok=True)
                p = d / fname
                if p.exists() and not messagebox.askyesno(
                        "Replace?", f"{p} already exists. Replace it?"):
                    continue
                p.write_text(content)
                p.chmod(0o644)
                run(["gio", "set", str(p), "metadata::trust", "true"])
                made.append(str(p))
            except OSError as e:
                messagebox.showerror("Couldn't create", f"{d}: {e}")
        if made:
            self.status.set("Created " + ", ".join(made))
            self.refresh()


if __name__ == "__main__":
    App().mainloop()
