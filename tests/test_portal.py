"""Quick checks that need no Pi and no internet:  python3 -m unittest discover tests"""
import json, os, pathlib, sys, tempfile, unittest, urllib.parse, urllib.request
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import portal


class Catalog(unittest.TestCase):
    cat = portal.catalog()

    def test_every_item_is_complete(self):
        cats = {c["id"] for c in self.cat["categories"]}
        for i in self.cat["items"]:
            with self.subTest(i["id"]):
                self.assertIn(i["cat"], cats)
                self.assertTrue((ROOT / "thumbs" / f"{i['id']}.jpg").exists() and (ROOT / "icons" / f"{i['id']}.png").exists())
                need = {"html": "entry", "run": "cmd", "script": "script", "link": "url", "shelf": "port"}[i["kind"]]
                self.assertIn(need, i)
                self.assertEqual(set(i["fit"]), {"4", "5"})

    def test_ids_are_unique(self):
        ids = [i["id"] for i in self.cat["items"]]
        self.assertEqual(len(ids), len(set(ids)))


class Files(unittest.TestCase):
    def test_update_keeps_changed_settings_and_saved_work(self):
        with tempfile.TemporaryDirectory() as t:
            d = pathlib.Path(t)
            old, _ = portal.lay_down({"a.py": (b"1", False), "conf.json": (b"{}", False), "gone.py": (b"x", False)}, d, {})
            (d / "conf.json").write_text('{"mine":1}'); (d / "save.dat").write_text("work")
            new, kept = portal.lay_down({"a.py": (b"2", False), "conf.json": (b'{"new":1}', False)}, d, old)
            self.assertEqual((d / "a.py").read_text(), "2")
            self.assertEqual(json.loads((d / "conf.json").read_text()), {"mine": 1})
            self.assertEqual(kept, ["conf.json"])
            self.assertTrue((d / "save.dat").exists())
            self.assertFalse((d / "gone.py").exists())

    def test_bad_paths_are_refused(self):
        for p in ("../x", "/etc/passwd", "a/../../b"):
            with self.assertRaises(RuntimeError):
                portal.safe_rel(p)


