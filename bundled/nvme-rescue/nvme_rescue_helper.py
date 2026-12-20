#!/usr/bin/python3
"""NVMe Rescue engine.

Runs as root and talks to the window with one JSON object per line:
  in : {"id": 1, "cmd": "scan", "args": {...}}   or  {"cmd": "cancel", "id": 1}
  out: {"id": 1, "event": "progress"|"log"|"done"|"error", ...}

Rule of the house: the drive being rescued is only ever opened read-only,
except by the commands in WRITERS, which the window always confirms first.
"""
import glob, json, os, pty, re, shutil, signal, stat, subprocess, sys, threading, time

BOOT_DIRS = ["/boot/firmware", "/boot"]
STATE = "/var/lib/nvme-rescue"
RUN = "/run/nvme-rescue"
SHOW_LOOPS = os.environ.get("NVME_RESCUE_TEST_LOOP") == "1"
WRITERS = {"repair", "undo_repair", "fix_boot_ids", "apply_fix", "set_boot_order"}
PCI = "/sys/bus/pci/devices"
MODEL = "/proc/device-tree/model"
if SHOW_LOOPS:                                   # tests only; sudo and pkexec drop these
    PCI = os.environ.get("NVME_RESCUE_TEST_PCI", PCI)
    MODEL = os.environ.get("NVME_RESCUE_TEST_MODEL", MODEL)

