#!/usr/bin/env python3
"""Raspberry Pi Installer Portal - pick your Pi, pick your games and apps, press one button.

  python3 portal.py                 open the portal (a window on the desktop, a text menu over SSH)
  python3 portal.py --text          the text menu
  python3 portal.py --update-all    bring everything up to date
  python3 portal.py --install a,b   install these apps
  python3 portal.py --list          every app and its id
  python3 portal.py --demo          try it on any computer; nothing is changed

Only Python's standard library is used. Runs as your normal user and uses sudo for the steps that need it.
"""
import argparse, concurrent.futures, getpass, hashlib, hmac, io, json, os, pwd, re, secrets, shlex, shutil
import socket, subprocess, sys, tarfile, tempfile, threading, time, urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
REPO = "RPi-Installer-Portal"
HOME = Path.home()
GITHUB = os.environ.get("RPI_PORTAL_GITHUB", "https://github.com")            # overrides are for testing
RAW = os.environ.get("RPI_PORTAL_RAW", "https://raw.githubusercontent.com")
MODEL_DIR = Path(os.environ.get("RPI_PORTAL_DT", "/proc/device-tree"))
BASE = HOME / ".local/share/rpi-installer"
APPS = BASE / "apps"
CONF = HOME / ".config/rpi-installer"
STATE_FILE = CONF / "state.json"
RUN_FILE = CONF / "running.json"
MENU = HOME / ".local/share/applications"
PORT = 8455
DEMO = False
BUNDLE = Path(os.environ.get("RPI_PORTAL_BUNDLE", "/usr/share/tidyos/bundle"))    # apps kept on the card (Tidy OS)
OFFLINE = os.environ.get("RPI_PORTAL_OFFLINE") == "1"                             # install only from that bundle
TIDY = Path("/usr/share/tidyos/about.json").exists()
USER = pwd.getpwuid(os.getuid()).pw_name
KEEP_EXT = (".json", ".ini", ".cfg", ".conf", ".db", ".sqlite", ".toml")      # settings you changed survive an update


# ------------------------------------------------------------------ this Pi
def read(path, default=""):
    try:
        return Path(path).read_text(errors="replace").replace("\0", "\n").strip()
    except OSError:
        return default


def board():
    model, comp = read(MODEL_DIR / "model"), read(MODEL_DIR / "compatible")
    fam = "5" if "bcm2712" in comp else "4" if "bcm2711" in comp else None
    if "Pi 500" in model: pick = "500"
    elif "Pi 400" in model: pick = "400"
    elif fam: pick = fam
    else: pick = None
    try:
        mem = round(int(re.search(r"MemTotal:\s+(\d+)", read("/proc/meminfo")).group(1)) / 1048576)
    except AttributeError:
        mem = 0
    if DEMO and not fam:
        model, fam, pick, mem = "Raspberry Pi 500 (demo)", "5", "500", 8
    return {"model": model or "Not a Raspberry Pi", "family": fam, "pick": pick, "ram": mem,
            "host": socket.gethostname(), "ip": my_ip(), "nvme": fam == "5" and Path("/dev/nvme0n1").exists(),
            "desktop": has_desktop(), "free_gb": round(shutil.disk_usage(HOME).free / 1e9, 1)}


def my_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9)); return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


def has_desktop():
    return any(any(Path(d).glob("*.desktop")) for d in ("/usr/share/wayland-sessions", "/usr/share/xsessions") if Path(d).is_dir())


def desktop_dir():
    try:
        d = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, timeout=5).stdout.strip()
        if d and Path(d) != HOME:
            return Path(d)
    except (OSError, subprocess.SubprocessError):
        pass
    return HOME / "Desktop"


def browser():
    for b in ("chromium", "chromium-browser", "google-chrome"):
        if shutil.which(b):
            return b
    return None


# ------------------------------------------------------------------ saved state
LOCK = threading.RLock()


def load_state():
    try:
        s = json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        s = {}
    s.setdefault("apps", {}); s.setdefault("profile", None); s.setdefault("removed", [])
    return s


def save_state(s):
    CONF.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=1))
    os.replace(tmp, STATE_FILE)


def catalog():
    c = json.loads((HERE / "catalog.json").read_text(encoding="utf8"))
    c["by"] = {i["id"]: i for i in c["items"]}
    c["folder"] = {k["id"]: k["folder"] for k in c["categories"]}
    return c


# ------------------------------------------------------------------ GitHub
def get(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "rpi-installer-portal"})
    for n in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code < 500 or n == 2:
                raise
        except OSError:
            if n == 2:
                raise
        time.sleep(1 + n)


def bundled():
    """{repo: commit} for the copies kept on the card."""
    try:
        return json.loads((BUNDLE / "shas.json").read_text())
    except (OSError, ValueError):
        return {}


def head_sha(owner, repo, timeout=20, local=True):
    """The newest commit, asked the way git asks, so GitHub's hourly API limit never gets in the way."""
    have = bundled().get(repo) if local else None
    if OFFLINE:
        if have: return have
        raise RuntimeError("isn't on this card. Connect to the internet and add it from the portal.")
    try:
        return newest_sha(owner, repo, timeout)
    except urllib.error.HTTPError:
        raise
    except OSError:
        if have: return have
        raise RuntimeError("can't reach GitHub. Check the internet connection.")


def newest_sha(owner, repo, timeout=20):
    d = get(f"{GITHUB}/{owner}/{repo}/info/refs?service=git-upload-pack", timeout)
    m = re.search(rb"([0-9a-f]{40}) HEAD", d)
    if not m:
        raise RuntimeError(f"GitHub gave no version for {repo}")
    return m.group(1).decode()


def safe_rel(p):
    q = PurePosixPath(p)
    if q.is_absolute() or ".." in q.parts or not q.parts:
        raise RuntimeError(f"unsafe path in download: {p}")
    return q


def fetch_files(owner, item, sha):
    """{relative path: (bytes, executable)} for one app."""
    repo = item["repo"]
    card = BUNDLE / f"{repo}.tar.gz"
    local = card.exists() and bundled().get(repo) == sha
    if item.get("files") and not local:
        return {f: (get(f"{RAW}/{owner}/{repo}/{sha}/{urllib.parse.quote(f)}"), False) for f in item["files"]}
    blob = card.read_bytes() if local else get(f"{GITHUB}/{owner}/{repo}/archive/{sha}.tar.gz", 600)
    want = set(item.get("files", ()))
    root = item["path"].rstrip("/") + "/" if item.get("path") else ""
    skip = tuple(item.get("skip", ())) + (".github/",)
    out = {}
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as t:
        for m in t:
            if not m.isfile():
                continue
            rel = m.name.split("/", 1)[-1]
            if not rel.startswith(root):
                continue
            rel = rel[len(root):]
            if rel.startswith(skip) or (want and rel not in want):
                continue
            out[str(safe_rel(rel))] = (t.extractfile(m).read(), bool(m.mode & 0o100))
    if not out:
        raise RuntimeError(f"nothing to install in {repo}")
    return out


