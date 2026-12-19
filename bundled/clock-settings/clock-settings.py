#!/usr/bin/env python3
"""Clock Settings - the clock in the corner of the Raspberry Pi desktop, with tick boxes instead of %H:%M codes.

It writes the clock's format to ~/.config/wf-panel-pi/wf-panel-pi.ini, where the top bar looks for it. The bar picks the
change up by itself. Nothing else in that file is touched."""
import re
import subprocess
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

HOME = Path.home()
CONF = HOME / ".config/wf-panel-pi/wf-panel-pi.ini"
SYSTEM = Path("/etc/xdg/wf-panel-pi/wf-panel-pi.ini")
# the clock reads [clock] time_format; older bars read [panel] clock_format. Both are written, so either works
KEYS = (("clock", "time_format"), ("panel", "clock_format"))
OLD = ("clock", "format")                               # written by the first version of this app: nothing reads it
DEFAULT = "%H:%M"
BG, PANEL, FG, MUTED, ACCENT = "#1e1f22", "#2b2d31", "#e6e6e6", "#9aa0a6", "#e8743b"
DATES = [("No date", ""), ("Sat", "%a"), ("Sat 19", "%a %-d"), ("Dec 19", "%b %-d"), ("Sat Dec 19", "%a %b %-d"), ("12/19/2026", "%m/%d/%Y"),
         ("19/12/2026", "%d/%m/%Y"), ("2026-12-19", "%Y-%m-%d")]


def build(o):
    """The format code for these choices."""
    h = ("%H" if o["zero"] else "%-H") if o["h24"] else ("%I" if o["zero"] else "%-I")
    t = h + ":%M" + (":%S" if o["sec"] else "")
    if not o["h24"] and o["ampm"]:
        t += " %P" if o["small"] else " %p"
    return f"{o['date']}  {t}" if o["date"] else t


def parse(f):
    """The choices that make this format, or None if somebody wrote their own."""
    for date in sorted((d for _, d in DATES), key=len, reverse=True):
        if date and not f.startswith(date):
            continue
        rest = f[len(date):].strip()
        m = re.fullmatch(r"%([-_0]?)([HIkl]):%M(:%S)?( ?%[pP])?", rest) or (re.fullmatch(r"(%[RT])()()()", rest))
        if not m:
            continue
        if m.group(1) in ("%R", "%T"):
            return dict(h24=True, zero=True, sec=rest == "%T", ampm=True, small=False, date=date)
        h, flag, ap = m.group(2), m.group(1), (m.group(4) or "").strip()
        return dict(h24=h in "Hk", zero=h in "HI" and flag not in ("-", "_"), sec=bool(m.group(3)),
                    ampm=bool(ap) or h in "Hk", small=ap == "%P", date=date)
    return None


def read_key(path, section, key):
    sec, val = None, None
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return None
    for ln in lines:
        s = ln.strip()
        if s.startswith("[") and s.endswith("]"):
            sec = s[1:-1]
        elif sec == section and re.match(re.escape(key) + r"\s*=", s):
            val = s.split("=", 1)[1].strip()
    return val


def current():
    for path in (CONF, SYSTEM):
        for sec, key in KEYS:
            v = read_key(path, sec, key)
            if v:
                return v
    return DEFAULT


def set_key(text, section, key, value):
    """The file with one key set (or taken out, if value is None). Every other line stays as it is."""
    out, sec, done = [], None, value is None
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith("[") and s.endswith("]"):
            if sec == section and not done:
                while out and not out[-1].strip():      # (before the blank line that ends the section)
                    out.pop()
                out += [f"{key}={value}", ""]; done = True
            sec = s[1:-1]
        elif sec == section and re.match(re.escape(key) + r"\s*=", s):
            if not done:
                out.append(f"{key}={value}"); done = True
            continue
        out.append(ln)
    if not done:
        if f"[{section}]" in (x.strip() for x in out):       # (it can be there already, higher up)
            i = next(n for n, x in enumerate(out) if x.strip() == f"[{section}]")
            out.insert(i + 1, f"{key}={value}")
            return "\n".join(out) + "\n"
        if sec != section:
            if out and out[-1].strip():
                out.append("")
            out.append(f"[{section}]")
        out.append(f"{key}={value}")
    return "\n".join(out) + "\n"


def write(fmt):
    CONF.parent.mkdir(parents=True, exist_ok=True)
    try:
        text = CONF.read_text()
    except FileNotFoundError:
        text = ""
    new = text
    for sec, key in KEYS:
        new = set_key(new, sec, key, fmt)
    new = set_key(new, *OLD, None)
    if (read_key(CONF, "clock", "analogue") or "").lower() in ("true", "1"):     # the round clock has no text to change
        new = set_key(new, "clock", "analogue", "false")
    if new != text:
        with open(CONF, "w") as f:                      # in place: the bar watches this very file
            f.write(new)


def repair():
    """The first version of this app saved the choice under a name the clock doesn't read. Put it where it counts."""
    v = read_key(CONF, *OLD)
    if v:
        write(read_key(CONF, *KEYS[0]) or v)