os.environ["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
os.environ["LC_ALL"] = "C.UTF-8"


class Problem(Exception):
    """Something to tell the person in plain words."""


class Cancelled(Exception):
    pass


class Job:
    def __init__(self, jid, send):
        self.id, self.send = jid, send
        self.stop = threading.Event()
        self.proc = None

    def progress(self, pct=None, text="", **kw):
        self.send({"id": self.id, "event": "progress", "pct": pct, "text": text, **kw})

    def log(self, text):
        self.send({"id": self.id, "event": "log", "text": text})

    def check(self):
        if self.stop.is_set():
            raise Cancelled()

    def cancel(self):
        self.stop.set()
        p = self.proc
        if p and p.poll() is None:
            p.send_signal(signal.SIGINT)      # lets ddrescue save its place


def run(args, timeout=60, **kw):
    try:
        return subprocess.run(args, capture_output=True, text=True, errors="replace",
                              timeout=timeout, stdin=subprocess.DEVNULL, **kw)
    except FileNotFoundError:
        return subprocess.CompletedProcess(args, 127, "", args[0] + " is not installed")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", args[0] + " took too long")


def need(tool, pkg):
    if not shutil.which(tool):
        raise Problem(f"The {tool} tool is missing. Run install.sh again, or: sudo apt install {pkg}")


def human(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or u == "TB":
            return f"{n:.0f} {u}" if u in ("B", "KB") or n >= 100 else f"{n:.1f} {u}"
        n /= 1000


def owner():
    for k in ("SUDO_UID", "PKEXEC_UID"):
        if os.environ.get(k, "").isdigit():
            uid = int(os.environ[k])
            import pwd
            try:
                return uid, pwd.getpwuid(uid).pw_gid
            except KeyError:
                return uid, uid
    return os.getuid(), os.getgid()


def give_to_user(path):
    """Rescued files belong to the person, not root. FAT/exFAT can't store owners; that's fine."""
    uid, gid = owner()
    def one(p):
        try:
            os.lchown(p, uid, gid)
        except OSError:
            pass
    one(path)
    if os.path.isdir(path) and not os.path.islink(path):
        for base, dirs, files in os.walk(path):
            for n in dirs + files:
                one(os.path.join(base, n))


# ---------------------------------------------------------------- drives

COLS = "NAME,PATH,SIZE,TYPE,FSTYPE,LABEL,MOUNTPOINTS,MODEL,SERIAL,TRAN,RO,PARTUUID,UUID"
SYSTEM_MOUNTS = {"/", "/boot", "/boot/firmware", "/usr", "/home"}


def walk(node):
    yield node
    for c in node.get("children") or []:
        yield from walk(c)


def mounts_of(node):
    return [m for m in (node.get("mountpoints") or []) if m]


def attached_images():
    r = run(["losetup", "-J", "-l", "-O", "NAME,BACK-FILE,RO"])
    try:
        rows = json.loads(r.stdout)["loopdevices"]
    except Exception:
        rows = []
    return {x["name"]: x for x in rows}


def identify(path):
    """Ask the drive directly when the system has no record of what's on it."""
    info = dict(l.split("=", 1) for l in run(["blkid", "-p", "-o", "export", path], 20).stdout.splitlines() if "=" in l)
    fs = info.get("TYPE", "")
    if not fs:
        # A damaged ext4 partition keeps spare copies of its header; look for the first one.
        try:
            with open(path, "rb") as f:
                f.seek(32768 * 4096 + 56)
                if f.read(2) == b"\x53\xef":
                    return {"fstype": "ext4", "damaged": True, "partuuid": info.get("PART_ENTRY_UUID", "")}
        except OSError:
            pass
    return {"fstype": fs, "label": info.get("LABEL", ""), "uuid": info.get("UUID", ""),
            "partuuid": info.get("PART_ENTRY_UUID", "")}


def scan(job=None, **_):
    r = run(["lsblk", "-J", "-b", "-o", COLS])
    if r.returncode:
        raise Problem("Could not list the drives: " + r.stderr.strip())
    images = attached_images()
    out = []
    for d in json.loads(r.stdout)["blockdevices"]:
        loop = d["type"] == "loop"
        if loop:
            back = (images.get(d["path"]) or {}).get("back-file") or ""
            ours = back.endswith(".img") and bool(d.get("ro"))
            if not (ours or (SHOW_LOOPS and back)):
                continue
        elif d["type"] != "disk" or re.match(r"(zram|ram|nbd|mtd)", d["name"]) or not d["size"]:
            continue
        parts, seen = [], set()
        for n in walk(d):
            if not n.get("fstype") and (n is not d or not d.get("children")):
                n.update({k: v for k, v in identify(n["path"]).items() if v})
        for n in walk(d):
            if n["path"] in seen or (n is d and not d.get("fstype")):
                continue
            seen.add(n["path"])
            if n is not d and n["type"] == "disk":
                continue
            parts.append({"path": n["path"], "name": n["name"], "size": int(n["size"] or 0),
                          "fstype": n.get("fstype") or "", "label": n.get("label") or "",
                          "mounts": mounts_of(n), "partuuid": (n.get("partuuid") or "").lower(),
                          "uuid": n.get("uuid") or "", "damaged": bool(n.get("damaged"))})
        out.append({
            "path": d["path"], "name": d["name"], "size": int(d["size"]),
            "model": (d.get("model") or ("Rescue copy" if loop else "Drive")).strip(),
            "serial": (d.get("serial") or "").strip(),
            "nvme": d["name"].startswith("nvme"),
            "image": images.get(d["path"], {}).get("back-file", "") if loop and d.get("ro") else "",
            "readonly": bool(d.get("ro")), "usb": d.get("tran") == "usb",
            "system": any(set(mounts_of(n)) & SYSTEM_MOUNTS for n in walk(d)),
            "parts": parts,
        })
    out.sort(key=lambda d: (not d["nvme"], bool(d["image"]), d["system"], d["name"]))
    return {"disks": out, "places": places()}


def find(path):
    """Return (disk, part-or-None) for a path that really is in the list. Nothing else is accepted."""
    for d in scan()["disks"]:
        if d["path"] == path:
            return d, next((p for p in d["parts"] if p["path"] == path), None)
        for p in d["parts"]:
            if p["path"] == path:
                return d, p
    raise Problem("That drive isn't there any more. Press Refresh and pick it again.")


def findmnt(path):
    r = run(["findmnt", "-J", "-b", "-T", path, "-o", "SOURCE,FSTYPE,TARGET,OPTIONS"])
    try:
        return json.loads(r.stdout)["filesystems"][0]
    except Exception:
        return {"source": "", "fstype": "", "target": "/", "options": ""}


def places():
    """Folders where rescued files could be saved."""
    import pwd
    uid, _ = owner()
    out = []
    try:
        home = pwd.getpwuid(uid).pw_dir
    except KeyError:
        home = "/root"
    cands = [home] + sorted(glob.glob("/media/*/*")) + sorted(glob.glob("/mnt/*"))
    for p in cands:
        if not os.path.isdir(p) or (p != home and not os.path.ismount(p)):
            continue
        m = findmnt(p)
        if "ro" in (m["options"] or "").split(","):
            continue
        out.append({"path": p, "name": "Home folder" if p == home else os.path.basename(p),
                    "free": shutil.disk_usage(p).free, "source": m["source"]})
    return out


def check_dest(dest, disk, want=0, big_file=False):
    if not dest or not os.path.isdir(dest):
        raise Problem("Pick a folder to save into first.")
    m = findmnt(dest)
    if "ro" in (m["options"] or "").split(","):
        raise Problem("That folder is on a read-only drive. Pick another place.")
    src = re.sub(r"\[.*\]$", "", m["source"] or "")
    if not disk["image"]:
        mine = {disk["path"], *(p["path"] for p in disk["parts"])}
        devs = {os.stat(p).st_rdev for p in mine if os.path.exists(p)}
        if src in mine or os.stat(dest).st_dev in devs:
            raise Problem("That folder is on the same drive you're rescuing. Saving there can wipe out "
                          "the files you want back. Pick a USB drive or another disk.")
    if big_file and m["fstype"] in ("vfat", "msdos"):
        raise Problem("That USB drive is FAT32, which can't hold files over 4 GB. "
                      "Use one formatted as exFAT or ext4.")
    free = shutil.disk_usage(dest).free
    if want and free < want:
        raise Problem(f"Not enough room: this needs {human(want)} and there is {human(free)} free.")
    return m, free


def new_folder(dest, title):
    base = os.path.join(dest, f"{title} {time.strftime('%Y-%m-%d %H-%M')}")
    p, n = base, 2
    while os.path.exists(p):
        p, n = f"{base} ({n})", n + 1
    os.mkdir(p)
    give_to_user(p)
    return p


# ------------------------------------------------------- opening volumes

def mnt_for(part):
    return os.path.join(RUN, "mnt", part["name"])


def open_volume(job=None, device="", **_):
    disk, part = find(device)
    if not part:
        raise Problem("Pick one of the partitions on the drive.")
    fs = part["fstype"]
    ours = mnt_for(part)
    if os.path.ismount(ours):
        return {"root": ours, "label": part["label"] or part["name"]}
    if part["mounts"] and part["mounts"][0].startswith("/"):
        return {"root": part["mounts"][0], "label": part["label"] or part["name"]}
    if fs == "linux_raid_member":
        raise Problem("This is one half of a RAID. Open RAID Forge and start the array, "
                      "then come back and press Refresh. The array will show up here.")
    if fs == "crypto_LUKS":
        raise Problem("This partition is encrypted. Unlock it from the file manager first, then press Refresh.")
    if fs == "swap":
        raise Problem("This is swap space. There are no files on it.")
    if not fs:
        raise Problem("No readable file system here. Try Repair, or Find deleted files, "
                      "which works even when the file system is gone.")
    base = "ro,nosuid,nodev,noexec"
    tries = {
        "ext4": ["noload", "noload,sb=131072"], "ext3": ["noload", "noload,sb=131072"],
        "ext2": ["", "sb=131072"], "xfs": ["norecovery"], "btrfs": ["", "rescue=all"],
    }.get(fs, [""])
    types = {"ntfs": ["ntfs3", "ntfs-3g"], "ext3": ["ext4"], "ext2": ["ext4", "ext2"]}.get(fs, [fs])
    os.makedirs(ours, mode=0o755, exist_ok=True)
    err = ""
    for t in types:
        for extra in tries:
            r = run(["mount", "-t", t, "-o", base + ("," + extra if extra else ""), device, ours], 120)
            if r.returncode == 0:
                return {"root": ours, "label": part["label"] or part["name"]}
            err = r.stderr.strip()
    os.rmdir(ours)
    raise Problem("This partition is too damaged to open normally. Make a rescue copy, then try Repair "
                  "or Find deleted files.\n\nDetails: " + err)


def close_ours(prefix=""):
    for m in sorted(glob.glob(os.path.join(RUN, "mnt", prefix + "*")), reverse=True):
        if os.path.ismount(m) and run(["umount", m]).returncode:
            run(["umount", "-l", m])
        try:
            os.rmdir(m)
        except OSError:
            pass


def inside(root, rel):
    """Turn a path inside the opened volume into a real path, never following links off the drive."""
    ok = [p for d in scan()["disks"] for p in [mnt_for(x) for x in d["parts"]] + sum((x["mounts"] for x in d["parts"]), [])]
    if root not in ok or not os.path.ismount(root):
        raise Problem("That drive was closed. Open it again.")
    cur = root
    for bit in [b for b in rel.split("/") if b not in ("", ".")]:
        if bit == "..":
            raise Problem("That folder is outside the drive.")
        cur = os.path.join(cur, bit)
        if os.path.islink(cur):
            raise Problem("That's a shortcut, not a real folder.")
    return cur


def list_dir(job=None, root="", rel="", **_):
    path = inside(root, rel)
    rows, bad = [], 0
    try:
        it = list(os.scandir(path))
    except OSError as e:
        raise Problem(f"This folder can't be read ({e.strerror}).")
    for e in it:
        try:
            s = e.stat(follow_symlinks=False)
            rows.append({"name": os.fsencode(e.name).decode("utf-8", "replace"), "raw": e.name if _ok(e.name) else None,
                         "dir": stat.S_ISDIR(s.st_mode), "link": stat.S_ISLNK(s.st_mode),
                         "size": s.st_size, "mtime": s.st_mtime})
        except OSError:
            bad += 1
    rows.sort(key=lambda r: (not r["dir"], r["name"].lower()))
    return {"rows": rows[:5000], "more": max(0, len(rows) - 5000), "bad": bad}


def _ok(name):
    try:
        name.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def copy_files(job, device="", root="", items=(), dest="", **_):
    need("rsync", "rsync")
    disk, _p = find(device)
    paths = [inside(root, i) for i in items]
    if not paths:
        raise Problem("Tick at least one folder or file first.")
    job.progress(None, "Adding up the sizes…")
    total = 0
    for p in paths:
        job.check()
        if os.path.isdir(p):
            for base, dirs, files in os.walk(p):
                job.check()
                if os.path.ismount(base) and base != root:
                    dirs[:] = []
                    continue
                for f in files:
                    try:
                        total += os.lstat(os.path.join(base, f)).st_blocks * 512
                    except OSError:
                        pass
        else:
            total += os.lstat(p).st_size
    check_dest(dest, disk, int(total * 1.02))
    out = new_folder(dest, "NVMe Rescue files")
    # The /./ marks where the copied folder names start, so two "Documents" folders never mix.
    src = [root.rstrip("/") + "/./" + os.path.relpath(p, root) for p in paths]
    cmd = ["rsync", "-rltR", "-x", "--no-specials", "--no-devices", "--info=progress2", "--no-inc-recursive",
           "--outbuf=L", "--", *src, out + "/"]
    errs = []
    p = job.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    t = threading.Thread(target=lambda: errs.extend(p.stderr.read().decode("utf-8", "replace").splitlines()), daemon=True)
    t.start()
    buf, last = b"", 0
    while chunk := p.stdout.read1(4096):
        buf = (buf + chunk)[-400:]
        m = re.findall(rb"([\d,]+)\s+(\d+)%\s+(\S+/s)", buf)
        if m and time.time() - last > 0.3:
            last = time.time()
            done = int(m[-1][0].replace(b",", b""))
            job.progress(min(99, done * 100 / total) if total else 99,
                         f"{human(done)} of {human(total)} at {m[-1][2].decode()}")
    code = p.wait()
    t.join(5)
    give_to_user(out)
    job.check()
    os.sync()
    if code not in (0, 23, 24):
        raise Problem("Copying stopped: " + (errs[-1] if errs else f"rsync error {code}"))
    skipped = [e for e in errs if e.startswith("rsync:")]
    if errs:
        rep = os.path.join(out, "could-not-copy.txt")
        with open(rep, "w") as f:
            f.write("These could not be copied:\n\n" + "\n".join(errs) + "\n")
        give_to_user(rep)
    return {"folder": out, "bytes": total, "skipped": len(skipped)}


# ------------------------------------------------------------ rescue copy

def release(disk):
    """Unmount a drive so it can be copied or repaired. Never touches the running system."""
    if disk["system"]:
        raise Problem("The Pi is running from this drive right now. Start the Pi from an SD card, "
                      "then open NVMe Rescue from there.")
    for p in disk["parts"]:
        for m in p["mounts"]:
            if m.startswith("/"):
                r = run(["umount", m])
                if r.returncode:
                    raise Problem(f"Something is still using {m}. Close any windows showing this drive and try again.")
            elif m == "[SWAP]":
                run(["swapoff", p["path"]])


def image_name(disk):
    s = "-".join(x for x in (disk["model"], disk["serial"] or disk["name"]) if x)
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s).strip("_")


def make_image(job, device="", dest="", allow_tight=False, **_):
    need("ddrescue", "gddrescue")
    disk, _p = find(device)
    if disk["path"] != device:
        raise Problem("Pick the whole drive for a rescue copy.")
    if disk["image"]:
        raise Problem("This already is a rescue copy.")
    release(disk)
    img = os.path.join(dest, image_name(disk) + ".img")
    mapf = img + ".map"
    if os.path.exists(img) and not os.path.exists(mapf):
        raise Problem(f"{os.path.basename(img)} is already there without its .map file. Move or rename it first.")
    resume = os.path.exists(mapf)
    have = os.stat(img).st_blocks * 512 if os.path.exists(img) else 0
    _m, free = check_dest(dest, disk, 0, big_file=disk["size"] > 4 * 10**9)
    if free + have < disk["size"] and not allow_tight:
        return {"tight": True, "need": disk["size"], "free": free + have}
    passes = [("Copying the healthy parts", ["-n", "-S"]), ("Going back for the bad spots", ["-d", "-r2", "-S"])]
    pct = 0
    for title, opts in passes:
        job.check()
        p = job.proc = subprocess.Popen(["ddrescue", *opts, device, img, mapf], stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        buf, last, tail = "", 0, ""
        while chunk := p.stdout.read1(4096):
            tail = buf = (buf + chunk.decode("utf-8", "replace"))[-1500:]
            if time.time() - last < 0.5:
                continue
            last = time.time()
            def get(rx):
                m = re.findall(rx, buf)
                return m[-1].strip() if m else ""
            v = get(r"pct rescued:\s+([\d.]+)%")
            if v:
                pct = float(v)
            bits = [title + "…"]
            for lab, rx in (("speed", r"current rate:\s+([\d.]+ \S+)"), ("bad spots", r"bad areas:\s+(\d+)"),
                            ("left", r"remaining time:\s+([^\n\x1b]+?)(?:\s\s|\n|\x1b|$)")):
                x = get(rx)
                if x and x != "n/a":
                    bits.append(f"{lab} {x}")
            job.progress(pct, "  ·  ".join(bits))
        code = p.wait()
        for f in (img, mapf):
            if os.path.exists(f):
                give_to_user(f)
        job.check()
        if code:
            lines = [x for x in re.sub(r"\x1b\[[\d;]*\w", "", tail).splitlines() if x.strip()]
            raise Problem("The copy stopped. Run it again with the same folder and it carries on from here.\n\n"
                          "Details: " + (lines[-1] if lines else str(code)))
    missing = map_missing(mapf)
    os.sync()
    return {"image": img, "map": mapf, "missing": missing, "size": disk["size"], "resumed": resume}


def map_missing(mapf):
    """Bytes ddrescue could not read, straight from its map file."""
    n, first = 0, True
    with open(mapf) as f:
        for line in f:
            if line.startswith("#") or not line.strip():
                continue
            if first:
                first = False
                continue
            _pos, size, st = line.split()[:3]
            if st != "+":
                n += int(size, 0)
    return n


def attach_image(job=None, path="", **_):
    if not (path.endswith(".img") and os.path.isfile(path)):
        raise Problem("Pick a rescue copy. They end in .img")
    for name, row in attached_images().items():
        if row.get("back-file") == os.path.realpath(path):
            return {"device": name}
    r = run(["losetup", "-r", "-P", "-f", "--show", os.path.realpath(path)])
    if r.returncode:
        raise Problem("Couldn't open that copy: " + r.stderr.strip())
    dev = r.stdout.strip()
    if not glob.glob(dev + "p*"):
        run(["partx", "-a", dev])
    run(["udevadm", "settle"], 10)
    return {"device": dev}


def detach_image(job=None, device="", **_):
    disk, _p = find(device)
    if not disk["image"]:
        raise Problem("That's a real drive, not a rescue copy.")
    for p in disk["parts"]:
        close_ours(p["name"])
    run(["losetup", "-d", device])
    return {}


# ---------------------------------------------------------- deleted files

# PhotoRec's own type names: one name covers a family (tif also finds cr2/nef/dng, mov finds mp4/heic,
# riff finds avi/wav, zip finds docx/xlsx). A name it doesn't know makes it quit without searching.
KINDS = {
    "photos": "jpg png gif bmp tif mov psd orf raf rw2 x3f",
    "videos": "mov mkv riff mpg asf flv ts",
    "music": "mp3 ogg flac mov riff au mid ape",
    "documents": "pdf doc zip txt sqlite",
    "archives": "zip gz 7z rar tar bz2 xz",
}
SORT = {
    "Photos": "jpg jpeg png gif bmp tif tiff heic heif webp psd cr2 orf raf rw2 x3f svg nef dng arw",
    "Videos": "mov mp4 m4v mkv webm avi mpg mpeg asf wmv flv ts mts 3gp m2ts",
    "Music": "mp3 ogg opus flac m4a m4p wav au mid ape aif wma",
    "Documents": "pdf doc docx xls xlsx ppt pptx odt ods odp rtf txt html csv epub md json xml py sh c h java js lua",
    "Archives": "zip gz tgz 7z rar tar bz2 xz",
}


def read_pos(pid, devs):
    """How far a tool has read into the drive, from the kernel's own bookkeeping."""
    try:
        for fd in os.listdir(f"/proc/{pid}/fd"):
            if os.readlink(f"/proc/{pid}/fd/{fd}") in devs:
                return int(re.search(r"pos:\s*(\d+)", open(f"/proc/{pid}/fdinfo/{fd}").read()).group(1))
    except (OSError, AttributeError):
        pass
    return None


def undelete(job, device="", dest="", kinds=(), everything=False, **_):
    need("photorec", "testdisk")
    disk, part = find(device)
    size = part["size"] if part else disk["size"]
    check_dest(dest, disk, 200 * 10**6)
    kinds = [k for k in kinds if k in KINDS]
    if not kinds:
        raise Problem("Tick at least one kind of file.")
    if part and part["fstype"] == "linux_raid_member" and not everything:
        everything = True
    out = new_folder(dest, "NVMe Rescue deleted files")
    work = os.path.join(out, "recup")
    exts = sorted({e for k in kinds for e in KINDS[k].split()})
    opts = "partition_none,fileopt,everything,disable," + "".join(f"{e},enable," for e in exts)
    opts += "options,paranoid," + ("wholespace" if everything else "freespace") + ",search"
    logf = os.path.join(out, "photorec.ses.log")
    cmd = ["photorec", "/log", "/logname", logf, "/d", work, "/cmd", device, opts]
    master, slave = pty.openpty()              # photorec draws a text screen; give it one and ignore it
    env = dict(os.environ, TERM="linux", LINES="30", COLUMNS="100")
    p = job.proc = subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=slave, cwd=out, env=env,
                                    start_new_session=True)
    os.close(slave)
    screen = []
    def drain():
        try:
            while d := os.read(master, 4096):
                screen.append(d)
                del screen[:-8]
        except OSError:
            pass
    threading.Thread(target=drain, daemon=True).start()
    found, full = 0, False
    while p.poll() is None:
        if job.stop.is_set():
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
            break
        found = sum(len(f) for d in glob.glob(work + ".*") for _b, _d, f in os.walk(d))
        pos = read_pos(p.pid, {device})
        job.progress(min(99, pos * 100 / size) if pos and size else None, f"Found {found} files so far")
        if shutil.disk_usage(dest).free < 50 * 10**6:
            full = True
            p.terminate()
        time.sleep(0.7)
    code = p.wait()
    os.close(master)
    searched = "Elapsed time" in read(logf)
    counts = sort_found(work, out)
    for junk in glob.glob(os.path.join(out, "photorec.s*")):
        os.remove(junk)
    give_to_user(out)
    os.sync()
    total = sum(counts.values())
    if not (full or job.stop.is_set()) and not searched:
        shutil.rmtree(out, ignore_errors=True) if not total else None
        raise Problem("The search tool quit before it looked at the drive. Press Refresh and try again.")
    if code and not (full or job.stop.is_set()):
        raise Problem(f"The search stopped early (code {code}). {total} files were saved in {out}")
    return {"folder": out, "counts": counts, "total": total, "full": full, "stopped": job.stop.is_set()}


def sort_found(work, out):
    where = {e: k for k, v in SORT.items() for e in v.split()}
    counts = {}
    for d in glob.glob(work + ".*"):
        for base, _dirs, files in os.walk(d):
            for f in files:
                if f == "report.xml":
                    continue
                kind = where.get(f.rsplit(".", 1)[-1].lower(), "Other") if "." in f else "Other"
                os.makedirs(os.path.join(out, kind), exist_ok=True)
                to, n = os.path.join(out, kind, f), 2
                while os.path.exists(to):
                    a, b = os.path.splitext(f)
                    to, n = os.path.join(out, kind, f"{a}-{n}{b}"), n + 1
                os.rename(os.path.join(base, f), to)
                counts[kind] = counts.get(kind, 0) + 1
        shutil.rmtree(d, ignore_errors=True)
    return counts


# ------------------------------------------------------------------ repair

def fsck_cmd(fs, dev, write, undo=None, spare=False):
    if fs in ("ext2", "ext3", "ext4"):
        return ["e2fsck", "-f", "-y" if write else "-n"] + (
            ["-b", "32768", "-B", "4096"] if spare else []) + (["-z", undo] if undo else []) + [dev]
    if fs in ("vfat", "msdos"):
        return ["fsck.fat", "-a" if write else "-n", dev]
    if fs == "exfat":
        return ["fsck.exfat", "-y" if write else "-n", dev]
    return None


def stream(job, cmd):
    p = job.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, text=True, errors="replace")
    n = 0
    for line in p.stdout:
        n += 1
        if n <= 400:
            job.log(line.rstrip())
    return p.wait()


