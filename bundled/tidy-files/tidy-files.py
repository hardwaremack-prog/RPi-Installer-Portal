#!/usr/bin/env python3
"""Tidy Files - your files in a detailed list with a check box on every one.

Tick files, then Copy, Cut, Rename or Trash them. Nothing is ever overwritten (a second copy gets " (2)"), and Trash means
the Trash, so it can be brought back from there.   tidy-files.py [FOLDER]"""
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

HOME = Path.home()
BG, PANEL, FG, MUTED, ACCENT = "#1e1f22", "#2b2d31", "#e6e6e6", "#9aa0a6", "#e8743b"
KINDS = {"png jpg jpeg gif webp bmp svg heic": "Picture", "mp3 opus ogg wav flac m4a": "Music", "mid midi kar": "MIDI song", "mp4 mkv webm avi mov": "Video",
         "zip gz xz tar 7z rar bz2": "Archive", "txt md log ini conf cfg json csv yml yaml": "Text", "pdf": "PDF", "doc docx odt rtf": "Document",
         "xls xlsx ods": "Spreadsheet", "ppt pptx odp": "Slides", "html htm": "Web page", "py sh js c cpp h ino": "Program", "img iso": "Disk image",
         "desktop": "Shortcut", "deb": "Installer"}
KIND = {e: n for es, n in KINDS.items() for e in es.split()}


def size_text(n):
    for u in ("bytes", "KB", "MB", "GB"):
        if n < 1000 or u == "GB":
            return f"{n} {u}" if u == "bytes" else f"{n:.1f} {u}"
        n /= 1000


def listing(d, hidden=False):
    """[(path, is_folder, size, changed, kind)] for a folder."""
    out = []
    with os.scandir(d) as it:
        for e in it:
            if e.name.startswith(".") and not hidden:
                continue
            try:
                isdir = e.is_dir()
                st = e.stat() if os.path.exists(e.path) else e.stat(follow_symlinks=False)
            except OSError:
                continue
            kind = "Folder" if isdir else KIND.get(e.name.rsplit(".", 1)[-1].lower() if "." in e.name[1:] else "", "File")
            out.append((e.path, isdir, 0 if isdir else st.st_size, st.st_mtime, kind + (" (link)" if e.is_symlink() else "")))
    return out


def free_name(p):
    """p, or p with (2), (3)... if something is there already."""
    p = Path(p)
    if not os.path.lexists(p):
        return p
    stem, ext = (p.name, "") if p.is_dir() else (p.stem, p.suffix)
    n = 2
    while os.path.lexists(p.with_name(f"{stem} ({n}){ext}")):
        n += 1
    return p.with_name(f"{stem} ({n}){ext}")


def put(src, folder, move):
    """Copy or move one thing into a folder. Returns where it went, or None if it's there already."""
    src, folder = Path(src), Path(folder)
    if not os.path.lexists(src):
        raise OSError("it isn't there any more")
    here = src.parent.resolve() == folder.resolve()
    if src.is_dir() and not src.is_symlink() and (folder.resolve() == src.resolve() or src.resolve() in folder.resolve().parents):
        raise OSError("a folder can't go inside itself")
    if move and here:
        return None
    dst = free_name(folder / src.name)
    if move:
        shutil.move(str(src), str(dst))
    elif src.is_symlink():
        os.symlink(os.readlink(src), dst)
    elif src.is_dir():
        shutil.copytree(src, dst, symlinks=True)
    else:
        shutil.copy2(src, dst)
    return dst


def trash(p):
    r = subprocess.run(["gio", "trash", "--", str(p)], capture_output=True, text=True)
    if r.returncode:
        raise OSError((r.stderr.strip().splitlines() or ["the Trash didn't take it"])[-1].split(": ")[-1])


def open_file(p):
    """The way the desktop opens it. A desktop shortcut starts its app."""
    cmd = ["gio", "launch", str(p)] if str(p).endswith(".desktop") else ["xdg-open", str(p)]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


