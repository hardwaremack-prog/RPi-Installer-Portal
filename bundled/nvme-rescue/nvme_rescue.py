#!/usr/bin/python3
"""NVMe Rescue: the window. All drive work happens in nvme_rescue_helper.py, which runs as root."""
import json, os, queue, shutil, subprocess, sys, threading, time
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

HERE = os.path.dirname(os.path.realpath(__file__))
HELPER = os.path.join(HERE, "nvme_rescue_helper.py")
NAVY, NAVY2, INK, MUTE = "#0F2537", "#1C3B54", "#14212B", "#566673"
PAGE, CARD, LINE = "#EDF1F4", "#FFFFFF", "#CFD8DF"
ORANGE, ORANGE_D = "#C8420A", "#A33506"
LEVELS = {"good": ("#1C7C54", "OK"), "warn": ("#B27300", "Heads up"), "bad": ("#BE2A2A", "Problem")}


def human(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or u == "TB":
            return f"{n:.0f} {u}" if u in ("B", "KB") or n >= 100 else f"{n:.1f} {u}"
        n /= 1000


class Engine:
    """Starts the root helper once, so there is at most one password prompt."""

    def __init__(self):
        self.q, self.calls, self.n, self.p = queue.Queue(), {}, 0, None

    def start(self):
        if os.geteuid() == 0:
            cmd = [sys.executable, HELPER]
        elif shutil.which("sudo") and subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode == 0:
            cmd = ["sudo", "-n", HELPER]
        else:
            cmd = ["pkexec", HELPER]
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            try:
                self.q.put(json.loads(line))
            except ValueError:
                pass
        self.q.put({"event": "gone"})

    def send(self, o):
        try:
            self.p.stdin.write(json.dumps(o) + "\n")
            self.p.stdin.flush()
        except (OSError, ValueError, AttributeError):
            self.q.put({"event": "gone"})

    def call(self, cmd, args=None, **on):
        self.n += 1
        self.calls[self.n] = on
        self.send({"id": self.n, "cmd": cmd, "args": args or {}})
        return self.n


class App(tk.Tk):
    PAGES = [("home", "Start here"), ("check", "Check the drive"), ("hat", "HAT test"), ("boot", "Won't start up"), ("files", "Copy files off"),
             ("deleted", "Find deleted files"), ("copy", "Make a rescue copy"), ("repair", "Repair")]

    def __init__(self):
        super().__init__(className="nvme-rescue")
        self.title("NVMe Rescue")
        w, h = min(1060, self.winfo_screenwidth() - 20), min(700, self.winfo_screenheight() - 70)
        self.geometry(f"{w}x{h}")
        self.minsize(860, 500)
        self.configure(bg=PAGE)
        self.box = None
        self.hat_q, self.hat_auto = {}, None
        self.engine, self.data, self.disk, self.job = Engine(), {"disks": [], "places": []}, None, None
        self.ready = False
        self._style()
        self._layout()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.show("home")
        self.engine.start()
        self.after(60, self.pump)

    # ------------------------------------------------------------ look
    def _style(self):
        have = set(tkfont.families())
        fam = next((f for f in ("Nunito Sans", "PibotoLt", "Piboto", "Noto Sans", "DejaVu Sans") if f in have), "TkDefaultFont")
        self.f = {"body": (fam, 11), "bold": (fam, 11, "bold"), "small": (fam, 10), "h1": (fam, 19, "bold"),
                  "h2": (fam, 13, "bold"), "nav": (fam, 12), "mono": ("DejaVu Sans Mono", 9)}
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure(".", background=CARD, foreground=INK, font=self.f["body"], bordercolor=LINE, lightcolor=CARD,
                    darkcolor=LINE, troughcolor="#DDE4E9", focuscolor=ORANGE)
        s.configure("TButton", padding=(14, 8), background="#E4EAEE", relief="flat", borderwidth=1)
        s.map("TButton", background=[("disabled", "#EEF1F3"), ("active", "#D5DEE4")], foreground=[("disabled", "#8A969F")])
        s.configure("Go.TButton", background=ORANGE, foreground="white", font=self.f["bold"], bordercolor=ORANGE, lightcolor=ORANGE)
        s.map("Go.TButton", background=[("disabled", "#D9C3B9"), ("active", ORANGE_D)], foreground=[("disabled", "white")])
        s.configure("Horizontal.TProgressbar", background=ORANGE, bordercolor="#DDE4E9", lightcolor=ORANGE, darkcolor=ORANGE)
        s.configure("Treeview", rowheight=30, fieldbackground=CARD, background=CARD, borderwidth=0)
        s.configure("Treeview.Heading", font=self.f["small"], background="#E4EAEE", relief="flat", padding=5)
        s.map("Treeview", background=[("selected", "#DCE7EF")], foreground=[("selected", INK)])
        s.configure("TCombobox", padding=6, arrowsize=16)
        s.map("TCombobox", fieldbackground=[("readonly", CARD)], selectbackground=[("readonly", CARD)], selectforeground=[("readonly", INK)])
        s.configure("TCheckbutton", background=CARD, padding=4, indicatorsize=18)
        s.map("TCheckbutton", background=[("active", CARD)])
        s.configure("TRadiobutton", background=CARD, padding=4, indicatorsize=16)
        s.map("TRadiobutton", background=[("active", CARD)])
        self.option_add("*TCombobox*Listbox.font", self.f["body"])

    def _layout(self):
        side = tk.Frame(self, bg=NAVY, width=224)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        top = tk.Frame(side, bg=NAVY)
        top.pack(fill="x", padx=16, pady=(18, 16))
        try:
            self.icon = tk.PhotoImage(file=os.path.join(HERE, "nvme-rescue-48.png"))
            self.iconphoto(True, tk.PhotoImage(file=os.path.join(HERE, "nvme-rescue.png")))
            tk.Label(top, image=self.icon, bg=NAVY).pack(side="left", padx=(0, 10))
        except tk.TclError:
            pass
        tk.Label(top, text="NVMe\nRescue", bg=NAVY, fg="white", font=self.f["h2"], justify="left").pack(side="left")
        self.nav = {}
        for key, name in self.PAGES:
            b = tk.Button(side, text=name, anchor="w", bd=0, relief="flat", bg=NAVY, fg="#D3DEE7", font=self.f["nav"], padx=18, pady=8,
                          activebackground=NAVY2, activeforeground="white", highlightthickness=1, highlightbackground=NAVY,
                          highlightcolor="white", cursor="hand2", command=lambda k=key: self.show(k))
            b.pack(fill="x")
            self.nav[key] = b

        main = tk.Frame(self, bg=PAGE)
        main.pack(side="left", fill="both", expand=True)
        bar = tk.Frame(main, bg=CARD, highlightthickness=1, highlightbackground=LINE)
        bar.pack(fill="x")
        tk.Label(bar, text="Drive", bg=CARD, fg=MUTE, font=self.f["bold"]).pack(side="left", padx=(18, 8), pady=12)
        ttk.Button(bar, text="Refresh", command=self.refresh).pack(side="right", padx=(8, 14))
        self.pick = ttk.Combobox(bar, state="readonly")
        self.pick.pack(side="left", fill="x", expand=True)
        self.pick.bind("<<ComboboxSelected>>", lambda e: self.choose(self.pick.current()))

        self.jobbar = tk.Frame(main, bg=CARD, highlightthickness=1, highlightbackground=LINE)
        self.job_text = tk.Label(self.jobbar, bg=CARD, fg=INK, font=self.f["body"], anchor="w")
        self.job_text.pack(fill="x", padx=18, pady=(10, 4))
        row = tk.Frame(self.jobbar, bg=CARD)
        row.pack(fill="x", padx=18, pady=(0, 12))
        self.stop_btn = ttk.Button(row, text="Stop", command=self.stop)
        self.stop_btn.pack(side="right", padx=(12, 0))
        self.bar = ttk.Progressbar(row, maximum=100)
        self.bar.pack(side="left", fill="x", expand=True)

        self.canvas = tk.Canvas(main, bg=PAGE, highlightthickness=0)
        self.scroll = ttk.Scrollbar(main, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._scrollset)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=PAGE)
        self.win = self.canvas.create_window(0, 0, anchor="nw", window=self.body)
        self.body.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", self._fit)
        for ev, d in (("<MouseWheel>", None), ("<Button-4>", -2), ("<Button-5>", 2)):
            self.bind_all(ev, lambda e, d=d: self._wheel(e, d))
        self.wraps = []

    def _scrollset(self, a, b):
        self.scroll.set(a, b)
        if float(a) <= 0 and float(b) >= 1:
            self.scroll.pack_forget()
        elif not self.scroll.winfo_ismapped():
            self.scroll.pack(side="right", fill="y", before=self.canvas)

    def _wheel(self, e, d):
        if isinstance(e.widget, (ttk.Treeview, tk.Text)) or isinstance(e.widget, str) or not self.scroll.winfo_ismapped():
            return
        self.canvas.yview_scroll(d if d else (-2 if e.delta > 0 else 2), "units")

    def _fit(self, e=None):
        w = self.canvas.winfo_width()
        self.canvas.itemconfigure(self.win, width=w)
        self.wraps = [(l, pad) for l, pad in self.wraps if l.winfo_exists()]
        for l, pad in self.wraps:
            l.configure(wraplength=max(260, w - pad))

    def text(self, parent, s, font="body", fg=INK, pad=90, **pack):
        l = tk.Label(parent, text=s, bg=parent["bg"], fg=fg, font=self.f[font], justify="left", anchor="w")
        l.configure(wraplength=max(260, self.canvas.winfo_width() - pad))
        self.wraps.append((l, pad))
        l.pack(**({"anchor": "w", "fill": "x"} | pack))
        return l

    def card(self, parent=None, color=None, **pack):
        outer = tk.Frame(parent or self.body, bg=CARD, highlightthickness=1, highlightbackground=LINE)
        outer.pack(**({"fill": "x", "padx": 22, "pady": (0, 12)} | pack))
        if color:
            tk.Frame(outer, bg=color, width=6).pack(side="left", fill="y")
        inner = tk.Frame(outer, bg=CARD)
        inner.pack(side="left", fill="both", expand=True, padx=16, pady=14)
        inner.outer = outer
        return inner

    def row(self, parent, **pack):
        f = tk.Frame(parent, bg=parent["bg"])
        f.pack(**({"fill": "x", "pady": (10, 0)} | pack))
        return f

    def button(self, parent, text, cmd, go=False, job=False, **pack):
        b = ttk.Button(parent, text=text, command=cmd, style="Go.TButton" if go else "TButton")
        b.pack(**({"side": "left", "padx": (0, 8)} | pack))
        if job:
            self.job_buttons.append(b)
            if self.job:
                b.state(["disabled"])
        return b

    # ---------------------------------------------------------- engine
    def pump(self):
        try:
            while True:
                self.handle(self.engine.q.get_nowait())
        except queue.Empty:
            pass
        self.after(60, self.pump)

    def handle(self, m):
        ev = m["event"]
        if ev == "ready":
            self.ready = True
            return self.refresh()
        if ev in ("gone", "fatal"):
            if not getattr(self, "dead", False):
                self.dead = True
                messagebox.showerror("NVMe Rescue", "NVMe Rescue needs permission to read drives, and didn't get it or lost it.\n\n"
                                     "Close this window, open it again and enter the Pi's password if it asks.")
            return
        on = self.engine.calls.get(m.get("id"), {})
        if ev == "progress":
            if on.get("progress"):
                on["progress"](m)
        elif ev == "log":
            if on.get("log"):
                on["log"](m["text"])
        else:
            self.engine.calls.pop(m.get("id"), None)
            if on.get("end"):
                on["end"]()
            if ev == "done" and on.get("done"):
                on["done"](m["result"])
            elif ev == "error":
                (on.get("error") or self.oops)(m["text"])
            elif ev == "cancelled" and on.get("cancelled"):
                on["cancelled"]()

    def oops(self, text):
        messagebox.showerror("NVMe Rescue", text)

    def ask(self, cmd, args=None, done=None, **on):
        return self.engine.call(cmd, args, done=done, **on)

    def run_job(self, title, cmd, args, done, log=None, cancelled=None):
        if self.job:
            return
        def progress(m):
            self.job_text.configure(text=f"{title}: {m['text']}" if m["text"] else title)
            self.set_bar(m["pct"])
        def end():
            self.job = None
            self.bar.stop()
            self.jobbar.pack_forget()
            for b in self.job_buttons:
                if b.winfo_exists():
                    b.state(["!disabled"])
            self.refresh()
        self.job_text.configure(text=title)
        self.stop_btn.state(["!disabled"])
        self.jobbar.pack(side="bottom", fill="x", before=self.canvas)
        self.set_bar(None)
        self.job = self.engine.call(cmd, args, done=done, progress=progress, end=end, log=log,
                                    cancelled=cancelled or (lambda: None))
        self.job_cmd = cmd
        for b in self.job_buttons:
            if b.winfo_exists():
                b.state(["disabled"])

    def set_bar(self, pct):
        if pct is None:
            if str(self.bar["mode"]) != "indeterminate":
                self.bar.configure(mode="indeterminate")
                self.bar.start(15)
        else:
            if str(self.bar["mode"]) != "determinate":
                self.bar.stop()
                self.bar.configure(mode="determinate")
            self.bar["value"] = pct

    def stop(self):
        if self.job_cmd == "repair" and not messagebox.askyesno(
                "Stop the repair?", "Stopping halfway can leave the drive worse than before. Stop anyway?", default="no", icon="warning"):
            return
        if self.job:
            self.stop_btn.state(["disabled"])
            self.job_text.configure(text="Stopping…")
            self.engine.send({"cmd": "cancel", "id": self.job})

    def close(self):
        if self.job and not messagebox.askyesno("Still working", "A job is still running. Stop it and close?", default="no"):
            return
        try:
            self.engine.p.stdin.close()
            self.engine.p.wait(20)
        except Exception:
            pass
        self.destroy()

    # ---------------------------------------------------------- drives
    def refresh(self, then=None):
        if self.ready:
            self.ask("scan", done=lambda r: self.got_drives(r, then))

    def got_drives(self, r, then=None):
        old = self.disk["path"] if self.disk else None
        before = json.dumps([self.data["disks"], self.disk and self.disk["path"]])
        self.data = r
        ds = r["disks"]
        self.pick["values"] = [self.drive_name(d) for d in ds]
        i = next((i for i, d in enumerate(ds) if d["path"] == old), None)
        if i is None:
            i = next((i for i, d in enumerate(ds) if d["nvme"] and not d["system"]), 0 if ds else None)
        self.disk = ds[i] if i is not None else None
        self.pick.set(self.drive_name(self.disk) if self.disk else "No drives found")
        if then:
            then()
        elif json.dumps([ds, self.disk and self.disk["path"]]) != before and not self.job and not self.keep:
            self.show(self.page)

    def drive_name(self, d):
        kind = "Rescue copy: " + os.path.basename(d["image"]) if d["image"] else ("NVMe: " if d["nvme"] else "") + d["model"]
        return f"{kind}  ·  {human(d['size'])}" + ("  ·  the Pi is running from this" if d["system"] else "")

    def choose(self, i):
        self.disk = self.data["disks"][i]
        self.pick.selection_clear()
        self.show(self.page)

    def need_drive(self):
        if self.disk:
            return True
        c = self.card()
        self.text(c, "No drive picked", "h2")
        self.text(c, "Plug the drive in and press Refresh at the top. If it's an NVMe drive in the Pi and it doesn't show up, "
                     "Check the drive can tell you why.", fg=MUTE)
        self.button(self.row(c), "Check the drive", lambda: self.show("check"), go=True)
        return False

    def system_note(self, text):
        if self.disk and self.disk["system"]:
            c = self.card(color=LEVELS["warn"][0])
            self.text(c, "The Pi is running from this drive", "bold", pad=100)
            self.text(c, text, pad=100)

    # ----------------------------------------------------------- pages
    def show(self, key):
        self.page, self.job_buttons, self.keep = key, [], False
        for k, b in self.nav.items():
            b.configure(bg=NAVY2 if k == key else NAVY, fg="white" if k == key else "#D3DEE7")
        for w in self.body.winfo_children():
            w.destroy()
        self.wraps = []
        self.canvas.yview_moveto(0)
        tk.Frame(self.body, bg=PAGE, height=18).pack()
        getattr(self, "page_" + key)()

    def title_block(self, title, sub):
        f = tk.Frame(self.body, bg=PAGE)
        f.pack(fill="x", padx=22, pady=(0, 14))
        self.text(f, title, "h1", pad=50)
        self.text(f, sub, fg=MUTE, pad=50)

    def page_home(self):
        self.title_block("What's going on with the drive?", "Pick the one that sounds right. Nothing on the drive changes until you press a repair button.")
        grid = tk.Frame(self.body, bg=PAGE)
        grid.pack(fill="x", padx=16)
        items = [("hat", "The Pi doesn't see it", "Find out if it's the cable, the HAT, a setting or the drive itself."),
                 ("boot", "The Pi won't start from it", "Check the start-up files and the order the Pi looks at drives."),
                 ("files", "I need my files off it", "Open the drive and copy folders to a USB stick or this Pi."),
                 ("deleted", "I deleted something", "Search the empty space for photos, videos and documents."),
                 ("copy", "It's dying or making errors", "Copy the whole drive first, skipping the bad spots."),
                 ("repair", "It says it's corrupted", "Check and fix the file system, with an undo.")]
        for i, (k, t, d) in enumerate(items):
            grid.columnconfigure(i % 2, weight=1, uniform="a")
            c = tk.Frame(grid, bg=CARD, highlightthickness=1, highlightbackground=LINE, cursor="hand2", takefocus=1)
            c.grid(row=i // 2, column=i % 2, sticky="nsew", padx=6, pady=6)
            a = tk.Label(c, text=t, bg=CARD, fg=INK, font=self.f["h2"], anchor="w", justify="left")
            b = tk.Label(c, text=d, bg=CARD, fg=MUTE, font=self.f["body"], anchor="nw", justify="left")
            a.pack(fill="x", padx=16, pady=(14, 2))
            b.pack(fill="both", expand=True, padx=16, pady=(0, 16))
            c.bind("<Configure>", lambda e, a=a, b=b: (a.configure(wraplength=e.width - 36), b.configure(wraplength=e.width - 36)))
            for w in (c, a, b):
                w.bind("<Button-1>", lambda e, k=k: self.show(k))
            c.bind("<Return>", lambda e, k=k: self.show(k))
            c.bind("<FocusIn>", lambda e, c=c: c.configure(highlightbackground=ORANGE, highlightcolor=ORANGE))
            c.bind("<FocusOut>", lambda e, c=c: c.configure(highlightbackground=LINE))
            c.bind("<Enter>", lambda e, c=c: c.configure(highlightbackground=ORANGE))
            c.bind("<Leave>", lambda e, c=c: c.configure(highlightbackground=LINE))
        f = tk.Frame(self.body, bg=PAGE)
        f.pack(fill="x", padx=22, pady=14)
        self.text(f, "Deleted something? Stop using that drive now. Shut the Pi down and start it from an SD card, because the system "
                     "regularly wipes the space deleted files used to be in.", fg=MUTE, pad=50)

    def findings(self, box, items):
        for w in box.winfo_children():
            w.destroy()
        for f in items:
            color, word = LEVELS[f["level"]]
            c = self.card(box, color, padx=0)
            self.text(c, f"{word}: {f['title']}", "bold", pad=110)
            self.text(c, f["detail"], pad=110)
            if f.get("fix"):
                self.fix_button(self.row(c), f["fix"])

    def fix_button(self, r, fix):
        names = {"enable_pcie": "Turn on the NVMe connector", "gen2": "Go back to normal speed", "power_saving_off": "Turn off drive sleep mode",
                 "boot_ids": "Point them at this drive", "order:nvme": "Try NVMe first, then SD",
                 "update_firmware": "Update the firmware"}
        if fix.startswith("goto:"):
            k = fix[5:]
            return self.button(r, dict(self.PAGES)[k], lambda: self.show(k), go=True)
        def go():
            if fix == "boot_ids":
                d = self.disk
                if messagebox.askyesno("Change the start-up files?", f"This edits cmdline.txt and fstab on:\n\n{self.drive_name(d)}\n\n"
                                       "The old files are kept next to them as backups."):
                    self.run_job("Fixing start-up files", "fix_boot_ids", {"device": d["path"]}, lambda _r: self.check_boot())
            elif fix == "order:nvme":
                self.set_order("nvme")
            elif messagebox.askyesno("Change a Pi setting?", f"{names[fix]}?\n\nThis changes the system you're running right now. "
                                     "A backup of the settings file is kept. The Pi needs a restart afterwards."):
                self.ask("apply_fix", {"fix": fix}, lambda r: messagebox.showinfo(
                    "Done", "Restart the Pi to use the new setting." + (f"\n\nThe old settings are saved in:\n{r['backup']}" if r["backup"] else "")))
        self.button(r, names[fix], go, go=True, job=True)

    # check
    def page_check(self):
        self.title_block("Check the drive", "Reads the drive's own health numbers and looks for connection and power trouble.")
        r = tk.Frame(self.body, bg=PAGE)
        r.pack(fill="x", padx=22, pady=(0, 12))
        self.button(r, "Check again", self.do_check, go=True)
        self.box = tk.Frame(self.body, bg=PAGE)
        self.box.pack(fill="x", padx=22)
        if self.ready:
            self.do_check()

    def do_check(self):
        box = self.box
        for w in box.winfo_children():
            w.destroy()
        self.text(box, "Checking…", fg=MUTE, pad=50)
        def done(r):
            if not box.winfo_exists():
                return
            self.findings(box, r["findings"])
            if r["facts"]:
                c = self.card(box, padx=0)
                self.text(c, "Health numbers", "bold")
                g = self.row(c)
                for i, (k, v) in enumerate(r["facts"].items()):
                    g.columnconfigure(i % 4, weight=1)
                    f = tk.Frame(g, bg=CARD)
                    f.grid(row=i // 4, column=i % 4, sticky="w", pady=(0, 10))
                    tk.Label(f, text=v, bg=CARD, fg=INK, font=self.f["h2"]).pack(anchor="w")
                    tk.Label(f, text=k, bg=CARD, fg=MUTE, font=self.f["small"]).pack(anchor="w")
            if r["log"]:
                c = self.card(box, padx=0)
                self.text(c, "What the Pi logged", "bold")
                self.logbox(c, 7, r["log"])
        self.ask("checkup", {"device": self.disk["path"] if self.disk else ""}, done,
                 error=lambda t: box.winfo_exists() and self.findings(box, [{"level": "bad", "title": "The check didn't finish", "detail": t}]))

    def logbox(self, parent, h, text=""):
        t = tk.Text(parent, height=h, bg="#F5F7F9", fg=INK, font=self.f["mono"], bd=0, padx=10, pady=8, wrap="word")
        t.pack(fill="x", pady=(8, 0))
        t.insert("end", text)
        t.configure(state="disabled")
        return t

    # HAT test
    QUESTIONS = [("enclosure", "Does the drive show up in a USB NVMe enclosure on any computer?",
                  [("works", "Yes"), ("dead", "No"), ("", "Haven't tried")]),
                 ("cable", "Did a new ribbon cable help?", [("fixed", "Yes, it works now"), ("same", "No change"), ("", "Haven't tried")]),
                 ("led", "Is the light on the HAT on?", [("on", "Yes"), ("off", "No"), ("none", "It has no light"), ("", "Haven't looked")])]

    def page_hat(self):
        self.title_block("HAT test", "Finds which part is stopping the drive from showing up: a setting, the ribbon cable, the HAT or the drive itself.")
        r = tk.Frame(self.body, bg=PAGE)
        r.pack(fill="x", padx=22, pady=(0, 12))
        self.button(r, "Run the test", self.do_hat, go=True)
        self.button(r, "Look again for the drive", self.look_again)
        self.verdict = tk.Frame(self.body, bg=PAGE)
        self.verdict.pack(fill="x", padx=22)
        c = self.card()
        self.text(c, "Swap tests", "h2")
        self.text(c, "Turn the Pi off before you unplug anything. Answer what you've tried and the answer above updates.", fg=MUTE)
        for key, q, opts in self.QUESTIONS:
            self.text(c, q, "bold", pady=(12, 2))
            row = tk.Frame(c, bg=CARD)
            row.pack(fill="x")
            var = tk.StringVar(value=self.hat_q.get(key, ""))
            for val, label in opts:
                ttk.Radiobutton(row, text=label, value=val, variable=var,
                                command=lambda k=key, v=var: (self.hat_q.__setitem__(k, v.get()), self.hat_verdict())).pack(side="left", padx=(0, 14))
        f = tk.Frame(self.body, bg=PAGE)
        f.pack(fill="x", padx=22, pady=(6, 8))
        self.text(f, "What the test found", "h2", pad=50)
        self.box = tk.Frame(self.body, bg=PAGE)
        self.box.pack(fill="x", padx=22)
        if self.ready:
            self.do_hat()

    def do_hat(self):
        box = self.box
        for w in box.winfo_children():
            w.destroy()
        self.text(box, "Testing…", fg=MUTE, pad=50)
        def done(r):
            self.hat_auto = r["auto"]
            if box.winfo_exists():
                self.findings(box, r["steps"])
                self.hat_verdict()
        self.ask("hat_test", {}, done)

    def hat_verdict(self):
        box = self.verdict
        def done(v):
            if box.winfo_exists():
                self.findings(box, [v])
        if self.hat_auto:
            self.ask("hat_verdict", {"auto": self.hat_auto, "answers": self.hat_q}, done)

    def look_again(self):
        def done(r):
            msg = "Found it. It's in the Drive list at the top." if r["found"] > r["before"] else \
                  "Still nothing. A drive that wasn't there when the Pi started usually needs a restart, or the fix the test suggests."
            messagebox.showinfo("Look again", msg)
            self.refresh(lambda: self.page == "hat" and self.do_hat())
        self.ask("rescan", {}, done)

    # boot
    def page_boot(self):
        self.title_block("Won't start up", "Checks whether this drive has everything a Pi needs to start from it.")
        if not self.need_drive():
            return
        r = tk.Frame(self.body, bg=PAGE)
        r.pack(fill="x", padx=22, pady=(0, 12))
        self.button(r, "Check start-up", self.check_boot, go=True, job=True)
        self.box = tk.Frame(self.body, bg=PAGE)
        self.box.pack(fill="x", padx=22)
        c = self.card()
        self.text(c, "Which drive should the Pi try first?", "bold")
        self.text(c, "This is saved on the Pi itself, not on the drive. SD first is handy while you're fixing things: put a rescue SD card in and "
                     "the Pi uses it.", fg=MUTE)
        rr = self.row(c)
        self.button(rr, "SD card first, then NVMe", lambda: self.set_order("sd"), job=True)
        self.button(rr, "NVMe first, then SD card", lambda: self.set_order("nvme"), job=True)

    def check_boot(self):
        if self.page != "boot":
            return
        box = self.box
        self.keep = True
        self.run_job("Checking start-up", "boot_check", {"device": self.disk["path"]},
                     lambda r: box.winfo_exists() and self.findings(box, r["findings"]))

    def set_order(self, o):
        name = {"sd": "SD card first, then NVMe", "nvme": "NVMe first, then SD card"}[o]
        if messagebox.askyesno("Change the start-up order?", f"New order: {name}, then USB.\n\nThis updates the Pi's built-in settings. "
                               "Don't unplug the Pi until it has restarted."):
            self.ask("set_boot_order", {"order": o}, lambda r: messagebox.showinfo("Almost done", "Restart the Pi to finish. Leave it plugged in while it does."))

    # shared pickers
    def part_picker(self, parent, whole=False):
        ps = [p for p in self.disk["parts"] if p["fstype"] != "swap"]
        opts = [(p["path"], f"{p['label'] or p['name']}  ·  {human(p['size'])}  ·  " +
                 ("damaged " if p["damaged"] else "") + (p["fstype"] or "unreadable")) for p in ps]
        best = max(range(len(ps)), key=lambda i: (bool(ps[i]["fstype"]), ps[i]["size"])) if ps else 0
        if whole:
            opts.append((self.disk["path"], "The whole drive"))
        r = self.row(parent)
        tk.Label(r, text="Partition", bg=CARD, font=self.f["bold"], width=10, anchor="w").pack(side="left")
        cb = ttk.Combobox(r, state="readonly", values=[o[1] for o in opts])
        cb.pack(side="left", fill="x", expand=True)
        if opts:
            cb.current(best)
        cb.get_path = lambda: opts[cb.current()][0] if opts and cb.current() >= 0 else ""
        return cb

    def dest_picker(self, parent):
        mine = {p["path"] for p in self.disk["parts"]} | {self.disk["path"]}
        pl = sorted((p for p in self.data["places"] if p["source"] not in mine), key=lambda p: p["name"] == "Home folder")
        opts = [(p["path"], f"{p['name']}  ·  {human(p['free'])} free") for p in pl]
        r = self.row(parent)
        tk.Label(r, text="Save to", bg=CARD, font=self.f["bold"], width=10, anchor="w").pack(side="left")
        cb = ttk.Combobox(r, state="readonly", values=[o[1] for o in opts])
        def browse():
            p = filedialog.askdirectory(title="Where should the rescued files go?")
            if p:
                try:
                    free = human(shutil.disk_usage(p).free) + " free"
                except OSError:
                    free = ""
                opts.append((p, f"{p}  ·  {free}"))
                cb.configure(values=[o[1] for o in opts])
                cb.current(len(opts) - 1)
        self.button(r, "Other folder…", browse, side="right", padx=(8, 0))
        cb.pack(side="left", fill="x", expand=True)
        if opts:
            cb.current(0)
        cb.get_path = lambda: opts[cb.current()][0] if cb.current() >= 0 else ""
        return cb

    def result(self, level, title, detail, folder=None, extra=None):
        if not (self.box and self.box.winfo_exists()):      # they moved to another page while it ran
            return messagebox.showinfo("NVMe Rescue", f"{title}\n\n{detail}")
        c = self.card(self.box, LEVELS[level][0], padx=0)
        self.text(c, title, "bold", pad=110)
        self.text(c, detail, pad=110)
        r = self.row(c)
        if folder:
            self.button(r, "Open the folder", lambda: subprocess.Popen(["xdg-open", folder], start_new_session=True), go=True)
        if extra:
            self.button(r, *extra)
        self.update_idletasks()
        self.canvas.yview_moveto(1)

    # files
    def page_files(self):
        self.title_block("Copy files off", "Opens the drive for reading only. Tick folders or files, then copy them somewhere safe.")
        if not self.need_drive():
            return
        c = self.card()
        self.part = self.part_picker(c)
        self.button(self.row(c), "Open", self.open_part, go=True, job=True)
        self.listing = tk.Frame(self.body, bg=PAGE)
        self.listing.pack(fill="x")
        self.box = tk.Frame(self.body, bg=PAGE)
        self.box.pack(fill="x", padx=22)

    def open_part(self):
        dev = self.part.get_path()
        frame = self.listing
        def done(r):
            if not frame.winfo_exists():
                return
            self.keep, self.root, self.rel, self.ticks, self.dev = True, r["root"], "", set(), dev
            for w in frame.winfo_children():
                w.destroy()
            c = self.card(frame)
            top = self.row(c, pady=(0, 8))
            self.button(top, "Up", lambda: self.enter(os.path.dirname(self.rel)))
            self.where = tk.Label(top, bg=CARD, fg=MUTE, font=self.f["body"], anchor="w")
            self.where.pack(side="left", fill="x", expand=True)
            mid = tk.Frame(c, bg=CARD)
            mid.pack(fill="x")
            t = self.tree = ttk.Treeview(mid, columns=("size", "date"), height=8, selectmode="browse")
            sb = ttk.Scrollbar(mid, command=t.yview)
            t.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            t.pack(side="left", fill="x", expand=True)
            for col, name, w, an in (("#0", "Name (tap the box to pick, double-click a folder to open)", 300, "w"), ("size", "Size", 90, "e"), ("date", "Changed", 120, "w")):
                t.heading(col, text=name, anchor=an)
                t.column(col, width=w, anchor=an, stretch=col == "#0")
            t.tag_configure("dir", font=self.f["bold"])
            t.bind("<Button-1>", self.tree_click)
            t.bind("<Double-1>", self.tree_open)
            t.bind("<Return>", self.tree_open)
            t.bind("<space>", lambda e: t.focus() and self.toggle(t.focus()))
            self.dest = self.dest_picker(c)
            r2 = self.row(c)
            self.copy_btn = self.button(r2, "Copy", self.copy, go=True, job=True)
            self.count = tk.Label(r2, bg=CARD, fg=MUTE, font=self.f["body"])
            self.count.pack(side="left", padx=6)
            self.enter("home", fallback="")
        self.ask("open_volume", {"device": dev}, done)

    def enter(self, rel, fallback=None):
        def done(r):
            if not self.tree.winfo_exists():
                return
            self.rel = rel
            self.where.configure(text="Drive / " + rel.replace("/", " / ") if rel else "Drive")
            self.tree.delete(*self.tree.get_children())
            self.rows = {}
            for x in r["rows"]:
                i = self.tree.insert("", "end", values=("" if x["dir"] else human(x["size"]), time.strftime("%Y-%m-%d", time.localtime(x["mtime"]))),
                                     tags=("dir",) if x["dir"] else ())
                self.rows[i] = x
                self.draw(i)
            if r["bad"] or r["more"]:
                self.where.configure(text=self.where["text"] + f"   ({r['bad']} unreadable)" * bool(r["bad"]) + f"   (first 5,000 shown)" * bool(r["more"]))
            self.draw_count()
        self.ask("list_dir", {"root": self.root, "rel": rel}, done,
                 error=(lambda t: self.enter(fallback)) if fallback is not None else self.oops)

    def relof(self, i):
        return os.path.join(self.rel, self.rows[i]["name"])

    def draw(self, i):
        x, rel = self.rows[i], self.relof(i)
        on = rel in self.ticks or any(rel.startswith(t + "/") for t in self.ticks)
        self.tree.item(i, text=("☑  " if on else "☐  ") + x["name"] + ("/" if x["dir"] else ""))

    def draw_count(self):
        n = len(self.ticks)
        self.count.configure(text="Nothing ticked yet" if not n else f"{n} thing{'s' * (n > 1)} ticked")

    def toggle(self, i):
        rel = self.relof(i)
        if any(rel.startswith(t + "/") for t in self.ticks):
            return                                   # its folder is ticked, so it's already included
        if rel in self.ticks:
            self.ticks.discard(rel)
        elif self.rows[i]["raw"] is not None:
            self.ticks = {t for t in self.ticks if not t.startswith(rel + "/")} | {rel}
        self.draw(i)
        self.draw_count()

    def tree_click(self, e):
        i = self.tree.identify_row(e.y)
        if i and self.tree.identify_column(e.x) == "#0" and e.x < 48:
            self.toggle(i)
            return "break"

    def tree_open(self, e):
        i = self.tree.focus()
        if getattr(e, "x", 99) < 48 and e.type == tk.EventType.ButtonPress:
            return "break"
        if i and self.rows[i]["dir"]:
            self.enter(self.relof(i))
        elif i:
            self.toggle(i)
        return "break"

    def copy(self):
        if not self.ticks:
            return self.oops("Tick at least one folder or file first.")
        def done(r):
            s = r["skipped"]
            self.result("warn" if s else "good", "Copied, with some files missing" if s else "All copied",
                        f"{human(r['bytes'])} saved in {r['folder']}" + (f"\n{s} files couldn't be read. They're listed in could-not-copy.txt." if s else ""), r["folder"])
        self.run_job("Copying files", "copy_files", {"device": self.dev, "root": self.root, "items": sorted(self.ticks), "dest": self.dest.get_path()}, done)

    # deleted
    def page_deleted(self):
        self.title_block("Find deleted files", "Searches the drive for files that were deleted or lost. Original names and folders are gone, so they come back sorted by type.")
        if not self.need_drive():
            return
        self.system_note("Every minute it runs can overwrite what you're looking for. Shut down, start from an SD card, and run NVMe Rescue from there.")
        if self.disk["nvme"] and not self.disk["system"]:
            c = self.card(color=LEVELS["warn"][0])
            self.text(c, "Worth a try, but no promises", "bold", pad=110)
            self.text(c, "NVMe drives permanently clear the space of deleted files, often within a week. The sooner you search, the better the odds.", pad=110)
        c = self.card()
        self.part = self.part_picker(c, whole=True)
        r = self.row(c)
        tk.Label(r, text="Look for", bg=CARD, font=self.f["bold"], width=10, anchor="w").pack(side="left")
        self.kinds = {}
        for k in ("photos", "videos", "music", "documents", "archives"):
            v = self.kinds[k] = tk.BooleanVar(value=k in ("photos", "videos", "documents"))
            ttk.Checkbutton(r, text={"archives": "Zip files"}.get(k, k.capitalize()), variable=v).pack(side="left", padx=(0, 8))
        self.every = tk.BooleanVar()
        ttk.Checkbutton(self.row(c), text="Also search space that's still in use (use this if the drive won't open)", variable=self.every).pack(side="left")
        self.dest = self.dest_picker(c)
        self.button(self.row(c), "Search", self.undelete, go=True, job=True)
        self.box = tk.Frame(self.body, bg=PAGE)
        self.box.pack(fill="x", padx=22)

    def undelete(self):
        dev, box = self.part.get_path(), self.box
        def done(r):
            what = ", ".join(f"{n:,} {k.lower()}" for k, n in sorted(r["counts"].items(), key=lambda x: -x[1]))
            why = " Stopped early because the save folder filled up." if r["full"] else " You stopped it early." if r["stopped"] else ""
            if r["total"]:
                self.result("good", f"Found {r['total']:,} files", f"{what}.{why}\nSaved in {r['folder']}", r["folder"])
            else:
                self.result("warn", "Nothing found", "The drive has probably cleared that space already." + why if not why else "Nothing found yet." + why)
        self.keep = True
        self.run_job("Searching", "undelete", {"device": dev, "dest": self.dest.get_path(), "kinds": [k for k, v in self.kinds.items() if v.get()],
                                               "everything": self.every.get() or dev == self.disk["path"]}, done)

    # copy
    def page_copy(self):
        self.title_block("Make a rescue copy", "Copies the entire drive into one file. It grabs the healthy parts first, then retries the bad spots. Do this first if a drive is failing.")
        if self.disk and not self.disk["image"]:
            self.system_note("It can't be copied while it's in use. Start the Pi from an SD card first.")
            c = self.card()
            self.text(c, f"{self.drive_name(self.disk)}", "bold")
            self.text(c, f"You need a place with about {human(self.disk['size'])} free, usually a bigger USB drive formatted as exFAT or ext4. "
                         "You can stop any time. Pick the same folder later and it carries on.", fg=MUTE)
            self.dest = self.dest_picker(c)
            self.button(self.row(c), "Start copying", self.image, go=True, job=True)
        elif self.disk:
            c = self.card(color=LEVELS["good"][0])
            self.text(c, "You're looking at a rescue copy", "bold", pad=110)
            self.text(c, "Copy files off and Find deleted files work on it just like the real drive.", pad=110)
            r = self.row(c)
            self.button(r, "Copy files off", lambda: self.show("files"), go=True)
            self.button(r, "Close this copy", lambda: self.ask("detach_image", {"device": self.disk["path"]}, lambda _r: self.refresh()), job=True)
        else:
            self.need_drive()
        c = self.card()
        self.text(c, "Already have a rescue copy?", "bold")
        self.text(c, "Open it here and it shows up in the drive list at the top.", fg=MUTE)
        self.button(self.row(c), "Open a rescue copy…", self.open_image)
        self.box = tk.Frame(self.body, bg=PAGE)
        self.box.pack(fill="x", padx=22)

    def open_image(self, path=None):
        path = path or filedialog.askopenfilename(title="Pick a rescue copy", filetypes=[("Rescue copies", "*.img")])
        if path:
            def done(r):
                def then():
                    i = next((i for i, d in enumerate(self.data["disks"]) if d["path"] == r["device"]), None)
                    if i is not None:
                        self.pick.current(i)
                        self.page = "files"
                        self.choose(i)
                self.refresh(then)
            self.ask("attach_image", {"path": path}, done)

    def image(self, tight=False):
        box, dest = self.box, self.dest.get_path()
        def done(r):
            if r.get("tight"):
                if messagebox.askyesno("Might not fit", f"The drive is {human(r['need'])} and that folder has {human(r['free'])} free.\n\n"
                                       "Empty space is skipped when it can be, so it may still fit if the drive isn't full. "
                                       "If it fills up it stops, and you can carry on later. Try anyway?", default="no"):
                    self.after(50, lambda: self.image_go(dest, box, done, True))
                return
            miss = r["missing"]
            self.result("warn" if miss else "good", f"Copied all but {human(miss)}" if miss else "Perfect copy",
                        ("Run it again to retry the bad spots. " if miss else "Every part of the drive was read. ") + f"Saved as {r['image']}",
                        os.path.dirname(r["image"]), ("Open this copy", lambda: self.open_image(r["image"])))
        self.image_go(dest, box, done, tight)

    def image_go(self, dest, box, done, tight):
        self.keep = True
        self.run_job("Rescue copy", "make_image", {"device": self.disk["path"], "dest": dest, "allow_tight": tight}, done)

    # repair
    def page_repair(self):
        self.title_block("Repair", "Checks the file system and fixes what it can. If the drive has read errors or the files matter, make a rescue copy first.")
        if not self.need_drive():
            return
        self.system_note("A drive can't be repaired while it's in use. Start the Pi from an SD card first.")
        c = self.card()
        self.part = self.part_picker(c)
        r = self.row(c)
        self.button(r, "Check only", lambda: self.fsck(False), go=True, job=True)
        self.button(r, "Repair…", lambda: self.fsck(True), job=True)
        self.button(r, "Undo last repair…", self.undo, job=True)
        self.box = tk.Frame(self.body, bg=PAGE)
        self.box.pack(fill="x", padx=22)
        self.logcard = tk.Frame(self.body, bg=PAGE)
        self.logcard.pack(fill="x")
        c = self.card()
        self.text(c, "A whole partition disappeared?", "bold")
        self.text(c, "TestDisk can find lost partitions and put them back. You steer it with the keyboard. Read each screen first: it changes nothing until you choose Write.", fg=MUTE)
        self.button(self.row(c), "Open TestDisk", self.testdisk, job=True)

    def fsck(self, write):
        dev, name, box = self.part.get_path(), self.part.get(), self.box
        if write and not messagebox.askyesno("Repair this partition?", f"This changes the drive:\n\n{self.drive_name(self.disk)}\n{name}\n\n"
                                             "Damaged files may be moved to a lost+found folder. "
                                             "ext4 repairs can be undone afterwards. FAT and exFAT ones can't.", default="no", icon="warning"):
            return
        for f in (box, self.logcard):
            for w in f.winfo_children():
                w.destroy()
        c = self.card(self.logcard)
        self.text(c, "Details", "bold")
        t = self.logbox(c, 8)
        def log(s):
            if t.winfo_exists():
                t.configure(state="normal"); t.insert("end", s + "\n"); t.see("end"); t.configure(state="disabled")
        def done(r):
            if write:
                self.result(*(("good", "Repaired", "The partition checks out clean now. Look in lost+found if a file is missing.") if r["clean"] else
                              ("bad", "It couldn't all be fixed", "Copy your files off, or make a rescue copy and search it for lost files.")))
            else:
                self.result(*(("good", "No damage found", "This partition is fine.") if r["clean"] else
                              ("warn", "Damage found", "Nothing was changed. Copy important files off first, then press Repair.")))
        self.keep = True
        self.run_job("Repairing" if write else "Checking", "repair" if write else "check_fs", {"device": dev}, done, log=log)

    def undo(self):
        if messagebox.askyesno("Undo the last repair?", "This puts the partition back exactly how it was before the repair. "
                               "Only do this if nothing has been saved to it since.", default="no", icon="warning"):
            self.run_job("Undoing the repair", "undo_repair", {"device": self.part.get_path()},
                         lambda r: self.result("good", "Repair undone", "The partition is back how it was."))

    def testdisk(self):
        if self.disk["system"] or self.disk["image"]:
            return self.oops("Pick a drive that the Pi isn't running from, and not a rescue copy.")
        term = next((t for t in ("lxterminal", "x-terminal-emulator", "xterm") if shutil.which(t)), None)
        if not term:
            return self.oops("No terminal app found.")
        dev = self.disk["path"]
        cmd = ["lxterminal", "-e", f"sudo testdisk {dev}"] if term == "lxterminal" else [term, "-e", "sudo", "testdisk", dev]
        subprocess.Popen(cmd, start_new_session=True, cwd=os.path.expanduser("~"))


if __name__ == "__main__":
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        sys.exit("Open NVMe Rescue from the Pi's desktop.")
    App().mainloop()