def fsck(job, device, write):
    disk, part = find(device)
    if not part:
        raise Problem("Pick one of the partitions on the drive.")
    close_ours(part["name"])
    disk, part = find(device)
    fs = part["fstype"]
    if not fs:
        raise Problem("There's no file system to check here. Use Find deleted files, "
                      "or TestDisk if a whole partition went missing.")
    if not fsck_cmd(fs, device, False):
        raise Problem(f"NVMe Rescue can't repair {fs} partitions. You can still copy files off or make a rescue copy.")
    release(disk)
    if write and disk["readonly"]:
        raise Problem("This is a read-only copy, so it can't be repaired. Pick the real drive.")
    undo = None
    if write and fs.startswith("ext"):
        os.makedirs(STATE, exist_ok=True)
        undo = os.path.join(STATE, f"{part['uuid'] or part['name']}-{time.strftime('%Y%m%d-%H%M%S')}.e2undo")
    job.progress(None, "Repairing…" if write else "Checking (nothing is being changed)…")
    code = stream(job, fsck_cmd(fs, device, write, undo, part["damaged"]))
    for _ in range(3):                         # FAT often needs a second pass to settle
        if write and fs in ("vfat", "msdos") and code == 1:
            job.check()
            code = stream(job, fsck_cmd(fs, device, write)) or 0
    job.check()
    if not write:
        return {"clean": code == 0, "code": code}
    ok = code in (0, 1, 2)
    again = run(fsck_cmd(fs, device, False), 3600).returncode if ok else 1
    return {"clean": ok and again == 0, "code": code, "undo": undo if undo and os.path.exists(undo) else ""}