class Plan(unittest.TestCase):
    def test_speed_without_task_manager_is_skipped(self):
        portal.board = lambda: {"family": "4", "desktop": True, "nvme": False}
        portal.tm_version = lambda f: ""
        j = portal.plan_job(portal.catalog(), {"apps": ["sim-fish", "overdrive", "nope"], "taskmgr": {"cpu": 3}})
        ids = [s["id"] for s in j.steps]
        self.assertIn("sim-fish", ids)
        self.assertNotIn("overdrive", ids)      # Pi 5 family only
        self.assertNotIn("speed", ids)

    def test_update_all_adds_launch_fixer_once_and_only_on_desktops(self):
        st = {"apps": {"sim-fish": {}}, "profile": "workstation"}; portal.tm_version = lambda f: ""
        old = portal.load_state; portal.load_state = lambda: st
        self.addCleanup(setattr, portal, "load_state", old)
        def ids(desktop=True):
            portal.board = lambda: {"family": "5", "desktop": desktop, "nvme": False}
            return [s["id"] for s in portal.update_job(portal.catalog()).steps]
        self.assertEqual(ids().count("launch-fixer"), 1); self.assertNotIn("stuntcopter", ids())
        self.assertNotIn("launch-fixer", ids(desktop=False))
        st["apps"]["launch-fixer"] = {}; self.assertEqual(ids().count("launch-fixer"), 1)
        st["apps"].pop("launch-fixer"); st["profile"] = "server"; self.assertNotIn("launch-fixer", ids())

    def test_update_all_adds_unreal_tournament_unless_it_was_removed(self):
        st = {"apps": {}, "profile": "workstation", "removed": []}; portal.tm_version = lambda f: ""
        portal.board = lambda: {"family": "5", "desktop": True, "nvme": False}
        old = portal.load_state; portal.load_state = lambda: st
        self.addCleanup(setattr, portal, "load_state", old)
        ids = lambda: [s["id"] for s in portal.update_job(portal.catalog()).steps]
        self.assertEqual(ids().count("unreal-tournament"), 1)
        st["removed"].append("unreal-tournament"); self.assertNotIn("unreal-tournament", ids())

    def test_launch_fixer_comes_with_the_portal_and_updates_when_its_files_change(self):
        it = portal.catalog()["by"]["launch-fixer"]
        files = portal.builtin_files(it); sha = portal.builtin_sha(it)
        self.assertIn("install.sh", files); self.assertTrue(files["install.sh"][1])
        compile(files["launch-fixer.py"][0], "launch-fixer.py", "exec")
        st = {"apps": {"launch-fixer": {"sha": "0" * 40}}, "profile": "workstation"}
        old = portal.load_state; portal.load_state = lambda: st; self.addCleanup(setattr, portal, "load_state", old)
        self.assertEqual(portal.check_updates(portal.catalog())["apps"], ["launch-fixer"])
        st["apps"]["launch-fixer"]["sha"] = sha
        self.assertEqual(portal.check_updates(portal.catalog())["apps"], [])

    def test_update_all_adds_nvme_rescue_on_a_pi_5_only(self):
        st = {"apps": {}, "profile": "workstation", "removed": []}; portal.tm_version = lambda f: ""
        old = portal.load_state; portal.load_state = lambda: st
        self.addCleanup(setattr, portal, "load_state", old)
        def ids(fam):
            portal.board = lambda: {"family": fam, "desktop": True, "nvme": False}
            return [s["id"] for s in portal.update_job(portal.catalog()).steps]
        self.assertEqual(ids("5").count("nvme-rescue"), 1); self.assertNotIn("nvme-rescue", ids("4"))
        files = portal.builtin_files(portal.catalog()["by"]["nvme-rescue"])
        self.assertEqual(set(files), {"install.sh", "nvme-rescue.desktop", "nvme-rescue.png", "nvme-rescue-48.png", "nvme_rescue.py", "nvme_rescue_helper.py"})
        for f in ("nvme_rescue.py", "nvme_rescue_helper.py"): compile(files[f][0], f, "exec")

    def test_clock_settings_uses_the_name_the_clock_reads(self):
        import importlib.util, tempfile
        try: import tkinter
        except ImportError: self.skipTest("no tkinter here")
        sp = importlib.util.spec_from_file_location("cs", ROOT / "bundled/clock-settings/clock-settings.py")
        cs = importlib.util.module_from_spec(sp); sp.loader.exec_module(cs)
        with tempfile.TemporaryDirectory() as d:
            cs.CONF = pathlib.Path(d) / "wf-panel-pi.ini"
            cs.CONF.write_text("[panel]\nposition=top\n\n[clock]\nanalogue=true\nformat=%H:%M:%S\n")
            cs.repair()                                     # what the first version saved goes where it counts
            self.assertEqual(cs.read_key(cs.CONF, "clock", "time_format"), "%H:%M:%S")
            self.assertIsNone(cs.read_key(cs.CONF, "clock", "format"))
            self.assertEqual(cs.read_key(cs.CONF, "clock", "analogue"), "false")
            cs.write("%-I:%M %p"); text = cs.CONF.read_text()
            self.assertEqual((cs.current(), text.count("[clock]"), text.count("[panel]"), "position=top" in text), ("%-I:%M %p", 1, 1, True))

    def test_the_free_games_are_offered(self):
        for n in ("openarena", "luanti"):
            i = portal.catalog()["by"][n]
            self.assertIn("play.sh", portal.builtin_files(i)); self.assertIn(n, i["apt"])
            for f in (f"icons/{n}.png", f"thumbs/{n}.jpg"): self.assertTrue((ROOT / f).is_file(), f)

    def test_check_boxes_go_on_and_off_without_touching_other_settings(self):
        ns = {"__name__": "x"}; exec(compile((ROOT / "bundled/tidy-files/tidy-checks").read_text(), "tidy-checks", "exec"), ns)
        for ch, before in ((ns["change_env"], "XKB_DEFAULT_LAYOUT=us\nGTK3_MODULES=other\n"), (ns["change_env"], ""), (ns["change_ini"], "[Settings]\ngtk-theme-name=X\n")):
            on = ch(before, True)
            self.assertIn("libtidy-checks.so", on); self.assertEqual(ch(on, True), on); self.assertEqual(ch(on, False), before)


class Windows(unittest.TestCase):
    def test_the_page_that_sizes_game_windows_exists(self):
        u = portal.game_window("file:///x/a%20b.html")
        page = pathlib.Path(urllib.request.url2pathname(urllib.parse.urlsplit(u).path))
        self.assertEqual(page.name, "window.html"); self.assertTrue(page.is_file(), page)
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)["go"], ["file:///x/a%20b.html"])


if __name__ == "__main__":
    unittest.main()
