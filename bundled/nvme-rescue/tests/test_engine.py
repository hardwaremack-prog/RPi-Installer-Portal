"""End-to-end tests on throwaway disk images. Run as root: sudo python3 tests/test_engine.py"""
import hashlib, os, random, shutil, subprocess, sys, tempfile, time, unittest
os.environ["NVME_RESCUE_TEST_LOOP"] = "1"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import nvme_rescue_helper as H

def sh(c):
    return subprocess.run(c, shell=True, check=True, capture_output=True, text=True).stdout.strip()

if "vfat" not in open("/proc/filesystems").read() and subprocess.run("modprobe vfat", shell=True, capture_output=True).returncode:
    # This kernel can't mount FAT (CI containers). Stand in an ext4 boot partition that reports itself as vfat.
    BOOTFMT = "mkfs.ext4 -q -L bootfs"
    _scan, _run = H.scan, H.run
    def scan(job=None, **k):
        r = _scan()
        for d in r["disks"]:
            for q in d["parts"]:
                if q["label"] == "bootfs": q["fstype"] = "vfat"
        return r
    H.scan = scan
    H.run = lambda a, *r, **k: _run(["ext4" if x == "vfat" else x for x in a], *r, **k)
else:
    BOOTFMT = "mkfs.vfat -n bootfs"

def jpg(i):
    from PIL import Image
    import io
    random.seed(i); b = io.BytesIO()
    Image.frombytes("RGB", (200, 150), random.randbytes(90000)).resize((800, 600)).save(b, "JPEG", quality=92)
    return b.getvalue()