def check_fs(job, device="", **_):
    return fsck(job, device, False)


def repair(job, device="", **_):
    return fsck(job, device, True)


def last_undo(part):
    f = sorted(glob.glob(os.path.join(STATE, glob.escape(part["uuid"] or part["name"]) + "-*.e2undo")))
    return f[-1] if f else ""


def undo_repair(job, device="", **_):
    disk, part = find(device)
    f = last_undo(part) if part else ""
    if not f:
        raise Problem("There is no saved repair to undo for this partition.")
    release(disk)
    r = run(["e2undo", f, device], 600)
    if r.returncode:
        raise Problem("The repair couldn't be undone. That happens if the drive was used since then.\n\nDetails: "
                      + (r.stderr or r.stdout).strip())
    os.remove(f)
    return {}


# ----------------------------------------------------------------- checkup

def boot_file(name):
    for d in BOOT_DIRS:
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None


def read(path):
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def config_lines(text):
    return [l.split("#")[0].strip().replace(" ", "") for l in text.splitlines() if l.split("#")[0].strip()]


def finding(level, title, detail, fix=None):
    return {"level": level, "title": title, "detail": detail, "fix": fix}


def smart_findings(dev):
    need("smartctl", "smartmontools")
    r = run(["smartctl", "-j", "-a", dev], 60)
    try:
        j = json.loads(r.stdout)
    except ValueError:
        return [finding("warn", "No health report", "The drive didn't answer. " + r.stderr.strip())], {}
    return read_smart(j)