class App(tk.Tk):
    COLS = (("#0", "Name", 340), ("size", "Size", 90), ("kind", "Type", 120), ("when", "Changed", 175))

    def __init__(self, start):
        super().__init__(className="tidy-files")
        self.title("Tidy Files"); self.geometry("940x600"); self.minsize(640, 380); self.configure(bg=BG)
        self.dir, self.back, self.ticked, self.rows = None, [], set(), {}
        self.clip, self.sort, self.down, self.busy, self.q = None, "#0", False, False, queue.Queue()
        self.hidden = tk.BooleanVar(value=False)
        self.style(); self.build()
        for k, f in (("<BackSpace>", self.up), ("<F5>", self.refresh), ("<Delete>", self.do_trash), ("<F2>", self.do_rename), ("<Control-c>", lambda: self.take(False)),
                     ("<Control-x>", lambda: self.take(True)), ("<Control-v>", self.paste), ("<Control-a>", lambda: self.tick_all(True)), ("<Alt-Left>", self.go_back)):
            self.bind(k, lambda e, f=f: None if isinstance(e.widget, tk.Entry) or isinstance(e.widget, ttk.Entry) else (f(), "break")[1])
        self.go(start)

    def style(self):
        st = ttk.Style(self); st.theme_use("clam")
        st.configure(".", background=BG, foreground=FG, fieldbackground=PANEL, bordercolor=PANEL, font=("DejaVu Sans", 10))
        st.configure("Muted.TLabel", foreground=MUTED)
        st.configure("TButton", background=PANEL, foreground=FG, padding=(10, 6), borderwidth=0)
        st.map("TButton", background=[("disabled", BG), ("active", "#3a3d43")], foreground=[("disabled", "#5c6066")])
        st.configure("Place.TButton", anchor="w", padding=(10, 7))
        st.map("TCheckbutton", background=[("active", BG)])
        st.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG, rowheight=27, borderwidth=0)
        st.configure("Treeview.Heading", background="#33363b", foreground=FG, borderwidth=0, padding=(4, 5))
        st.map("Treeview.Heading", background=[("active", "#3a3d43")])
        st.map("Treeview", background=[("selected", "#44474e")])
        st.configure("TEntry", foreground=FG, insertcolor=FG)
        st.configure("Vertical.TScrollbar", background="#44474e", troughcolor=BG, bordercolor=BG, arrowcolor=FG)
        st.map("Vertical.TScrollbar", background=[("disabled", BG)], arrowcolor=[("disabled", BG)])

    def box(self, kind, folder):
        """A check box with a small folder or page beside it."""
        im = tk.PhotoImage(master=self, width=46, height=20)
        edge, fill = (MUTED, PANEL) if kind == "off" else (ACCENT, ACCENT)
        im.put(edge, to=(1, 2, 17, 18)); im.put(fill, to=(2, 3, 16, 17))
        if kind == "some":
            im.put("#ffffff", to=(5, 9, 13, 11))
        elif kind == "on":
            for x, y in ((4, 9), (5, 10), (6, 11), (7, 12), (8, 11), (9, 10), (10, 9), (11, 8), (12, 7), (13, 6)):
                im.put("#ffffff", to=(x, y, x + 1, y + 3))
        if folder is True:
            im.put("#d9a441", to=(24, 4, 32, 7)); im.put("#f0c05a", to=(24, 6, 41, 17))
        elif folder is False:
            im.put("#c9ced6", to=(27, 3, 39, 18))
            for y in (7, 10, 13):
                im.put("#7d848e", to=(29, y, 37, y + 1))
        return im

    def build(self):
        self.boxes = {(k, f): self.box(k, f) for k in ("off", "on", "some") for f in (True, False, None)}
        top = ttk.Frame(self, padding=(10, 10, 10, 4)); top.pack(fill="x")
        ttk.Button(top, text="\u25c0 Back", command=self.go_back).pack(side="left")
        ttk.Button(top, text="\u25b2 Up", command=self.up).pack(side="left", padx=6)
        self.path = tk.StringVar(); e = ttk.Entry(top, textvariable=self.path); e.pack(side="left", fill="x", expand=True, ipady=4)
        e.bind("<Return>", lambda _e: (self.go(Path(self.path.get()).expanduser()), self.tree.focus_set()))
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="left", padx=(6, 0))

        foot = ttk.Frame(self, padding=(12, 4, 12, 10)); foot.pack(side="bottom", fill="x")
        self.status = tk.StringVar(); ttk.Checkbutton(foot, text="Show hidden files", variable=self.hidden, command=self.refresh).pack(side="right")
        ttk.Label(foot, textvariable=self.status, style="Muted.TLabel").pack(side="left", fill="x", expand=True)
        acts = ttk.Frame(self, padding=(10, 8, 10, 2)); acts.pack(side="bottom", fill="x")
        self.b = {}
        for k, t, f in (("copy", "Copy", lambda: self.take(False)), ("cut", "Cut (move)", lambda: self.take(True)), ("paste", "Paste here", self.paste),
                        ("rename", "Rename", self.do_rename), ("trash", "Move to Trash", self.do_trash)):
            self.b[k] = ttk.Button(acts, text=t, command=f); self.b[k].pack(side="left", padx=(0, 6))
        self.b["new"] = ttk.Button(acts, text="New folder", command=self.new_folder); self.b["new"].pack(side="right")

        mid = ttk.Frame(self, padding=(10, 4)); mid.pack(fill="both", expand=True)
        self.places = ttk.Frame(mid); self.places.pack(side="left", fill="y", padx=(0, 8))
        self.tree = ttk.Treeview(mid, columns=[c for c, _, _ in self.COLS[1:]], selectmode="browse")
        for c, t, w in self.COLS:
            self.tree.heading(c, text=t, anchor="w", command=lambda c=c: self.sort_by(c))
            self.tree.column(c, width=w, anchor="e" if c == "size" else "w", stretch=c == "#0")
        self.tree.heading("#0", image=self.boxes["off", None])
        bar = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview); self.tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y"); self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Button-1>", self.click); self.tree.bind("<Double-1>", self.double)
        self.tree.bind("<space>", lambda e: (self.toggle(self.tree.focus()), "break")[1])
        self.tree.bind("<Return>", lambda e: (self.open(self.tree.focus()), "break")[1])

    def show_places(self):
        for w in self.places.winfo_children():
            w.destroy()
        ps = [("Home", HOME)] + [(n, HOME / n) for n in ("Desktop", "Documents", "Downloads", "Music", "Pictures", "Videos") if (HOME / n).is_dir()]
        for base in (Path("/media") / os.environ.get("USER", HOME.name), Path("/run/media") / os.environ.get("USER", HOME.name)):
            try:
                ps += [(d.name[:16], d) for d in sorted(base.iterdir()) if d.is_dir()]      # USB drives and cards
            except OSError:
                pass
        for n, d in ps:
            ttk.Button(self.places, text=n, width=13, style="Place.TButton", command=lambda d=d: self.go(d)).pack(fill="x", pady=(0, 3))

    # ---- moving around
    def go(self, d, back=False):
        d = Path(os.path.abspath(d))
        try:
            items = listing(d, self.hidden.get())
        except OSError as e:
            messagebox.showerror("Tidy Files", f"Can't open {d}:\n{e.strerror or e}")
            self.path.set(str(self.dir or HOME))
            if self.dir is None:
                self.go(HOME)
            return
        if self.dir and d != self.dir:
            self.ticked.clear()
            if not back:
                self.back.append(self.dir)
        new, self.dir = d != self.dir, d
        self.path.set(str(d)); self.title(f"{d.name or '/'} - Tidy Files"); self.items = items
        self.ticked &= {i[0] for i in items}
        self.show_places(); self.fill(top=new)

    def refresh(self): self.go(self.dir)

    def up(self): self.go(self.dir.parent)

    def go_back(self):
        if self.back:
            self.go(self.back.pop(), back=True)

    def sort_by(self, c):
        self.down = not self.down if c == self.sort else c in ("size", "when")
        self.sort = c; self.fill()

    def fill(self, top=False):
        pos, focus = self.tree.yview()[0], self.tree.focus()
        name = lambda i: os.path.basename(i[0]).lower()
        key = {"#0": name, "size": lambda i: (i[2], name(i)), "kind": lambda i: (i[4], name(i)), "when": lambda i: i[3]}[self.sort]
        items = sorted(self.items, key=key, reverse=self.down); items.sort(key=lambda i: not i[1])      # folders first
        self.tree.delete(*self.tree.get_children()); self.rows = {}
        for p, isdir, size, when, kind in items:
            self.rows[p] = isdir
            t = time.localtime(when)
            self.tree.insert("", "end", iid=p, text=" " + os.path.basename(p), image=self.boxes["off", isdir],
                             values=("" if isdir else size_text(size), kind, time.strftime("%b %-d, %Y  %-I:%M %p", t)))
        if not top:
            self.tree.yview_moveto(pos)
        if self.rows:
            f = focus if focus in self.rows else next(iter(self.rows))
            self.tree.focus(f); self.tree.selection_set(f)
        for c, t, _ in self.COLS:
            self.tree.heading(c, text=t + ("  \u25bc" if self.down else "  \u25b2") * (c == self.sort))
        self.marks()

    # ---- check boxes
    def marks(self, only=None):
        for p in only or self.rows:
            self.tree.item(p, image=self.boxes["on" if p in self.ticked else "off", self.rows[p]])
        n = len(self.ticked)
        self.tree.heading("#0", image=self.boxes["off" if not n else "on" if n == len(self.rows) else "some", None])
        for k in ("copy", "cut", "trash"):
            self.b[k].state(["!disabled" if n and not self.busy else "disabled"])
        self.b["rename"].state(["!disabled" if n == 1 and not self.busy else "disabled"])
        self.b["paste"].state(["!disabled" if self.clip and not self.busy else "disabled"])
        self.b["paste"].configure(text=f"Paste here ({len(self.clip[0])})" if self.clip else "Paste here")
        self.b["new"].state(["disabled" if self.busy else "!disabled"])
        if not self.busy:
            big = sum(i[2] for i in self.items if i[0] in self.ticked)
            self.status.set(f"{n} of {len(self.rows)} ticked" + (f", {size_text(big)}" if big else "") if n else f"{len(self.rows)} items")

    def toggle(self, p):
        if p in self.rows:
            self.ticked ^= {p}; self.marks([p])

    def tick_all(self, on=None):
        on = len(self.ticked) < len(self.rows) if on is None else on
        self.ticked = set(self.rows) if on else set(); self.marks()

    def click(self, e):
        region = self.tree.identify_region(e.x, e.y)
        if region == "heading" and self.tree.identify_column(e.x) == "#0" and "image" in self.tree.identify_element(e.x, e.y):
            self.tick_all(); return "break"
        if region == "tree" and e.x < self.tree.bbox(self.tree.identify_row(e.y), "#0")[0] + 42:
            p = self.tree.identify_row(e.y); self.tree.focus(p); self.tree.selection_set(p); self.toggle(p); return "break"
        return None

    def double(self, e):
        p = self.tree.identify_row(e.y)
        if p and self.tree.identify_region(e.x, e.y) in ("tree", "cell") and e.x >= self.tree.bbox(p, "#0")[0] + 42:
            self.open(p)
        return "break"

    def open(self, p):
        if p not in self.rows:
            return
        if self.rows[p]:
            self.go(p)
        else:
            open_file(p); self.status.set(f"Opening {os.path.basename(p)}...")

    # ---- doing things with what's ticked
    def take(self, move):
        if self.ticked and not self.busy:
            self.clip = (sorted(self.ticked), move); self.marks()
            self.status.set(f"{len(self.clip[0])} ready to {'move' if move else 'copy'}. Open the folder they should go in, then press Paste here.")

    def work(self, word, things, f, after=None):
        """Run f on each thing without freezing the window, then say how it went."""
        self.busy = True; self.marks(); bad = []

        def go():
            for n, p in enumerate(things, 1):
                self.q.put(f"{word} {n} of {len(things)}: {os.path.basename(p)}")
                try:
                    f(p)
                except (OSError, shutil.Error) as e:
                    bad.append(f"{os.path.basename(p)}: {getattr(e, 'strerror', None) or (e.args[0] if e.args else e)}"[:160])
            self.q.put(None)

        def watch():
            try:
                while True:
                    m = self.q.get_nowait()
                    if m is None:
                        self.busy = False
                        if after:
                            after()
                        self.refresh(); self.status.set(f"Done: {len(things) - len(bad)} of {len(things)}." if bad else f"Done. {len(things)} item{'s' * (len(things) != 1)}.")
                        if bad:
                            messagebox.showwarning("Tidy Files", "These didn't work:\n\n" + "\n".join(bad[:12]) + (f"\n...and {len(bad) - 12} more" if len(bad) > 12 else ""))
                        return
                    self.status.set(m)
            except queue.Empty:
                self.after(80, watch)
        threading.Thread(target=go, daemon=True).start(); watch()

    def paste(self):
        if not self.clip or self.busy:
            return
        (things, move), to = self.clip, self.dir

        def after():
            if move:
                self.clip = None
        self.work("Moving" if move else "Copying", things, lambda p: put(p, to, move), after)

    def do_trash(self):
        things = sorted(self.ticked)
        if things and not self.busy and messagebox.askyesno("Move to Trash", (f"Move {os.path.basename(things[0])}" if len(things) == 1 else f"Move these {len(things)} items") +
                                                            " to the Trash?\n\nYou can get them back from the Trash."):
            self.work("Moving to the Trash", things, trash)

    def ask_name(self, title, start):
        n = simpledialog.askstring("Tidy Files", title, initialvalue=start, parent=self)
        n = (n or "").strip()
        if not n:
            return None
        if "/" in n or n in (".", ".."):
            messagebox.showwarning("Tidy Files", "A name can't have / in it."); return None
        if os.path.lexists(self.dir / n) and n != start:
            messagebox.showwarning("Tidy Files", f"There's already something called {n} here."); return None
        return n

    def do_rename(self):
        if len(self.ticked) != 1 or self.busy:
            return
        p = Path(next(iter(self.ticked))); n = self.ask_name("New name:", p.name)
        if n and n != p.name:
            try:
                os.rename(p, p.with_name(n)); self.ticked = {str(p.with_name(n))}; self.refresh()
            except OSError as e:
                messagebox.showerror("Tidy Files", f"Couldn't rename it:\n{e.strerror}")

    def new_folder(self):
        n = self.ask_name("Name for the new folder:", "New folder")
        if n:
            try:
                (self.dir / n).mkdir(); self.refresh()
            except OSError as e:
                messagebox.showerror("Tidy Files", f"Couldn't make it:\n{e.strerror}")


if __name__ == "__main__":
    a = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else HOME
    App(a if a.is_dir() else a.parent if a.exists() else HOME).mainloop()