class Rescue(unittest.TestCase):
    @classmethod
    def setUpClass(c):
        H.STATE = tempfile.mkdtemp(); H.RUN = tempfile.mkdtemp()

    def setUp(s):
        s.t = tempfile.mkdtemp(dir="/var/tmp"); s.out = s.t + "/out"; os.mkdir(s.out)
        s.raw = s.t + "/fake.disk"
        sh(f"truncate -s 420M {s.raw}; printf 'label: dos\nlabel-id: 0xabcd1234\n,64M,c\n,,83\n' | sfdisk -q {s.raw}")
        s.dev = sh(f"losetup -fP --show {s.raw}")
        if not os.path.exists("/sys/block/" + os.path.basename(s.dev) + "/" + os.path.basename(s.dev) + "p1"):
            sh(f"partx -a {s.dev}")                                 # kernels without DOS partition support
        s.b, s.r = s.dev + "p1", s.dev + "p2"
        for i, p in ((1, s.b), (2, s.r)):
            if not os.path.exists(p):
                n = os.path.basename(s.dev)
                mj, mn = open(f"/sys/block/{n}/{n}p{i}/dev").read().split(":")
                os.mknod(p, 0o60660, os.makedev(int(mj), int(mn)))
        sh(f"{BOOTFMT} {s.b}; mkfs.ext4 -q -b 4096 -L rootfs {s.r}")
        s.m = s.t + "/m"; os.mkdir(s.m)
        s.events = []; s.job = H.Job(1, s.events.append)
        sh(f"mount {s.b} {s.m}")
        for f in ("config.txt", "kernel_2712.img", "bcm2712-rpi-5-b.dtb"): open(f"{s.m}/{f}", "w").write("x")
        open(f"{s.m}/cmdline.txt", "w").write("console=tty1 root=PARTUUID=abcd1234-02 rootfstype=ext4 rootwait\n")
        sh(f"umount {s.m}; mount {s.r} {s.m}; mkdir -p {s.m}/etc {s.m}/usr/sbin {s.m}/home/kid/Pictures; ln -s usr/sbin {s.m}/sbin")
        open(f"{s.m}/etc/fstab", "w").write("proc /proc proc defaults 0 0\nPARTUUID=abcd1234-01  /boot/firmware  vfat  defaults  0  2\n"
                                            "PARTUUID=abcd1234-02  /  ext4  defaults,noatime  0  1\n")
        s.pics = {f"pic {i}.jpg": jpg(i) for i in range(6)}
        for n, d in s.pics.items(): open(f"{s.m}/home/kid/Pictures/{n}", "wb").write(d)
        os.symlink("/etc", f"{s.m}/home/kid/sneaky")
        sh(f"sync; umount {s.m}")

    def tearDown(s):
        H.close_ours(); subprocess.run(["umount", s.m], capture_output=True)
        for l, x in H.attached_images().items():
            if (x.get("back-file") or "").startswith(s.t): subprocess.run(["losetup", "-d", l])
        for p in (s.b, s.r):
            if os.path.exists(p): os.unlink(p)
        shutil.rmtree(s.t, ignore_errors=True)

    def sum(s): return hashlib.sha256(open(s.raw, "rb").read()).hexdigest()

    def test_scan(s):
        d, _ = H.find(s.dev)
        self = s
        self.assertEqual([p["fstype"] for p in d["parts"]], ["vfat", "ext4"])
        self.assertEqual(d["parts"][1]["partuuid"], "abcd1234-02"); self.assertFalse(d["system"])
        with self.assertRaises(H.Problem): H.find("/etc/passwd")

    def test_copy_files_never_writes(s):
        before = s.sum()
        v = H.open_volume(device=s.r)
        rows = H.list_dir(root=v["root"], rel="home/kid")["rows"]
        s.assertEqual([r["name"] for r in rows], ["Pictures", "sneaky"])
        for bad in ("../..", "home/kid/sneaky"):
            with s.assertRaises(H.Problem): H.list_dir(root=v["root"], rel=bad)
        r = H.copy_files(s.job, s.r, v["root"], ["home/kid"], s.out)
        for n, d in s.pics.items():
            s.assertEqual(open(f"{r['folder']}/home/kid/Pictures/{n}", "rb").read(), d)
        s.assertEqual(r["skipped"], 0)
        H.close_ours(); s.assertEqual(before, s.sum())

    def test_refuses_saving_onto_same_drive(s):
        sh(f"mount {s.r} {s.m}")
        d, _ = H.find(s.r)
        with s.assertRaisesRegex(H.Problem, "same drive"): H.check_dest(s.m + "/home", d)
        with s.assertRaisesRegex(H.Problem, "same drive"): H.undelete(s.job, s.r, s.m + "/home", ["photos"])

    def test_image_resume_and_attach(s):
        before = s.sum()
        r = H.make_image(s.job, s.dev, s.out)
        s.assertEqual(r["missing"], 0); s.assertEqual(hashlib.sha256(open(r["image"], "rb").read()).hexdigest(), before)
        s.assertTrue(any(e.get("pct") for e in s.events if e["event"] == "progress"), s.events)
        s.assertTrue(H.make_image(s.job, s.dev, s.out)["resumed"])
        dev = H.attach_image(path=r["image"])["device"]
        s.assertTrue(H.find(dev)[0]["readonly"])
        H.detach_image(device=dev); s.assertEqual(before, s.sum())

    def test_undelete(s):
        sh(f"mount {s.r} {s.m}; rm {s.m}/home/kid/Pictures/*; sync; umount {s.m}")
        before = s.sum()
        r = H.undelete(s.job, s.r, s.out, ["photos"])
        got = {hashlib.sha256(open(os.path.join(b, f), "rb").read()).hexdigest() for b, _d, fs in os.walk(r["folder"]) for f in fs}
        want = {hashlib.sha256(d).hexdigest() for d in s.pics.values()}
        s.assertEqual(want & got, want, r); s.assertEqual(r["counts"]["Photos"], 6); s.assertEqual(before, s.sum())

    def test_repair_smashed_header_and_undo(s):
        sh(f"dd if=/dev/zero of={s.r} bs=4096 count=1 conv=notrunc,fsync"); before = s.sum()
        s.assertTrue(H.find(s.r)[1]["damaged"])
        v = H.open_volume(device=s.r)                                # readable through the spare header
        s.assertIn("home", [x["name"] for x in H.list_dir(root=v["root"])["rows"]])
        s.assertFalse(H.check_fs(s.job, s.r)["clean"]); s.assertEqual(before, s.sum())
        r = H.repair(s.job, s.r); s.assertTrue(r["clean"], (r, s.events[-9:]))
        sh(f"mount {s.r} {s.m}"); s.assertEqual(open(f"{s.m}/home/kid/Pictures/pic 1.jpg", "rb").read(), s.pics["pic 1.jpg"]); sh(f"umount {s.m}")

    def test_undo(s):
        sh(f"debugfs -w -R 'clri /home/kid/Pictures' {s.r}"); sh("sync")
        damaged = sh(f"sha256sum {s.r}")
        r = H.repair(s.job, s.r); s.assertTrue(r["clean"] and r["undo"], r)
        s.assertNotEqual(damaged, sh(f"sha256sum {s.r}"))
        H.undo_repair(s.job, s.r); s.assertFalse(H.check_fs(s.job, s.r)["clean"])

    def test_boot_ids(s):
        s.assertFalse([f for f in H.boot_check(device=s.dev)["findings"] if f["level"] != "good"])
        sh(f"mount {s.b} {s.m}; sed -i s/abcd1234/99999999/ {s.m}/cmdline.txt; umount {s.m}; mount {s.r} {s.m}; sed -i s/abcd1234/99999999/ {s.m}/etc/fstab; umount {s.m}")
        s.assertIn("boot_ids", [f["fix"] for f in H.boot_check(device=s.dev)["findings"]])
        s.assertEqual(len(H.fix_boot_ids(device=s.dev)["backups"]), 2)
        s.assertFalse([f for f in H.boot_check(device=s.dev)["findings"] if f["level"] != "good"])

    def test_fat_repair(s):
        sh(f"mkfs.vfat -F 32 -n X {s.b}; dd if=/dev/urandom of={s.b} bs=512 seek=40 count=2 conv=notrunc,fsync")
        s.assertFalse(H.check_fs(s.job, s.b)["clean"])
        r = H.repair(s.job, s.b); s.assertTrue(r["clean"], (r, s.events[-9:]))

    def test_settings_fixes(s):
        H.BOOT_DIRS = [s.t]; c, k = s.t + "/config.txt", s.t + "/cmdline.txt"
        open(c, "w").write("[all]\ndtparam=pciex1_gen=3\n"); open(k, "w").write("root=PARTUUID=a-02 rootwait\n")
        H.apply_fix(fix="gen2"); s.assertNotIn("dtparam=pciex1_gen=3", H.config_lines(open(c).read()))
        H.apply_fix(fix="enable_pcie"); s.assertIn("dtparam=pciex1", H.config_lines(open(c).read()))
        H.apply_fix(fix="power_saving_off"); H_ = open(k).read()
        s.assertEqual(H_, "root=PARTUUID=a-02 rootwait nvme_core.default_ps_max_latency_us=0 pcie_aspm=off\n")
        with s.assertRaises(H.Problem): H.apply_fix(fix="power_saving_off")

    def test_smart(s):
        def j(**k): return {"smart_status": {"passed": not k.get("critical_warning")}, "nvme_smart_health_information_log":
            dict(critical_warning=0, temperature=41, available_spare=100, available_spare_threshold=10, percentage_used=3, media_errors=0) | k}
        s.assertEqual(H.read_smart(j())[0][0]["level"], "good")
        s.assertEqual(H.read_smart(j(critical_warning=8))[0][0]["level"], "bad")
        s.assertEqual(H.read_smart(j(media_errors=12))[0][0]["fix"], "goto:copy")
        s.assertEqual(H.read_smart(j(temperature=78))[0][0]["level"], "warn")