def read_smart(j):
    h = j.get("nvme_smart_health_information_log")
    ok = (j.get("smart_status") or {}).get("passed")
    out, facts = [], {}
    if not h:
        if ok is None:
            return [finding("warn", "No health report", "This drive or adapter doesn't share its health numbers.")], {}
        return [finding("good" if ok else "bad", "Drive says it's healthy" if ok else "Drive says it's failing",
                        "That's the drive's own self-check." if ok else "Make a rescue copy now.")], {}
    used, spare, limit = h.get("percentage_used", 0), h.get("available_spare", 100), h.get("available_spare_threshold", 10)
    temp, errs, warn = h.get("temperature", 0), h.get("media_errors", 0), h.get("critical_warning", 0)
    facts = {"Life used": f"{used}%", "Temperature": f"{temp} °C", "Spare blocks": f"{spare}%",
             "Read errors": f"{errs:,}", "Hours on": f"{h.get('power_on_hours', 0):,}",
             "Written": human(h.get("data_units_written", 0) * 512000),
             "Bad shutdowns": f"{h.get('unsafe_shutdowns', 0):,}"}
    if warn & ~2 or ok is False:
        why = []
        if warn & 1: why.append("it is running out of spare blocks")
        if warn & 4: why.append("it is no longer reliable")
        if warn & 8: why.append("it has locked itself to read-only")
        if warn & 16: why.append("its power backup failed")
        out.append(finding("bad", "The drive says it's failing",
                           ("The reason it gives: " + ", ".join(why) + ". " if why else "") +
                           "Make a rescue copy before doing anything else.", "goto:copy"))
    if errs:
        out.append(finding("bad", f"{errs:,} read errors", "Some data couldn't be read back correctly. "
                           "Make a rescue copy and plan to replace the drive.", "goto:copy"))
    if used >= 90:
        out.append(finding("warn", f"{used}% of its life is used", "It may keep working, but back it up and start shopping."))
    if spare <= limit and not warn & 1:
        out.append(finding("bad", "Almost no spare blocks left", "Back it up and replace it.", "goto:copy"))
    if temp >= 70 or warn & 2:
        out.append(finding("warn", f"Running hot ({temp} °C)", "Check the fan and the thermal pad. "
                           "A hot drive slows down and can drop off."))
    if not out:
        out.append(finding("good", "The drive is healthy", f"{used}% of its life used, {temp} °C, no read errors."))
    return out, facts


ERR_RX = re.compile(r"(nvme.*(timeout|reset|abort|error|failed|not ready|down|removing)|"
                    r"pcie.*(link down|link never|failed|bus error|aer)|aer:.*error|I/O error.*nvme)", re.I)


def checkup(job=None, device="", **_):
    out, facts = [], {}
    model = read(MODEL).strip("\0\n ")
    facts_pi = model or "Not a Raspberry Pi"
    cfgp = boot_file("config.txt")
    cfg = config_lines(read(cfgp)) if cfgp else []
    disks = scan()["disks"]
    nvmes = [d for d in disks if d["nvme"]]
    if device:
        disk, _p = find(device)
        if disk["image"]:
            out.append(finding("good", "This is a rescue copy", "Copies have no health numbers. The files on it are safe to use."))
        else:
            o, facts = smart_findings(disk["path"])
            out += o
            if disk["nvme"]:
                out += link_findings(disk["name"])
    if not nvmes:
        on = any(re.match(r"(dtparam=(pciex1(=on)?|nvme)$)", l) for l in cfg)
        r = run(["lspci", "-nn"])
        seen = [l for l in r.stdout.splitlines() if "Non-Volatile" in l or "NVMe" in l]
        if seen:
            out.append(finding("bad", "The Pi sees the drive, but it won't answer",
                               "This is usually power or the drive's sleep mode. Turn off its sleep mode, then restart.", "power_saving_off"))
        else:
            out.append(finding("bad", "No NVMe drive found",
                               "Turn the Pi off and unplug it. Reseat the flat PCIe ribbon at both ends, push the drive fully "
                               "into its slot and screw it down. Use the 27 W power supply. Also check the label: an M.2 SATA "
                               "drive looks the same but never works in a Pi 5 NVMe slot. The HAT test can find which part it is.",
                               "goto:hat"))
            if "Pi 5" in model and cfgp and not on:
                out.append(finding("warn", "The NVMe connector isn't switched on in settings",
                                   "Some boards need this setting before the Pi looks for a drive.", "enable_pcie"))
    gen3 = any(re.match(r"dtparam=pciex1_gen=3$", l) for l in cfg)
    errs = [l for l in run(["dmesg"]).stdout.splitlines() if ERR_RX.search(l)]
    if gen3:
        out.append(finding("warn" if not errs and nvmes else "bad", "The connection is set to Gen 3 speed",
                           "It's faster, but the Pi 5 isn't certified for it. If the drive drops out or won't show up, "
                           "go back to the normal speed.", "gen2"))
    if errs:
        fix = None if "default_ps_max_latency_us=0" in read("/proc/cmdline") else "power_saving_off"
        out.append(finding("warn", f"{len(errs)} drive or connection errors since the Pi started",
                           "Most recent: " + re.sub(r"^\[[^\]]*\]\s*", "", errs[-1])[:200], fix))
    r = run(["vcgencmd", "get_throttled"])
    m = re.search(r"0x([0-9a-f]+)", r.stdout)
    if m and int(m.group(1), 16) & 0x10001:
        out.append(finding("bad", "The Pi isn't getting enough power",
                           "Low power makes NVMe drives drop out and damages files. Use the official 27 W supply."))
    return {"findings": out, "facts": facts, "pi": facts_pi, "log": "\n".join(errs[-40:])}


def link_findings(name):
    base = os.path.realpath(f"/sys/class/block/{name}/device/device")
    sp = read(base + "/current_link_speed").strip()
    if not sp:
        return []
    gen = {"2.5": "1", "5.0": "2", "8.0": "3"}.get(sp.split()[0], "?")
    if gen == "1":
        return [finding("warn", "Connected at the slowest speed (Gen 1)", "Usually a ribbon cable that isn't seated straight.")]
    return [finding("good", f"Connected at Gen {gen}", "About 450 MB/s is normal for Gen 2 and 800 MB/s for Gen 3.")]