def bar_running():
    try:
        return subprocess.run(["pgrep", "-f", "wf-panel-pi"], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return True


class App(tk.Tk):
    def __init__(self):
        super().__init__(className="clock-settings")
        self.title("Clock Settings"); self.configure(bg=BG); self.resizable(False, False)
        st = ttk.Style(self); st.theme_use("clam")
        st.configure(".", background=BG, foreground=FG, fieldbackground=PANEL, font=("DejaVu Sans", 11))
        st.configure("Muted.TLabel", foreground=MUTED, font=("DejaVu Sans", 9))
        st.configure("TButton", background=PANEL, foreground=FG, padding=(12, 7), borderwidth=0)
        st.map("TButton", background=[("active", "#3a3d43")])
        st.configure("Seg.Toolbutton", background=PANEL, foreground=FG, padding=(20, 9), borderwidth=0, anchor="center")
        st.map("Seg.Toolbutton", background=[("selected", ACCENT), ("active", "#3a3d43")], foreground=[("selected", "#fff")])
        st.map("TCheckbutton", background=[("active", BG)], foreground=[("disabled", "#5c6066")])
        st.configure("TCombobox", foreground=FG, background=PANEL, arrowcolor=FG)
        st.map("TCombobox", fieldbackground=[("readonly", PANEL)], foreground=[("readonly", FG)], selectforeground=[("readonly", FG)],
               selectbackground=[("readonly", PANEL)])
        self.option_add("*TCombobox*Listbox.background", PANEL); self.option_add("*TCombobox*Listbox.foreground", FG)
        repair(); self.fmt = current(); o = parse(self.fmt)
        self.before = {k: read_key(CONF, *k) for k in KEYS}           # for Undo
        self.own = o is None
        o = o or dict(h24=False, zero=False, sec=False, ampm=True, small=False, date="")
        f = ttk.Frame(self, padding=18); f.pack()
        self.show = tk.StringVar()
        tk.Label(f, textvariable=self.show, bg=PANEL, fg=FG, font=("DejaVu Sans", 22, "bold"), width=22, pady=14).grid(row=0, column=0, columnspan=2, sticky="ew")
        self.h24 = tk.BooleanVar(value=o["h24"])
        seg = ttk.Frame(f); seg.grid(row=1, column=0, columnspan=2, sticky="ew", pady=14); seg.columnconfigure((0, 1), weight=1, uniform="a")
        for i, (t, v) in enumerate((("12 hour", False), ("24 hour", True))):
            ttk.Radiobutton(seg, text=t, value=v, variable=self.h24, style="Seg.Toolbutton", command=self.hours).grid(row=0, column=i, sticky="ew", padx=(0, 4) if not i else (4, 0))
        self.v, self.c = {}, {}
        for i, (k, t) in enumerate((("ampm", "Show AM / PM"), ("small", "Small letters (am / pm)"), ("sec", "Show seconds"), ("zero", "Zero in front (02:05)"))):
            self.v[k] = tk.BooleanVar(value=o[k])
            self.c[k] = ttk.Checkbutton(f, text=t, variable=self.v[k], command=self.change)
            self.c[k].grid(row=2 + i // 2, column=i % 2, sticky="w", pady=5, padx=(0, 18))
        ttk.Label(f, text="Date next to it").grid(row=4, column=0, sticky="w", pady=(10, 4))
        now = time.localtime(); self.dates = {(time.strftime(d, now) if d else n): d for n, d in DATES}
        self.date = tk.StringVar(value=next(n for n, d in self.dates.items() if d == o["date"]))
        cb = ttk.Combobox(f, textvariable=self.date, values=list(self.dates), state="readonly", width=18)
        cb.grid(row=4, column=1, sticky="e", pady=(10, 4)); cb.bind("<<ComboboxSelected>>", lambda e: (cb.selection_clear(), self.change()))
        row = ttk.Frame(f); row.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(16, 0))
        ttk.Button(row, text="Undo", command=self.undo).pack(side="left")
        ttk.Button(row, text="Close", command=self.destroy).pack(side="right")
        self.note = tk.StringVar(value="Changes show on the top bar straight away.")
        ttk.Label(f, textvariable=self.note, style="Muted.TLabel", wraplength=400).grid(row=6, column=0, columnspan=2, sticky="w", pady=(12, 0))
        if self.own:
            self.note.set(f"Your clock uses its own format now ({self.fmt}). Changing anything here replaces it. Undo brings it back.")
        elif not bar_running():
            self.note.set("The Raspberry Pi top bar isn't running here, so changes will show when it is.")
        self.grey(); self.tick()

    def choices(self):
        return dict({k: v.get() for k, v in self.v.items()}, h24=self.h24.get(), date=self.dates[self.date.get()])

    def grey(self):
        off = self.h24.get()
        self.c["ampm"].state(["disabled" if off else "!disabled"])
        self.c["small"].state(["disabled" if off or not self.v["ampm"].get() else "!disabled"])

    def hours(self):
        self.v["zero"].set(self.h24.get())              # the usual look: 2:05 PM, but 02:05 in 24 hour
        self.change()

    def change(self):
        self.grey(); self.save(build(self.choices()))

    def save(self, fmt):
        try:
            write(fmt); self.fmt = fmt; self.note.set("Saved. Changes show on the top bar straight away.")
        except OSError as e:
            messagebox.showerror("Clock Settings", f"Couldn't save it:\n{e}")
        self.preview()

    def undo(self):
        try:
            text = CONF.read_text() if CONF.exists() else ""
            for (sec, key), v in self.before.items():
                text = set_key(text, sec, key, v)
            if CONF.exists():
                with open(CONF, "w") as f:
                    f.write(text)
        except OSError as e:
            messagebox.showerror("Clock Settings", str(e)); return
        self.fmt = current(); o = parse(self.fmt)
        if o:
            self.h24.set(o["h24"]); self.date.set(next(n for n, d in self.dates.items() if d == o["date"]))
            for k, v in self.v.items():
                v.set(o[k])
        self.grey(); self.preview(); self.note.set("Back to how it was when you opened this.")

    def preview(self):
        self.show.set(time.strftime(self.fmt).strip())

    def tick(self):
        self.preview(); self.after(250, self.tick)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--set":      # from a script:  clock-settings.py --set "%-I:%M %p"
        write(sys.argv[2])
    elif sys.argv[1:] == ["--repair"]:
        repair()
    else:
        App().mainloop()