class HatTest(unittest.TestCase):
    def setUp(s):
        s.t = tempfile.mkdtemp(); H.PCI = s.t + "/pci"; H.MODEL = s.t + "/model"; os.mkdir(H.PCI)
        open(H.MODEL, "w").write("Raspberry Pi 5 Model B Rev 1.0\0")
        H.BOOT_DIRS = [s.t]; open(s.t + "/config.txt", "w").write("[all]\n")
        H.kernel_log = lambda: []
        s.dev("0001:00:00.0", "0x060400", "0x14e4"); s.dev("0001:01:00.0", "0x020000", "0x1de4")   # the Pi's own RP1

    def tearDown(s):
        shutil.rmtree(s.t)

    def dev(s, addr, cls, ven, speed=""):
        d = os.path.join(H.PCI, addr); os.mkdir(d)
        for k, v in (("class", cls), ("vendor", ven), ("current_link_speed", speed)): open(f"{d}/{k}", "w").write(v + "\n")

    def state(s):
        r = H.hat_test(); return r["auto"]["state"], r

    def test_states(s):
        s.assertEqual(s.state()[0], "off")
        s.assertEqual(H.hat_verdict(auto=s.state()[1]["auto"])["fix"], "enable_pcie")
        s.dev("0000:00:00.0", "0x060400", "0x14e4"); s.assertEqual(s.state()[0], "nothing")
        s.dev("0000:01:00.0", "0x060400", "0x1b21"); st, r = s.state(); s.assertEqual(st, "chip")
        s.assertIn("ASMedia", " ".join(f["title"] for f in r["steps"]))
        s.dev("0000:02:00.0", "0x010802", "0x144d", "5.0 GT/s PCIe"); st, r = s.state(); s.assertEqual(st, "drive")
        s.assertIn("Samsung", " ".join(f["title"] for f in r["steps"]))

    def test_verdicts(s):
        V = lambda st, q={}, **a: H.hat_verdict(auto={"state": st, "connector_on": True, **a}, answers=q)["title"]
        s.assertIn("ribbon cable", V("nothing"))
        s.assertIn("normal speed", V("nothing", gen3=True))
        s.assertIn("firmware", V("nothing", firmware_old=True))
        s.assertIn("power", V("nothing", low_power=True))
        s.assertIn("HAT", V("nothing", {"cable": "same", "enclosure": "works"}))
        s.assertIn("HAT", V("nothing", {"cable": "same", "led": "off"}))
        s.assertIn("failed", V("nothing", {"enclosure": "dead"}))
        s.assertIn("drive", V("chip"))
        s.assertIn("slot", V("chip", {"enclosure": "works"}))
        s.assertEqual(V("drive"), "The hardware is fine")

    def test_pi_500_has_no_connector(s):
        open(H.MODEL, "w").write("Raspberry Pi 500 Rev 1.0\0"); s.assertEqual(s.state()[0], "no_connector")

    def test_link_down_is_reported(s):
        H.kernel_log = lambda: ["[    1.2] brcm-pcie 1000110000.pcie: link down"]
        s.assertEqual(s.state()[1]["steps"][-1]["level"], "bad")


if __name__ == "__main__":
    unittest.main(warnings="ignore")