def backup_then_write(path, text):
    bak = f"{path}.nvme-rescue-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copyfile(path, bak)
    tmp = path + ".new"
    with open(tmp, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    os.sync()
    return bak


def apply_fix(job=None, fix="", **_):
    if fix in ("enable_pcie", "gen2"):
        p = boot_file("config.txt")
        if not p:
            raise Problem("Couldn't find the Pi's config.txt.")
        old = read(p)
        if fix == "enable_pcie":
            new = old.rstrip("\n") + "\n\n# Added by NVMe Rescue\n[all]\ndtparam=pciex1\n"
        else:
            new = re.sub(r"(?m)^(\s*dtparam\s*=\s*pciex1_gen\s*=\s*3.*)$", r"# \1   # turned off by NVMe Rescue", old)
    elif fix == "update_firmware":
        r = run(["rpi-eeprom-update", "-a"], 300)
        if r.returncode:
            raise Problem("The firmware couldn't be updated: " + (r.stderr or r.stdout).strip()[-300:])
        return {"backup": "", "reboot": True}
    elif fix == "power_saving_off":
        p = boot_file("cmdline.txt")
        if not p:
            raise Problem("Couldn't find the Pi's cmdline.txt.")
        old = read(p)
        words = [w for w in old.split() if not w.startswith(("nvme_core.default_ps_max_latency_us=", "pcie_aspm="))]
        if not any(w.startswith("root=") for w in words):
            raise Problem("The Pi's cmdline.txt looks wrong, so it was left alone.")
        new = " ".join(words + ["nvme_core.default_ps_max_latency_us=0", "pcie_aspm=off"]) + "\n"
    else:
        raise Problem("Unknown fix.")
    if new == old:
        raise Problem("That setting was already changed. Restart the Pi if you haven't yet.")
    return {"backup": backup_then_write(p, new), "reboot": True}


# ---------------------------------------------------------------- HAT test

VENDORS = {"144d": "Samsung", "15b7": "SanDisk / WD", "1e0f": "KIOXIA", "1987": "Phison", "126f": "Silicon Motion",
           "1c5c": "SK hynix", "1b21": "ASMedia switch", "1e60": "Hailo AI", "2646": "Kingston", "1cc1": "ADATA",
           "1bb1": "Seagate", "1e4b": "MAXIO", "c0a9": "Crucial", "1344": "Micron", "8086": "Intel", "1d97": "Lexar",
           "1e49": "YMTC", "1179": "Toshiba", "10ec": "Realtek"}


def pci_devices():
    out = []
    for p in sorted(glob.glob(os.path.join(PCI, "*:*:*"))):
        bits = os.path.basename(p).split(":")
        g = lambda f: read(os.path.join(p, f)).strip()
        cls = g("class")
        out.append({"domain": bits[0], "bus": bits[1], "cls": cls[2:6] if cls.startswith("0x") else "",
                    "vendor": g("vendor")[2:].lower(), "speed": g("current_link_speed")})
    return out


def kernel_log():
    return run(["dmesg"]).stdout.splitlines()


def hat_test(job=None, **_):
    """Works out how far the Pi gets on its PCIe connector: nothing, the HAT's chip, or the drive."""
    model = read(MODEL).strip("\0\n ")
    steps, auto = [], {"usb": any(d["usb"] and not d["system"] for d in scan()["disks"])}
    if "Raspberry Pi 500" in model and "Plus" not in model and "+" not in model:
        auto["state"] = "no_connector"
    elif not re.search(r"Raspberry Pi (5|500)|Compute Module 5", model):
        auto["state"] = "not_pi5"
    if auto.get("state"):
        return {"auto": auto, "steps": [finding("warn", "This Pi has no NVMe connector", (model or "This computer") +
                " can't take an NVMe HAT. Put the drive in a USB NVMe enclosure and pick it at the top instead.")]}
    steps.append(finding("good", model, "This Pi has a PCIe connector for NVMe HATs."))
    devs = pci_devices()
    inner = {d["domain"] for d in devs if d["vendor"] == "1de4"}          # the Pi's own RP1 chip
    ext = [d for d in devs if d["domain"] not in inner]
    below = [d for d in ext if d["bus"] != "00"]
    drives = [d for d in below if d["cls"] == "0108"]
    chips = [d for d in below if d["cls"] != "0108"]
    state = "drive" if drives else "chip" if chips else "nothing" if ext else "off"
    cfgp = boot_file("config.txt")
    cfg = config_lines(read(cfgp)) if cfgp else []
    on = any(re.match(r"dtparam=(pciex1(=on)?|nvme)$", l) for l in cfg)
    gen3 = any(re.match(r"dtparam=pciex1_gen=3$", l) for l in cfg)
    auto.update(state=state, connector_on=on or state != "off", gen3=gen3)
    if state == "off" and not on:
        steps.append(finding("warn", "The NVMe connector isn't switched on",
                             "Official HAT+ boards switch it on by themselves. Most others need this setting.", "enable_pcie"))
    else:
        steps.append(finding("good", "The NVMe connector is switched on", "The setting is there, or the HAT switched it on."))
    if gen3:
        steps.append(finding("warn", "The connection is forced to Gen 3", "It's the most common reason a link never comes up.", "gen2"))
    fw = run(["rpi-eeprom-update"], 60)
    if fw.returncode != 127:
        old = "UPDATE AVAILABLE" in fw.stdout.upper()
        auto["firmware_old"] = old
        cur = re.search(r"CURRENT:\s*([^(\n]+)", fw.stdout)
        steps.append(finding("warn" if old else "good", "Newer firmware is available" if old else "The firmware is up to date",
                             (f"This Pi has the version from {cur.group(1).strip()}. " if cur else "") +
                             ("Older firmware handles NVMe drives poorly." if old else ""), "update_firmware" if old else None))
    t = re.search(r"0x([0-9a-f]+)", run(["vcgencmd", "get_throttled"]).stdout)
    if t:
        auto["low_power"] = bool(int(t.group(1), 16) & 0x10001)
        steps.append(finding("bad", "The Pi isn't getting enough power", "An NVMe drive needs the official 27 W supply.")
                     if auto["low_power"] else finding("good", "Power is fine", "The Pi hasn't run short on power since it started."))
    name = lambda d: VENDORS.get(d["vendor"], "unknown maker")
    if state == "drive":
        d = drives[0]
        sp = {"2.5": "Gen 1", "5.0": "Gen 2", "8.0": "Gen 3"}.get(d["speed"].split(" ")[0], "")
        steps.append(finding("good", f"Found an NVMe drive ({name(d)})", "The HAT, cable and drive are all connected" +
                             (f", at {sp} speed." if sp else ".")))
    elif state == "chip":
        what = ", ".join(sorted({name(d) for d in chips}))
        steps.append(finding("warn", f"Found a chip on the HAT ({what}), but no drive",
                             "The ribbon cable and the board work. The drive isn't answering."))
    else:
        steps.append(finding("bad", "Nothing answered on the connector", "The Pi couldn't reach the HAT at all."))
    log = [l for l in kernel_log() if re.search(r"brcm-pcie|pcie", l, re.I) and re.search(r"link", l, re.I)]
    if log:
        last = re.sub(r"^\[[^\]]*\]\s*", "", log[-1])
        up = "link up" in last.lower()
        steps.append(finding("good" if up else "bad", "What the Pi logged when it started",
                             last[:200] + ("" if up else "\n\"Link down\" means it got no answer, usually because of the ribbon cable.")))
    if auto["usb"]:
        steps.append(finding("good", "A USB drive is plugged in", "If that's the NVMe drive in an enclosure, NVMe Rescue can read it: "
                             "pick it in the Drive list at the top."))
    return {"auto": auto, "steps": steps}


def hat_verdict(job=None, auto=None, answers=None, **_):
    """The part most likely at fault, from the test and the swap answers."""
    a, q = auto or {}, answers or {}
    st = a.get("state")
    v = lambda level, title, detail, fix=None: {"level": level, "title": title, "detail": detail, "fix": fix}
    if st in ("not_pi5", "no_connector"):
        return v("warn", "Use a USB enclosure", "This Pi has no NVMe connector. In a USB NVMe enclosure the drive shows up "
                 "like any USB drive.")
    if q.get("enclosure") == "dead":
        return v("bad", "Most likely: the drive has failed", "It doesn't show up in a USB enclosure either, so the HAT and "
                 "cable aren't the problem. Only a paid data recovery service can get files off it now.")
    if st == "drive":
        return v("good", "The hardware is fine", "The Pi can see the drive. If it still isn't in the Drive list, it's a "
                 "software problem, and Check the drive can fix the usual ones.", "goto:check")
    if a.get("low_power"):
        return v("bad", "Fix the power first", "The Pi has run short on power, which stops NVMe drives from starting. "
                 "Use the official 27 W supply, restart and run the test again.")
    if st == "chip":
        if q.get("enclosure") == "works":
            return v("warn", "Most likely: how the drive sits in the slot", "The board, cable and drive all work on their own. "
                     "Take the drive out, push it fully in and screw it down. Try the other slot if there is one. Some drives "
                     "just don't get on with the Pi: a Samsung is a safe bet.")
        return v("warn", "Most likely: the drive", "The ribbon cable and the HAT's chip answer, but no drive does. Reseat the "
                 "drive, then test it in a USB enclosure to be sure.")
    if st == "off" and not a.get("connector_on"):
        return v("warn", "First: switch the connector on", "The Pi isn't looking for a HAT yet. Switch it on, restart and run "
                 "the test again.", "enable_pcie")
    if a.get("gen3"):
        return v("warn", "First: go back to normal speed", "Gen 3 is the most common reason the link never comes up. Change it, "
                 "restart and run the test again.", "gen2")
    if a.get("firmware_old"):
        return v("warn", "First: update the Pi's firmware", "Older firmware handles NVMe drives poorly. Update, restart and "
                 "run the test again.", "update_firmware")
    if q.get("cable") == "same":
        if q.get("led") == "off":
            return v("bad", "Most likely: the HAT", "Its light stays off even with a new cable, so it isn't getting power. "
                     "If it takes power through pogo pins or the GPIO pins, check those are touching. Otherwise the HAT has failed.")
        if q.get("enclosure") == "works":
            return v("bad", "Most likely: the HAT", "The drive works and a new cable didn't help. Try the HAT on another Pi 5 "
                     "to be sure. If it works there, the Pi's own connector is the problem.")
        return v("bad", "The HAT or the drive", "A new cable didn't help. Test the drive in a USB enclosure: if it shows up "
                 "there, the HAT is the problem.")
    if q.get("cable") == "fixed":
        return v("good", "It was the ribbon cable", "Keep the new one in. Run the test again to confirm.")
    return v("bad", "Most likely: the ribbon cable", "The Pi got no answer from the connector at all, and a creased or loose "
             "ribbon cable is the usual cause. Turn the Pi off, reseat the cable at both ends, the right way round with the "
             "latches fully closed. If that doesn't do it, try a new cable (a few dollars).")


def rescan(job=None, **_):
    """Asks the Pi to look for new PCIe devices without restarting."""
    before = len([d for d in scan()["disks"] if d["nvme"]])
    try:
        with open("/sys/bus/pci/rescan", "w") as f:
            f.write("1")
    except OSError as e:
        raise Problem(f"The Pi couldn't look again ({e.strerror}). Restart it instead.")
    time.sleep(3)
    run(["udevadm", "settle"], 15)
    return {"before": before, "found": len([d for d in scan()["disks"] if d["nvme"]])}


# -------------------------------------------------------------- start-up

ORDERS = {"sd": "0xf461", "nvme": "0xf416"}


def boot_order():
    r = run(["rpi-eeprom-config"], 30)
    m = re.search(r"(?mi)^BOOT_ORDER=0x([0-9a-f]+)", r.stdout)
    if not m:
        return {"known": False, "text": ""}
    names = {"1": "SD card", "2": "Network", "3": "Recovery", "4": "USB", "6": "NVMe", "7": "Web"}
    seq = [names[c] for c in reversed(m.group(1).lower()) if c in names]
    return {"known": True, "text": ", then ".join(seq), "nvme": "6" in m.group(1), "first": seq[0] if seq else ""}


def set_boot_order(job=None, order="", **_):
    if order not in ORDERS:
        raise Problem("Unknown start-up order.")
    r = run(["rpi-eeprom-config"], 30)
    if r.returncode or not r.stdout.strip():
        raise Problem("Couldn't read the Pi's start-up settings. This only works on a Raspberry Pi 4 or 5.")
    line = "BOOT_ORDER=" + ORDERS[order]
    text, n = re.subn(r"(?mi)^BOOT_ORDER=.*$", line, r.stdout)
    if not n:
        text = text.rstrip("\n") + "\n[all]\n" + line + "\n"
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, f"bootloader-before-{time.strftime('%Y%m%d-%H%M%S')}.txt"), "w") as f:
        f.write(r.stdout)
    new = os.path.join(STATE, "bootloader-new.txt")
    with open(new, "w") as f:
        f.write(text)
    r = run(["rpi-eeprom-config", "--apply", new], 120)
    if r.returncode:
        raise Problem("The Pi refused the new start-up order: " + (r.stderr or r.stdout).strip()[-300:])
    return {"reboot": True}