def builtin_files(item):
    """The files of an app that comes inside the portal itself ("builtin" in catalog.json), or None."""
    d = HERE / item["builtin"] if item.get("builtin") else None
    if not d or not d.is_dir():
        return None
    return {p.relative_to(d).as_posix(): (p.read_bytes(), p.suffix == ".sh") for p in sorted(d.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts
            and not p.relative_to(d).as_posix().startswith(tuple(item.get("skip", ())) or ("\0",))} or None


def builtin_sha(item):
    """A version for it, made from what's in the files: it changes when they do. "" if it isn't built in."""
    files = builtin_files(item)
    return "in-" + sha1(b"".join(k.encode() + b"\0" + v[0] for k, v in files.items())) if files else ""


def sha1(b):
    return hashlib.sha1(b).hexdigest()


def lay_down(files, dest, old):
    """Write files into dest. Your saved work and the settings you changed stay; files we no longer ship go."""
    dest.mkdir(parents=True, exist_ok=True)
    new, kept = {}, []
    for rel, (data, ex) in files.items():
        p = dest / rel
        new[rel] = sha1(data)
        if p.is_file() and rel.lower().endswith(KEEP_EXT) and rel in old and sha1(p.read_bytes()) != old[rel]:
            kept.append(rel); continue
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".new")
        tmp.write_bytes(data)
        tmp.chmod(0o755 if ex or rel.endswith(".sh") else 0o644)
        os.replace(tmp, p)
    for rel in set(old) - set(new):
        p = dest / rel
        if p.is_file() and sha1(p.read_bytes()) == old[rel]:
            p.unlink()
    return new, kept


# ------------------------------------------------------------------ running things
class Job:
    """One install or update run. The page and the text menu both read its log."""

    def __init__(self, title):
        self.title, self.lines, self.steps = title, [], []
        self.done = False; self.reboot = False; self.stop = False; self.nvme = False
        self.notes = []

    def log(self, text):
        for ln in str(text).replace("\r", "\n").split("\n"):
            ln = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07", "", ln).rstrip()
            if ln:
                with LOCK:
                    self.lines.append(ln)
                print("  " + ln, flush=True)

    def step(self, sid, name, fn):
        self.steps.append({"id": sid, "name": name, "fn": fn, "status": "wait", "error": ""})

    def run(self):
        for s in self.steps:
            if self.stop:
                s["status"] = "skip"; continue
            s["status"] = "run"
            self.log(f"==> {s['name']}")
            try:
                if DEMO:
                    self.log("   (demo: nothing is changed)"); time.sleep(0.35); r = None
                else:
                    r = s["fn"](self)
                s["status"] = "same" if r == "same" else "ok"
            except Exception as e:                                    # one app failing never stops the rest
                s["status"], s["error"] = "fail", str(e) or type(e).__name__
                self.log(f"   ! {s['error']}")
        bad = [s["name"] for s in self.steps if s["status"] == "fail"]
        self.log("Finished." if not bad else "Finished, but these didn't work: " + ", ".join(bad))
        self.done = True

    def view(self, since=0):
        with LOCK:
            return {"title": self.title, "done": self.done, "reboot": self.reboot, "nvme": self.nvme, "notes": self.notes,
                    "steps": [{k: s[k] for k in ("id", "name", "status", "error")} for s in self.steps],
                    "lines": self.lines[since:], "next": len(self.lines)}