def boot_parts(disk):
    b = next((p for p in disk["parts"] if p["fstype"] == "vfat"), None)
    r = next((p for p in disk["parts"] if p["fstype"] in ("ext4", "btrfs")), None)
    return b, r


def boot_check(job=None, device="", **_):
    disk, _p = find(device)
    out, order = [], boot_order()
    if order["known"]:
        if not order["nvme"]:
            out.append(finding("bad", "The Pi never tries the NVMe drive", "It looks at: " + order["text"] + ".", "order:nvme"))
        else:
            out.append(finding("good", "Start-up order", order["text"] + "."))
    b, r = boot_parts(disk)
    if not b:
        out.append(finding("bad", "No start-up partition on this drive",
                           "A Pi drive has a small FAT partition with the start-up files. If it used to be there, try "
                           "TestDisk on the Repair page. Otherwise copy the files off and reinstall with Raspberry Pi Imager."))
    if not r:
        out.append(finding("bad", "No system partition found on this drive",
                           "The main Linux partition is missing or unreadable. Try Repair, or Find deleted files."))
    cmd = fstab = ""
    if b:
        try:
            root = open_volume(device=b["path"])["root"]
            have = set(os.listdir(root))
            for need_, why in (("config.txt", "the settings file"), ("cmdline.txt", "the file that says where Linux is")):
                f = os.path.join(root, need_)
                if need_ not in have or os.path.getsize(f) == 0:
                    out.append(finding("bad", f"{need_} is missing or empty", f"That's {why}. The Pi can't start without it."))
            if not have & {"kernel_2712.img", "kernel8.img"}:
                out.append(finding("bad", "The Linux kernel file is missing", "Reinstall the system after copying your files off."))
            elif "bcm2712-rpi-5-b.dtb" not in have:
                out.append(finding("warn", "Made for an older Pi", "There are no Pi 5 start-up files. This system may be too old for a Pi 5."))
            cmd = read(os.path.join(root, "cmdline.txt"))
        except (Problem, OSError) as e:
            out.append(finding("bad", "The start-up partition can't be read", str(e) + "\nTry Repair on it.", "goto:repair"))
    if r:
        try:
            root = open_volume(device=r["path"])["root"]
            fstab = read(os.path.join(root, "etc/fstab"))
            if not (os.path.lexists(os.path.join(root, "sbin")) and os.path.isdir(os.path.join(root, "etc"))):
                out.append(finding("bad", "The system partition is missing system files", "Copy your files off, then reinstall."))
            u = shutil.disk_usage(root)
            if u.free < 100 * 10**6:
                out.append(finding("warn", "The drive is full", f"Only {human(u.free)} is free. A full drive can stop the desktop from starting."))
        except (Problem, OSError) as e:
            out.append(finding("bad", "The system partition can't be read", str(e), "goto:repair"))
    if b and r and cmd:
        if new_ids(cmd, fstab, b, r) != (cmd, fstab):
            out.append(finding("bad", "The start-up files point at a different drive",
                               "This happens after copying a system from one drive to another. "
                               "NVMe Rescue can point them back at this drive.",
                               None if disk["readonly"] else "boot_ids"))
        elif "root=" in cmd:
            out.append(finding("good", "Start-up files point at this drive", "cmdline.txt and fstab match."))
        else:
            out.append(finding("bad", "cmdline.txt doesn't say where Linux is", "The root= setting is missing."))
    for p in (b, r):
        if p:
            close_ours(p["name"])
    if not any(f["level"] != "good" for f in out):
        out.append(finding("good", "Nothing wrong found", "If it still won't start, run Repair on both partitions, then check the cable and power."))
    return {"findings": out, "order": order}


def new_ids(cmd, fstab, b, r):
    """What cmdline.txt and fstab should say. Only PARTUUID entries are touched."""
    if r["partuuid"]:
        cmd = re.sub(r"root=PARTUUID=[0-9A-Fa-f-]+",
                     lambda m: m.group(0) if m.group(0)[14:].lower() == r["partuuid"] else "root=PARTUUID=" + r["partuuid"], cmd)
    out = []
    for line in fstab.splitlines(keepends=True):
        m = re.match(r"PARTUUID=([0-9A-Fa-f-]+)(\s+)(/\S*)", line)
        if m:
            p = r if m.group(3) == "/" else b if m.group(3) in ("/boot", "/boot/firmware") else None
            if p and p["partuuid"] and m.group(1).lower() != p["partuuid"]:
                line = "PARTUUID=" + p["partuuid"] + line[m.end(1):]
        out.append(line)
    return cmd, "".join(out)


def fix_boot_ids(job=None, device="", **_):
    disk, _p = find(device)
    if disk["readonly"]:
        raise Problem("This is a read-only copy. Pick the real drive.")
    release(disk)
    b, r = boot_parts(disk)
    if not (b and r):
        raise Problem("This drive doesn't have both start-up and system partitions.")
    dirs, saved = {}, []
    try:
        for k, p in (("b", b), ("r", r)):
            close_ours(p["name"])
            dirs[k] = os.path.join(RUN, "mnt", p["name"])
            os.makedirs(dirs[k], exist_ok=True)
            m = run(["mount", "-o", "rw,nosuid,nodev,noexec", p["path"], dirs[k]], 120)
            if m.returncode:
                raise Problem("Couldn't open the drive for changes. Run Repair first.\n\nDetails: " + m.stderr.strip())
        cp, fp = os.path.join(dirs["b"], "cmdline.txt"), os.path.join(dirs["r"], "etc/fstab")
        if os.path.islink(fp) or os.path.islink(os.path.dirname(fp)):
            raise Problem("The fstab file on this drive isn't a normal file, so it was left alone.")
        old = read(cp), read(fp)
        new = new_ids(*old, b, r)
        for path, o, n in ((cp, old[0], new[0]), (fp, old[1], new[1])):
            if o != n:
                saved.append(os.path.basename(backup_then_write(path, n)))
    finally:
        for p in (b, r):
            close_ours(p["name"])
    return {"backups": saved}


# -------------------------------------------------------------------- main

COMMANDS = {f.__name__: f for f in (scan, checkup, hat_test, hat_verdict, rescan, apply_fix, open_volume, list_dir, copy_files, make_image,
                                    attach_image, detach_image, undelete, check_fs, repair, undo_repair,
                                    boot_check, fix_boot_ids, set_boot_order)}
HEAVY = {"copy_files", "make_image", "undelete", "check_fs", "repair", "undo_repair", "fix_boot_ids", "boot_check"}


def main():
    if os.geteuid():
        print(json.dumps({"event": "fatal", "text": "The engine has to run as root."}), flush=True)
        return 1
    os.makedirs(os.path.join(RUN, "mnt"), exist_ok=True)
    close_ours()
    lock, jobs, heavy = threading.Lock(), {}, threading.Lock()

    def send(o):
        with lock:
            try:
                sys.stdout.write(json.dumps(o) + "\n")
                sys.stdout.flush()
            except (BrokenPipeError, ValueError):
                pass

    def work(job, cmd, args):
        got = False
        try:
            if cmd in HEAVY:
                got = heavy.acquire(blocking=False)
                if not got:
                    raise Problem("Another job is still running. Wait for it to finish or press Stop.")
            send({"id": job.id, "event": "done", "result": COMMANDS[cmd](job=job, **args)})
        except Cancelled:
            send({"id": job.id, "event": "cancelled"})
        except Problem as e:
            send({"id": job.id, "event": "error", "text": str(e)})
        except Exception as e:
            send({"id": job.id, "event": "error", "text": f"Something unexpected went wrong ({type(e).__name__}: {e})"})
        finally:
            if got:
                heavy.release()
            jobs.pop(job.id, None)

    send({"event": "ready"})
    for line in sys.stdin:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("cmd") == "cancel":
            j = jobs.get(m.get("id"))
            if j:
                j.cancel()
        elif m.get("cmd") in COMMANDS:
            j = jobs[m["id"]] = Job(m["id"], send)
            threading.Thread(target=work, args=(j, m["cmd"], m.get("args") or {}), daemon=True).start()
    busy = list(jobs.values())
    for j in busy:
        j.cancel()
    for j in busy:
        if j.proc:
            try:
                j.proc.wait(15)
            except subprocess.TimeoutExpired:
                j.proc.kill()
    close_ours()
    return 0


if __name__ == "__main__":
    sys.exit(main())