def sh(job, cmd, root=False, cwd=None, env=None, stdin=None, check=True, done=None):
    cmd = [str(c) for c in cmd]
    e = {"DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_MODE": "a", "PYTHONUNBUFFERED": "1", **(env or {})}
    if OFFLINE:
        e.update(PIP_NO_INDEX="1", PIP_FIND_LINKS="/usr/share/tidyos/wheels", npm_config_offline="true",
                 npm_config_cache=str(HOME / ".npm"), npm_config_audit="false", npm_config_fund="false")
    if root and os.getuid() != 0:
        cmd = ["sudo", "-n", "env", *[f"{k}={v}" for k, v in e.items()], *cmd]
    p = subprocess.Popen(cmd, cwd=cwd, env={**os.environ, **e}, text=True, errors="replace", bufsize=1,
                         stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if stdin is not None:
        p.stdin.write(stdin); p.stdin.close()
    tail = []
    for ln in p.stdout:
        job.log("   " + ln.rstrip("\n")); tail = (tail + [ln.strip()] if ln.strip() else tail)[-4:]
    rc = p.wait()
    if done and any(done in t for t in tail):       # it finished, whatever its last line returned
        return 0
    if check and rc:
        if "password is required" in " ".join(tail):
            raise RuntimeError("needs your password. Close the portal, open it again and type it when asked.")
        raise RuntimeError(f"stopped with error {rc}" + (f": {' / '.join(tail[-2:])}" if tail else ""))
    return rc


def apt(job, *pk):
    sh(job, ["apt-get", "-o", "DPkg::Lock::Timeout=600", "install", "-y", *pk], root=True)


def install_chromium(job):
    try: apt(job, "chromium")
    except RuntimeError: apt(job, "chromium-browser")          # its name on older Raspberry Pi OS


def have_pkg(p):
    r = subprocess.run(["dpkg-query", "-W", "-f=${Status}", p], capture_output=True, text=True)
    return "install ok installed" in r.stdout


def sudo_ready(ask=True):
    if os.getuid() == 0 or DEMO:
        return True
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode == 0:
        return True
    if not ask or not sys.stdin.isatty():
        return False
    print("\n  Type the password you use to log in to this Pi, then press Enter."
          "\n  Nothing shows while you type. That's normal.\n")
    return subprocess.run(["sudo", "-v"]).returncode == 0


def keep_sudo():
    def loop():
        while True:
            time.sleep(50)
            subprocess.run(["sudo", "-n", "-v"], capture_output=True)
    threading.Thread(target=loop, daemon=True).start()


# ------------------------------------------------------------------ icons and folders
def dq(s):
    """Quote one argument for a .desktop Exec line."""
    return '"' + re.sub(r'(["`$\\])', r'\\\1', str(s)).replace("%", "%%") + '"'


def entry(name, comment, exec_, icon, terminal=False, cats="Utility;"):
    return (f"[Desktop Entry]\nType=Application\nName={name}\nComment={comment}\nExec={exec_}\nIcon={icon}\n"
            f"Terminal={'true' if terminal else 'false'}\nCategories={cats}\n")


def write_launcher(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf8"); path.chmod(0o755)
    subprocess.run(["gio", "set", str(path), "metadata::trusted", "true"], capture_output=True) if shutil.which("gio") else None


def icon_of(iid):
    p = HERE / "icons" / f"{iid}.png"
    return str(p) if p.exists() else "applications-other"


def fname(name):
    return re.sub(r'[/\\:*?"<>|]', "", name).strip()


def folder_of(cat, item):
    return desktop_dir() / cat["folder"][item["cat"]]


MENU_CAT = {"games": "Game;", "office": "Office;", "tools": "System;Utility;", "server": "Network;", "maker": "Development;"}


def add_icons(cat, item, before=()):
    """Put the app's icon in its Desktop folder (Games, Apps, ...) instead of loose on the Desktop."""
    desk, out = desktop_dir(), []
    target = folder_of(cat, item) / f"{fname(item['name'])}.desktop"
    show = desk.is_dir() or has_desktop()
    if item["kind"] == "script":
        fresh = [p for p in desk.glob("*.desktop") if p.name not in before] if desk.is_dir() else []
        names = item.get("desktop", [])
        fresh += [desk / n for n in names + item.get("extra_desktop", []) if (desk / n).is_file() and desk / n not in fresh]
        main = next((p for p in fresh if p.name in names), None) or (fresh[0] if fresh else None)
        src = main or next((d / n for n in names for d in (MENU, Path("/usr/share/applications")) if (d / n).is_file()), None)
        if show and src:
            write_launcher(target, src.read_text(encoding="utf8", errors="replace")); out.append(target)
            for p in fresh:
                if p != main:
                    q = target.with_name(p.name); write_launcher(q, p.read_text(encoding="utf8", errors="replace")); out.append(q)
                p.unlink(missing_ok=True)
            return [str(p) for p in out]
        if src:
            return []
    text = entry(item["name"], item["blurb"], f"python3 {dq(HERE / 'portal.py')} --open {item['id']}",
                 icon_of(item["id"]), item.get("terminal", False), MENU_CAT.get(item["cat"], "Utility;"))
    if show:
        write_launcher(target, text); out.append(target)
    m = MENU / f"rpi-installer-{item['id']}.desktop"
    write_launcher(m, text); out.append(m)
    return [str(p) for p in out]


def portal_icons():
    start = dq(HERE / "start.sh")
    ico = HERE / "web/icon.png"
    a = entry("Pi Installer Portal", "Add games and apps to this Pi", f"bash {start}", ico, True, "X-Tidy;System;")
    b = entry("Update All", "Bring the Pi, every game and every app up to date", f"bash {start} --update-all", HERE / "web/update.png", True, "X-Tidy;System;")
    write_launcher(MENU / "rpi-installer.desktop", a); write_launcher(MENU / "rpi-installer-update.desktop", b)
    if desktop_dir().is_dir() or has_desktop():
        write_launcher(desktop_dir() / "Pi Installer Portal.desktop", a)
        write_launcher(desktop_dir() / "Update All.desktop", b)


def quick_open():
    """One double-click opens an icon, without the file manager's 'Execute?' question."""
    for prof in {HOME / ".config/libfm/libfm.conf"}:
        txt = read(prof)
        if re.search(r"^quick_exec=", txt, re.M):
            txt = re.sub(r"^quick_exec=.*$", "quick_exec=1", txt, flags=re.M)
        elif "[config]" in txt:
            txt = txt.replace("[config]", "[config]\nquick_exec=1", 1)
        else:
            txt = "[config]\nquick_exec=1\n" + txt
        prof.parent.mkdir(parents=True, exist_ok=True)
        prof.write_text(txt.rstrip() + "\n")


# ------------------------------------------------------------------ installing one app
def app_dir(item):
    w = item.get("inplace", "@")
    return APPS / item["id"] if w == "@" else Path(w).expanduser()


def prepare_answers(job, item, d, ans):
    """Some installers ask a question in a terminal. Give them the answer from the page instead."""
    if item["id"] == "poddeck" and not (HOME / ".config/poddeck/password").exists():
        c = HOME / ".config/poddeck"; c.mkdir(parents=True, exist_ok=True); c.chmod(0o700)
        fd = os.open(c / "password", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(need_pw(ans))
    elif item["id"] == "piportal" and "pbkdf2" not in read(HOME / ".config/piportal/config.json"):
        pw = need_pw(ans)
        apt(job, "python3-aiohttp")
        code = ("import sys,runpy;p=sys.stdin.readline().rstrip('\\n');f=sys.argv[1];"
                "sys.argv=[f,'--set-password','--password',p];runpy.run_path(f,run_name='__main__')")
        sh(job, ["python3", "-c", code, d / "server.py"], stdin=pw + "\n")
    elif item["id"] == "pimesh" and not Path("/etc/pimesh.json").exists():
        cfg = {"mesh_name": ans.get("mesh_name") or "home-mesh", "secret": ans.get("mesh_key") or "", "node_name": "",
               "peers": [], "mesh_port": 47474, "web_port": 8470}
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            json.dump(cfg, f, indent=2)
        sh(job, ["install", "-m", "600", "-o", "root", f.name, "/etc/pimesh.json"], root=True)
        os.unlink(f.name)


def need_pw(ans):
    pw = ans.get("password") or ""
    if len(pw) < 4 or "\n" in pw:
        raise RuntimeError("needs a password of at least 4 characters")
    return pw


def install_shelf(job, d):
    if not shutil.which("node") or not shutil.which("npm"):
        apt(job, "nodejs", "npm")
    # The Shelf's own installer waits for its setup page to be filled in. Press its button from here.
    with tempfile.TemporaryDirectory() as fake:
        (Path(fake) / "xdg-open").write_text("#!/bin/sh\nexit 0\n"); (Path(fake) / "xdg-open").chmod(0o755)
        p = subprocess.Popen(["node", str(d / "installer/install.js")], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, stdin=subprocess.DEVNULL,
                             env={**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", **({"npm_config_offline": "true"} if OFFLINE else {})})
        url, box = [], threading.Event()

        def pump():
            for ln in p.stdout:
                job.log("   " + ln.rstrip())
                m = re.search(r"http://localhost:\d+", ln)
                if m and not url:
                    url.append(m.group(0)); box.set()
            box.set()
        threading.Thread(target=pump, daemon=True).start()
        try:
            box.wait(60)
            if not url:
                raise RuntimeError("The Shelf's installer didn't start")
            req = urllib.request.Request(url[0].replace("localhost", "127.0.0.1") + "/do-install", data=b'{"autostart": true}', method="POST")
            r = json.loads(urllib.request.urlopen(req, timeout=1800).read())
        finally:
            try: p.wait(10)
            except subprocess.TimeoutExpired: p.kill()
    if not r.get("ok") or r.get("reason") not in (None, ""):
        raise RuntimeError("The Shelf was copied but didn't start: " + str(r.get("detail") or r.get("reason") or r.get("error"))[-200:])


def set_service(job, item, d):
    unit = f"rpi-app-{item['id']}.service"
    text = (f"[Unit]\nDescription={item['name']} (Pi Installer Portal)\nAfter=network-online.target\nWants=network-online.target\n\n"
            f"[Service]\nUser={USER}\nWorkingDirectory={d}\nEnvironment=PYTHONUNBUFFERED=1\nExecStart=/usr/bin/env {item['service']}\n"
            "Restart=on-failure\nRestartSec=5\n\n[Install]\nWantedBy=multi-user.target\n")
    sh(job, ["tee", f"/etc/systemd/system/{unit}"], root=True, stdin=text)
    sh(job, ["systemctl", "daemon-reload"], root=True)
    sh(job, ["systemctl", "enable", unit], root=True)
    sh(job, ["systemctl", "restart", unit], root=True)


def install_app(job, cat, item, ans, only_if_new=False, sha=None):
    iid, st = item["id"], load_state()
    old = st["apps"].get(iid, {})
    if item["kind"] == "link":
        rec = {"sha": "", "icons": add_icons(cat, item)}
    else:
        owner = item.get("owner") or cat["owner"]
        inside = builtin_sha(item)
        sha = inside or sha or head_sha(owner, item["repo"])
        if only_if_new and old.get("sha") == sha:
            job.log("   Already the newest version"); return "same"
        d, keep = app_dir(item), item.get("inplace") or item["kind"] in ("html", "run")
        if item.get("update") and old and (d / item["update"]).exists():
            sh(job, ["bash", item["update"]], cwd=d)
            rec = {**old, "sha": sha}
        else:
            job.log("   Comes with the portal" if inside else "   Copying from this card" if OFFLINE else f"   Downloading from github.com/{owner}/{item['repo']}")
            files = builtin_files(item) if inside else fetch_files(owner, item, sha)
            missing = [p for p in item.get("apt", []) if not have_pkg(p)]
            if missing:
                apt(job, *missing)
            desk = desktop_dir()
            before = {p.name for p in desk.glob("*.desktop")} if desk.is_dir() else set()
            work = d if keep else Path(tempfile.mkdtemp(prefix=f"rpi-{iid}-"))
            try:
                man, kept = lay_down(files, work, old.get("files", {}) if keep else {})
                if kept:
                    job.log("   Kept your settings: " + ", ".join(kept))
                if item["kind"] == "shelf":
                    install_shelf(job, work)
                elif item["kind"] == "script":
                    prepare_answers(job, item, work, ans)
                    sp = work / item["script"]
                    sh(job, ["bash", sp, *[a.replace("{dir}", str(work)) for a in item.get("args", [])]], root=item.get("root", False), cwd=sp.parent, env=item.get("env"), done=item.get("done"))
            finally:
                if not keep:
                    shutil.rmtree(work, ignore_errors=True)
            rec = {"sha": sha, "files": man if keep else {}, "icons": add_icons(cat, item, before),
                   "service": bool(item.get("service") and (ans.get("autostart") or old.get("service")))}
            if rec["service"]:
                set_service(job, item, d)
        if item.get("reboot"):
            job.reboot = True
    with LOCK:
        st = load_state()
        st["apps"][iid] = {**rec, "at": int(time.time())}
        st["removed"] = [x for x in st["removed"] if x != iid]
        save_state(st)


def remove_app(job, cat, iid):
    item, st = cat["by"].get(iid), load_state()
    rec = st["apps"].get(iid)
    if not item or not rec:
        raise RuntimeError("that isn't installed")
    if item["kind"] in ("script", "shelf"):
        raise RuntimeError("this one has its own uninstaller; see its page on GitHub")
    if rec.get("service"):
        unit = f"rpi-app-{iid}.service"
        sh(job, ["systemctl", "disable", "--now", unit], root=True, check=False)
        sh(job, ["rm", "-f", f"/etc/systemd/system/{unit}"], root=True)
    for p in rec.get("icons", []):
        Path(p).unlink(missing_ok=True)
    if item["kind"] != "link":
        d = app_dir(item)
        if item.get("uninstall") and d.is_dir():                  # a game it downloaded by itself, outside its own folder
            sh(job, shlex.split(item["uninstall"]), cwd=d)
        for rel, h in rec.get("files", {}).items():               # only what we put there, so saved work stays
            p = d / rel
            if p.is_file() and sha1(p.read_bytes()) == h:
                p.unlink()
        for q in sorted((x for x in d.rglob("*") if x.is_dir()), reverse=True) + [d]:
            try: q.rmdir()
            except OSError: pass
        if d.exists():
            job.log(f"   Your own files were left in {d}")
    with LOCK:
        st = load_state(); st["apps"].pop(iid, None)
        if item.get("auto"):                                      # Update All doesn't bring back what you removed
            st["removed"] = [*[x for x in st["removed"] if x != iid], iid]
        save_state(st)


# ------------------------------------------------------------------ task manager and overclock
def tm_name(fam):
    return "rpi500" if fam == "5" else "rpi400"


def tm_version(fam):
    return read(f"/opt/{tm_name(fam)}-taskmgr/VERSION")


def install_tm(job, cat, fam, ai, server, only_if_new=False):
    n, repo = tm_name(fam), "Pi-Task-Manager-HotSpot"
    sha = head_sha(cat["owner"], repo)
    if only_if_new:
        newest = get(f"{RAW}/{cat['owner']}/{repo}/{sha}/{n}-taskmgr/VERSION").decode().strip()
        if newest == tm_version(fam):
            job.log("   Already the newest version"); return "same"
    files = fetch_files(cat["owner"], {"repo": repo, "path": f"{n}-taskmgr"}, sha)
    with tempfile.TemporaryDirectory(prefix="rpi-tm-") as t:
        lay_down(files, Path(t), {})
        env = {} if ai else {"SKIP_AI": "1"}
        if server or only_if_new:
            env["SKIP_AUTOLOGIN"] = "1"
        sh(job, ["bash", Path(t) / "install.sh"], root=True, cwd=t, env=env)
    add_tm_icon(cat, fam)
    job.reboot = True


def add_tm_icon(cat, fam):
    src = Path(f"/usr/share/applications/{tm_name(fam)}-taskmgr.desktop")
    if src.exists() and (desktop_dir().is_dir() or has_desktop()):
        txt = re.sub(r"^Icon=.*$", f"Icon={HERE / 'web/taskmgr.png'}", src.read_text(), flags=re.M)
        write_launcher(desktop_dir() / "Pi Tools" / "Task Manager.desktop", txt)


def set_speed(job, fam, cpu, gpu, full):
    h = f"/usr/local/bin/{tm_name(fam)}-helper"
    if not Path(h).exists():
        raise RuntimeError("the speed settings need the Task Manager, and it isn't installed")
    if board()["family"] != fam:
        raise RuntimeError("these speeds are for a different Pi, so nothing was changed")
    if cpu is not None:
        sh(job, [h, "oc", {0: "stock"}.get(cpu, str(cpu))], root=True)
    if gpu is not None:
        sh(job, [h, "gpu-boost", {0: "off"}.get(gpu, str(gpu))], root=True)
    if full:
        sh(job, [h, "gov-keep", "on"], root=True)
    job.reboot = True


# ------------------------------------------------------------------ Pi settings
def rc(job, *a):
    if not shutil.which("raspi-config"):
        raise RuntimeError("raspi-config isn't on this system")
    sh(job, ["raspi-config", "nonint", *a], root=True)


def auto_security(job):
    apt(job, "unattended-upgrades")
    sh(job, ["tee", "/etc/apt/apt.conf.d/20auto-upgrades"], root=True,
       stdin='APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n')


def os_update(job):
    sh(job, ["apt-get", "-o", "DPkg::Lock::Timeout=600", "update"], root=True)
    sh(job, ["apt-get", "-o", "DPkg::Lock::Timeout=600", "-y", "-o", "Dpkg::Options::=--force-confdef",
             "-o", "Dpkg::Options::=--force-confold", "full-upgrade"], root=True)
    if Path("/var/run/reboot-required").exists():
        job.reboot = True


SETTINGS = {"ssh": ("Turn on SSH", lambda j: rc(j, "do_ssh", "0")),
            "vnc": ("Turn on VNC", lambda j: rc(j, "do_vnc", "0")),
            "security": ("Automatic security updates", auto_security),
            "quick": ("Open icons with one double-click", lambda j: quick_open()),
            "console": ("Start without the desktop", lambda j: (rc(j, "do_boot_behaviour", "B1"), setattr(j, "reboot", True))[0])}


def plan_job(cat, plan):
    """Turn the choices from the page (or text menu) into a list of steps."""
    b = board(); fam = b["family"]
    ids = [i for i in dict.fromkeys(plan.get("apps", [])) if i in cat["by"]]
    if fam:
        ids = [i for i in ids if cat["by"][i]["fit"][fam]]
    server = plan.get("profile") == "server"
    ans = {k: str(v) for k, v in (plan.get("answers") or {}).items() if isinstance(v, str)}
    ans["autostart"] = bool(plan.get("autostart"))
    tm = plan.get("taskmgr") or {}
    stage = lambda v: v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 3 else None
    cpu, gpu = stage(tm.get("cpu")), stage(tm.get("gpu"))
    items = [cat["by"][i] for i in ids]
    job = Job("Setting up your Pi")
    opts = [o for o in SETTINGS if o in (plan.get("settings") or [])]

    def remember(j):
        with LOCK:
            st = load_state(); st["profile"] = "server" if server else "workstation"; save_state(st)
    if OFFLINE:
        pass
    elif "osupdate" in (plan.get("settings") or []):
        job.step("os", "Update Raspberry Pi OS", os_update)
    else:
        job.step("os", "Refresh the package list", lambda j: sh(j, ["apt-get", "-o", "DPkg::Lock::Timeout=600", "update"], root=True))
    if any(i["kind"] in ("html", "link") for i in items) and not browser() and b["desktop"]:
        job.step("browser", "Install the Chromium browser", install_chromium)
    if tm.get("install") and fam:
        job.step("tm", "RPi Task Manager", lambda j: install_tm(j, cat, fam, bool(tm.get("ai")), server))
    for o in opts:
        job.step("set-" + o, *SETTINGS[o])
    for it in items:
        job.step(it["id"], it["name"], lambda j, it=it: install_app(j, cat, it, ans))
    job.step("icons", "Desktop folders and icons", lambda j: (portal_icons(), remember(j))[1])
    if fam and (tm.get("install") or tm_version(fam)) and (cpu is not None or gpu is not None or tm.get("full")):
        job.step("speed", "Speed settings", lambda j: set_speed(j, fam, cpu, gpu, bool(tm.get("full"))))
    if tm.get("nvme") and b["nvme"]:
        job.step("nvme", "Full speed SSD (tested on the next restart)", lambda j: setattr(j, "nvme", True) or setattr(j, "reboot", True))
    return job


def update_job(cat):
    fam = board()["family"]
    job = Job("Updating everything")
    job.step("portal", "Pi Installer Portal", lambda j: None if self_update(j) else "same")
    job.step("os", "Raspberry Pi OS and every installed program", os_update)
    if fam and tm_version(fam):
        job.step("tm", "RPi Task Manager", lambda j: install_tm(j, cat, fam, False, True, only_if_new=True))
    for iid in load_state()["apps"]:
        it = cat["by"].get(iid)
        if it and it["kind"] != "link":
            job.step(iid, it["name"], lambda j, it=it: install_app(j, catalog(), it, {}, only_if_new=True))
    b, st = board(), load_state()                   # items marked "auto" also go on Pis that were set up before they existed
    for it in cat["items"] if b["desktop"] and st["profile"] != "server" else []:
        if it.get("auto") and it["id"] not in st["apps"] and it["id"] not in st.get("removed", []) and it["fit"].get(fam):
            job.step(it["id"], f"{it['name']} (new)", lambda j, it=it: install_app(j, cat, it, {}))
    job.step("icons", "Desktop folders and icons", lambda j: portal_icons())
    return job


def self_update(job=None, timeout=30):
    """Newest portal and app list from GitHub. True if something changed."""
    if DEMO or not (HERE / ".installed").exists():
        return False
    sha = newest_sha(catalog()["owner"], REPO, timeout)
    meta = json.loads(read(HERE / ".installed") or "{}")
    if meta.get("sha") == sha:
        return False
    files = fetch_files(catalog()["owner"], {"repo": REPO, "skip": ["screenshots/", "tests/", "bundled/launch-fixer/screenshots/", "bundled/clock-settings/screenshot.png", "bundled/tidy-files/screenshot.png", "bundled/nvme-rescue/screenshot.png", "bundled/nvme-rescue/tests/"]}, sha)
    json.loads(files["catalog.json"][0]); compile(files["portal.py"][0], "portal.py", "exec")    # never swap in a broken copy
    man, _ = lay_down({k: v for k, v in files.items()}, HERE, {})
    for rel in set(meta.get("files", [])) - set(man):
        (HERE / safe_rel(rel)).unlink(missing_ok=True)
    (HERE / ".installed").write_text(json.dumps({"sha": sha, "files": list(man)}))
    if job:
        job.log("   Portal updated. New games and apps show up the next time you open it.")
    return True


def check_updates(cat):
    fam, st = board()["family"], load_state()
    todo = {i: (cat["by"][i].get("owner") or cat["owner"], cat["by"][i]["repo"]) for i in st["apps"] if i in cat["by"] and cat["by"][i]["kind"] != "link"}
    inside = {i: builtin_sha(cat["by"][i]) for i in todo}
    todo = {i: r for i, r in todo.items() if not inside[i]}
    out = [i for i, v in inside.items() if v and v != st["apps"][i].get("sha")]
    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        shas = dict(zip(sorted(set(todo.values())), ex.map(lambda r: quiet_sha(*r), sorted(set(todo.values())))))
    for i, r in todo.items():
        if shas[r] and shas[r] != st["apps"][i].get("sha"):
            out.append(i)
    return {"apps": out, "offline": bool(shas) and not any(shas.values()), "taskmgr": tm_version(fam) if fam else ""}


def quiet_sha(owner, repo):
    try:
        return newest_sha(owner, repo, 10)
    except Exception:
        return None


# ------------------------------------------------------------------ opening an app
def port_open(port):
    with socket.socket() as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def forget_maximized(profile):
    """Chromium reopens a window the way it was left. Games always start in their own window, so it forgets "maximized"."""
    f = Path(profile) / "Default/Preferences"
    if os.path.lexists(Path(profile) / "SingletonLock") or not f.exists():
        return                                      # it's running, and would write its own copy back
    try:
        d = json.loads(f.read_text()); n = 0

        def walk(x):
            nonlocal n
            if x.get("maximized") is True and "right" in x: x["maximized"] = False; n += 1
            for v in x.values():
                if isinstance(v, dict): walk(v)
        walk(d.get("browser", {}).get("app_window_placement", {}))
        if n:
            t = f.with_name("Preferences.portal"); t.write_text(json.dumps(d)); t.chmod(0o600); t.replace(f)
    except (OSError, ValueError, AttributeError):
        pass


def game_window(url):
    """The address of a small page that makes the window 1080p, then goes to the game."""
    page = HERE / "web/window.html"
    return page.as_uri() + "?go=" + urllib.parse.quote(url, safe="") if url.startswith("file:") and page.is_file() else url


def open_url(url, item=None):
    b, args = browser(), []
    game = bool(item) and item.get("cat") == "games"
    if b:
        args = [b, f"--app={game_window(url) if game else url}"]
        if item and item.get("gpu"):                # 3D games get their own browser with the graphics chip switched on
            args += [f"--user-data-dir={CONF / 'games-browser'}", "--ignore-gpu-blocklist", "--enable-gpu-rasterization",
                     "--enable-zero-copy", "--no-first-run", "--no-default-browser-check", "--password-store=basic",
                     "--autoplay-policy=no-user-gesture-required"]
        if game:
            args.append("--window-size=1600,900")       # until the page above has measured the screen
            forget_maximized(CONF / "games-browser" if item.get("gpu") else Path.home() / ".config/chromium")
    else:
        args = ["xdg-open", url]
    subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def window_shim():
    """Two LAN games start the browser from their own scripts, maximized. They find this one first, which leaves that out."""
    d = CONF / "window-shim"; d.mkdir(parents=True, exist_ok=True); b = browser()
    if b:
        for n in ("chromium", "chromium-browser"):
            f = d / n
            f.write_text(f"""#!/bin/bash
a=(); for x in "$@"; do case "$x" in --start-maximized|--start-fullscreen|--kiosk) ;; *) a+=("$x");; esac; done
exec {shlex.quote(b)} --window-size=1600,900 "${{a[@]}}"
"""); f.chmod(0o755)
    return str(d)


def open_app(iid, wait=True):
    cat = catalog(); it = cat["by"].get(iid)
    if not it:
        sys.exit(f"No app called {iid}. See:  python3 portal.py --list")
    if it["kind"] == "link":
        return open_url(it["url"])
    d = app_dir(it)
    if it["kind"] == "html":
        return open_url((d / it["entry"]).as_uri(), it)
    if it.get("port") and (load_state()["apps"].get(iid, {}).get("service") or it["kind"] != "run") and port_open(it["port"]):
        return open_url(f"http://localhost:{it['port']}")
    if it["kind"] == "shelf":
        srv = BASE.parent / "TheShelf/server.js"
        if srv.exists() and shutil.which("node"):
            subprocess.Popen(["node", str(srv)], cwd=srv.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            for _ in range(80):
                if port_open(it["port"]): break
                time.sleep(0.5)
        return open_url(f"http://localhost:{it['port']}")
    if it["kind"] != "run":
        return sys.exit(f"Open {it['name']} from its own icon in the menu.")
    if it["cat"] == "games":
        os.environ["PATH"] = window_shim() + ":" + os.environ.get("PATH", "/usr/bin:/bin")
    if wait:
        os.chdir(d); cmd = shlex.split(it["cmd"]); os.execvp(cmd[0], cmd)
    subprocess.Popen(shlex.split(it["cmd"]), cwd=d, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def open_icon(iid):
    """What the portal's Open button does."""
    it = catalog()["by"][iid]
    if it["kind"] in ("html", "link", "run", "shelf"):
        return open_app(iid, wait=False)
    if it.get("port") and port_open(it["port"]):
        return open_url(f"http://localhost:{it['port']}")
    for p in load_state()["apps"].get(iid, {}).get("icons", []):
        if Path(p).exists() and shutil.which("gio"):
            return subprocess.Popen(["gio", "launch", p], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
    raise RuntimeError("Open this one from its icon or the Raspberry Pi menu.")


def restart(job):
    if DEMO:
        return
    if job and job.nvme:
        h = f"/usr/local/bin/{tm_name('5')}-helper"
        if Path(h).exists() and subprocess.run(["sudo", "-n", h, "nvme", "on"]).returncode == 0:
            return
    subprocess.run(["sudo", "-n", "systemctl", "reboot"])


# ------------------------------------------------------------------ the page
class Portal:
    def __init__(self):
        self.token, self.job, self.seen, self.quit = secrets.token_urlsafe(18), None, time.time(), threading.Event()

    def start(self, job):
        with LOCK:
            if self.job and not self.job.done:
                raise RuntimeError("Something is already being installed.")
            self.job = job
        threading.Thread(target=job.run, daemon=True).start()


def make_handler(P):
    types = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".json": "application/json",
             ".jpg": "image/jpeg", ".png": "image/png", ".svg": "image/svg+xml"}

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *a): pass

        def send(self, code, body, ctype="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            for k, v in (("Content-Type", ctype), ("Content-Length", str(len(body))), ("X-Content-Type-Options", "nosniff"),
                         ("X-Frame-Options", "DENY"), ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer")):
                self.send_header(k, v)
            self.end_headers(); self.wfile.write(body)

        def ok_host(self):      # only this Pi's own browser, and only the page we opened
            return self.headers.get("Host", "") in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")

        def ok_token(self):
            return hmac.compare_digest(self.headers.get("X-Token", "").encode(), P.token.encode())

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            if not self.ok_host():
                return self.send(403, {"error": "wrong address"})
            if u.path.startswith("/api/"):
                if not self.ok_token():
                    return self.send(403, {"error": "Open the portal from its icon."})
                P.seen = time.time()
                q = urllib.parse.parse_qs(u.query)
                if u.path == "/api/state":
                    c = catalog(); b = board(); st = load_state()
                    return self.send(200, {"board": b, "catalog": {k: c[k] for k in ("owner", "categories", "items")},
                                           "installed": {k: {"at": v.get("at"), "service": v.get("service", False)} for k, v in st["apps"].items()},
                                           "profile": st["profile"], "tidy": TIDY, "taskmgr": tm_version(b["family"]) if b["family"] else "",
                                           "demo": DEMO, "job": bool(P.job)})
                if u.path == "/api/job":
                    if not P.job:
                        return self.send(200, None)
                    try: since = max(0, int(q.get("since", ["0"])[0]))
                    except ValueError: since = 0
                    return self.send(200, P.job.view(since))
                if u.path == "/api/check":
                    return self.send(200, check_updates(catalog()))
                return self.send(404, {"error": "not found"})
            rel = {"/": "index.html"}.get(u.path, urllib.parse.unquote(u.path).lstrip("/"))
            f = (HERE / rel).resolve()
            if (rel == "index.html" or rel.split("/")[0] in ("web", "thumbs")) and HERE in f.parents and f.is_file() and f.suffix in types:
                return self.send(200, f.read_bytes(), types[f.suffix])
            self.send(404, {"error": "not found"})

        def do_POST(self):
            if not self.ok_host() or not self.ok_token():
                return self.send(403, {"error": "Open the portal from its icon."})
            P.seen = time.time()
            try:
                n = int(self.headers.get("Content-Length", 0))
                if n > 200000:
                    raise RuntimeError("too big")
                d = json.loads(self.rfile.read(n) or b"{}")
                c = catalog(); act = self.path
                if act == "/api/install": P.start(plan_job(c, d))
                elif act == "/api/update": P.start(update_job(c))
                elif act == "/api/remove":
                    it = c["by"][d["id"]]; j = Job("Removing " + it["name"])
                    j.step("rm", "Remove " + it["name"], lambda j: remove_app(j, c, it["id"])); P.start(j)
                elif act == "/api/open": open_icon(d["id"])
                elif act == "/api/stop":
                    if P.job: P.job.stop = True
                elif act == "/api/reboot":
                    if P.job and not P.job.done: raise RuntimeError("Wait until everything is finished.")
                    threading.Timer(0.8, restart, [P.job]).start()
                elif act == "/api/quit":
                    if P.job and not P.job.done: raise RuntimeError("Wait until everything is finished.")
                    threading.Timer(0.3, P.quit.set).start()
                else: return self.send(404, {"error": "not found"})
                self.send(200, {"ok": True})
            except (RuntimeError, KeyError, ValueError, OSError) as e:
                self.send(400, {"error": str(e)})
    return H


def run_page(update=False, show=True):
    r = {}
    try: r = json.loads(RUN_FILE.read_text())
    except (OSError, ValueError): pass
    if r.get("url") and not DEMO:
        try:
            urllib.request.urlopen(urllib.request.Request(r["url"].split("#")[0] + "api/state", headers={"X-Token": r["token"]}), timeout=3).read()
            print("The portal is already open. Bringing it up."); open_url(r["url"]); return
        except (OSError, ValueError, KeyError):
            pass
    if not sudo_ready():
        print("\n  Without your password only games and web apps can be installed."); time.sleep(2)
    if not DEMO:
        keep_sudo(); portal_icons()
    P = Portal()
    for port in [*range(PORT, PORT + 20), 0]:
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(P)); break
        except OSError:
            continue
    url = f"http://127.0.0.1:{srv.server_port}/#{P.token}"
    CONF.mkdir(parents=True, exist_ok=True)
    fd = os.open(RUN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"url": url, "token": P.token}, f)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"\n  Raspberry Pi Installer Portal is open in your browser.\n  If it isn't, open:  {url}\n\n  Keep this window open until you're done.\n", flush=True)
    if update:
        P.start(update_job(catalog()))
    if show:
        open_url(url)
    try:
        while not P.quit.wait(5):
            if time.time() - P.seen > 600 and (not P.job or P.job.done):      # page closed a while ago
                break
    except KeyboardInterrupt:
        pass
    RUN_FILE.unlink(missing_ok=True)
    srv.shutdown()


# ------------------------------------------------------------------ text menu (SSH, or no desktop)
def wt(kind, text, choices=None, title="Raspberry Pi Installer Portal", extra=()):
    """One whiptail screen. Returns the answer, or None for Cancel."""
    size = shutil.get_terminal_size((80, 24))
    h, w = max(12, size.lines - 2), min(110, max(60, size.columns - 4))
    cmd = ["whiptail", "--title", title, *extra, "--separate-output", "--" + kind, text]
    cmd += [str(h), str(w)]
    if kind in ("menu", "checklist", "radiolist"):
        cmd.append(str(max(3, h - 9)))
        for c in choices:
            tag, label = c[0], c[1][:w - 34]
            cmd += [tag, label] + ([] if kind == "menu" else ["ON" if c[2] else "OFF"])
    r = subprocess.run(cmd, stderr=subprocess.PIPE, text=True)
    if r.returncode:
        return None
    out = r.stderr.strip("\n")
    return [x for x in out.split("\n") if x] if kind == "checklist" else out


def text_plan(cat):
    b = board(); fam = b["family"]; plan = {"taskmgr": {}, "apps": [], "settings": [], "answers": {}}
    default = b["pick"] or "4"
    names = {"4": "Raspberry Pi 4", "400": "Raspberry Pi 400", "5": "Raspberry Pi 5", "500": "Raspberry Pi 500 / 500+"}
    pick = wt("radiolist", f"1. RPi Task Manager\n\nWhich Pi do you have?  (found: {b['model']})", [(k, v, k == default) for k, v in names.items()])
    if pick is None: return None
    if fam and ("5" if pick in ("5", "500") else "4") != fam:
        wt("msgbox", f"This is a {b['model']}, so the settings for that one will be used.")
    if fam:
        t = wt("checklist", "RPi Task Manager. Space ticks a box, Enter moves on.",
               [("install", "Install the RPi Task Manager", True), ("ai", "with its offline AI (big download)", False), ("full", "Keep the CPU at full speed after restarts", False)]
               + ([("nvme", "Run the SSD at full speed (PCIe Gen 3, tested first)", False)] if b["nvme"] else []))
        if t is None: return None
        tm = plan["taskmgr"] = {k: True for k in t}
        if tm.get("install") or tm_version(fam):
            c, g = STAGES[fam]
            for key, what, vals in (("cpu", "CPU overclock", c), ("gpu", "Graphics boost", g)):
                a = wt("radiolist", f"{what}\n\nHigher stages run hotter. Use a fan or heatsink for stage 2 and 3.\nIf the Pi won't start afterwards, see the README.",
                       [("keep", "Leave it as it is", True)] + [(str(n), ("Normal, " if n == 0 else f"Stage {n}, ") + v, False) for n, v in enumerate(vals)])
                if a is None: return None
                if a != "keep": tm[key] = int(a)
    prof = wt("radiolist", "2. What is this Pi for?", [("workstation", "A desktop computer: games, apps, icons on the desktop", b["desktop"]),
                                                     ("server", "A server: runs in the background for the whole house", not b["desktop"])])
    if not prof: return None
    plan["profile"] = prof
    inst = load_state()["apps"]
    for k in cat["categories"]:
        its = [i for i in cat["items"] if i["cat"] == k["id"] and (not fam or i["fit"][fam])]
        if prof == "server" and not b["desktop"]:
            its = [i for i in its if k["id"] == "server" or i.get("service")]
        if not its: continue
        a = wt("checklist", f"3. {k['name']}: {k['blurb']}\n\nSpace ticks a box, Enter moves on.",
               [(i["id"], i["name"] + (" (heavy for this Pi)" if fam and i["fit"][fam] == 1 else ""), i["id"] not in inst and prof in i["pick"]) for i in its])
        if a is None: return None
        plan["apps"] += a
    srv = prof == "server"
    a = wt("checklist", "4. Pi settings", [("osupdate", "Update Raspberry Pi OS first", True), ("ssh", "Turn on SSH (log in from another computer)", srv),
           ("vnc", "Turn on VNC (see the desktop from another computer)", False), ("security", "Install security updates by itself", True),
           ("quick", "Open icons with one double-click", not srv and b["desktop"]), ("autostart", "Start server apps when the Pi starts", srv),
           ("console", "Start without the desktop (saves memory)", False)])
    if a is None: return None
    plan["settings"], plan["autostart"] = [x for x in a if x != "autostart"], "autostart" in a
    asks = {q for i in plan["apps"] for q in cat["by"][i].get("ask", [])}
    if "password" in asks:
        while True:
            p = wt("passwordbox", "Pick a password (4 or more characters) for the PodDeck and PiPortal web pages.")
            if p is None: return None
            if len(p) >= 4: break
        plan["answers"]["password"] = p
    if "mesh" in asks:
        plan["answers"]["mesh_name"] = wt("inputbox", "PiMesh: mesh name (the same on every Pi)") or "home-mesh"
        plan["answers"]["mesh_key"] = wt("passwordbox", "PiMesh: mesh key (the same on every Pi). Blank lets any PiMesh on your network join.") or ""
    n = len(plan["apps"])
    return plan if wt("yesno", f"Ready.\n\n{n} app{'' if n == 1 else 's'} for a {prof}.\n\nStart now?") is not None else None


STAGES = {"5": (["2.4 GHz", "2.6 GHz", "2.8 GHz", "3.0 GHz"], ["910 MHz", "1000 MHz", "1100 MHz", "1150 MHz"]),
          "4": (["stock speed", "1.9 GHz", "2.0 GHz", "2.15 GHz"], ["500 MHz", "600 MHz", "700 MHz", "750 MHz"])}


def run_job_text(job):
    job.run()
    print()
    mark = {"ok": "done", "same": "already newest", "fail": "FAILED", "skip": "skipped"}
    for s in job.steps:
        print(f"  {mark.get(s['status'], s['status']):>14}  {s['name']}" + (f"  ({s['error']})" if s["error"] else ""))
    if job.reboot:
        print("\n  Restart the Pi to finish:  sudo reboot")
    return 1 if any(s["status"] == "fail" for s in job.steps) else 0


def run_text(cat):
    if not shutil.which("whiptail"):
        sys.exit("The text menu needs whiptail:  sudo apt install whiptail")
    if not sudo_ready():
        sys.exit("The password wasn't accepted.")
    if not DEMO:
        keep_sudo(); portal_icons()
    while True:
        a = wt("menu", "What would you like to do?", [("1", "Set up this Pi / add games and apps"), ("2", "Update all"), ("3", "Show what's installed"), ("4", "Quit")])
        if a in (None, "4"): return 0
        if a == "3":
            wt("msgbox", "\n".join(cat["by"][i]["name"] for i in load_state()["apps"] if i in cat["by"]) or "Nothing yet."); continue
        job = update_job(cat) if a == "2" else None
        if a == "1":
            p = text_plan(cat)
            if not p: continue
            job = plan_job(cat, p)
        run_job_text(job)
        if job.reboot and wt("yesno", "All done. Restart the Pi now to finish?") is not None:
            restart(job); return 0
        input("\n  Press Enter for the menu. ")


def run_plan(plan_file, progress_file):
    """Install from a saved plan and keep writing how it's going (used by Tidy OS setup)."""
    plan = json.loads(Path(plan_file).read_text())
    job = plan_job(catalog(), plan)

    def save():
        tmp = Path(progress_file + ".tmp"); tmp.write_text(json.dumps(job.view())); os.replace(tmp, progress_file)
    t = threading.Thread(target=job.run, daemon=True); t.start()
    while t.is_alive():
        save(); t.join(0.7)
    save()
    return 0


def main():
    global DEMO
    ap = argparse.ArgumentParser(description="Raspberry Pi Installer Portal")
    for f in ("text", "update-all", "demo", "list", "self-update", "no-browser", "icons"):
        ap.add_argument("--" + f, action="store_true")
    ap.add_argument("--open", metavar="ID"); ap.add_argument("--install", metavar="ID,ID")
    ap.add_argument("--plan", metavar="FILE"); ap.add_argument("--progress", metavar="FILE")
    a = ap.parse_args()
    DEMO = a.demo
    if os.getuid() == 0 and not DEMO:
        sys.exit("Run this as your normal user, without sudo. It asks for your password when it needs it.")
    if a.self_update:
        try: print("  Portal updated." if self_update(timeout=6) else "  Portal is up to date.")
        except Exception: print("  Couldn't reach GitHub, so using the copy on this Pi.")
        return 0
    if a.icons: return portal_icons()
    if a.plan: return run_plan(a.plan, a.progress or a.plan + ".progress")
    if a.open: return open_app(a.open)
    cat = catalog()
    if a.list:
        for i in cat["items"]: print(f"{i['cat']:8} {i['id']:20} {i['name']}")
        return 0
    screen = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and not a.text
    if a.install:
        bad = [x for x in a.install.split(",") if x not in cat["by"]]
        if bad: sys.exit("No such app: " + ", ".join(bad))
        sudo_ready()
        if not DEMO: keep_sudo()
        return run_job_text(plan_job(cat, {"apps": a.install.split(","), "profile": load_state()["profile"] or "workstation",
                                           "answers": {}}))
    if a.update_all and not screen:
        if not sudo_ready(): sys.exit("The password wasn't accepted.")
        if not DEMO: keep_sudo()
        return run_job_text(update_job(cat))
    if screen or a.no_browser:
        if not browser() and not a.no_browser and not DEMO:
            if sudo_ready(): run_job_text(_chromium_job())
        return run_page(a.update_all, not a.no_browser)
    return run_text(cat)


def _chromium_job():
    j = Job("Browser")
    j.step("browser", "Install the Chromium browser", lambda j: (sh(j, ["apt-get", "update"], root=True), install_chromium(j)))
    return j


if __name__ == "__main__":
    sys.exit(main())
