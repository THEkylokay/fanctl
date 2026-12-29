"""Tests de la partie pure du helper (python3 -I -m unittest web/apps-helper/test_fanctl_apps.py) : aucun Docker requis."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fanctl_apps as h  # noqa: E402

C = h.parse_container
NOW = 1000.0


def st(cs, op=None, last=None, probe=None, timeout=300):
    return h.compute_state(cs, op, last, probe, NOW, timeout)


class States(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(C("a", "running", "Up 2 hours (healthy)")["health"], "healthy")
        self.assertEqual(C("a", "running", "Up 3 seconds (health: starting)")["health"], "starting")
        self.assertEqual(C("a", "running", "Up 5 minutes (unhealthy)")["health"], "unhealthy")
        self.assertIsNone(C("a", "running", "Up 5 minutes")["health"])
        self.assertEqual(C("a", "exited", "Exited (137) 15 hours ago")["exit"], 137)

    def test_stopped(self):
        self.assertEqual(st([])[0], "stopped")
        self.assertEqual(st([C("a", "exited", "Exited (0) 1 hour ago")])[0], "stopped")

    def test_never_started_by_us_exit137_is_just_stopped(self):
        self.assertEqual(st([C("a", "exited", "Exited (137) 15 hours ago")])[0], "stopped")

    def test_crash_after_our_start_is_error(self):
        last = {"op": "start", "ok": True, "ts": NOW - 5}
        s, e = st([C("a", "exited", "Exited (137) 1 second ago")], last=last)
        self.assertEqual(s, "error")
        self.assertIn("137", e)

    def test_stopped_from_outside_with_sigterm_is_not_an_error(self):
        # `docker stop` outside fanctl after a fanctl start: exit 143 (SIGTERM) must read as "stopped", not "s'est arrêté (code 143)"
        last = {"op": "start", "ok": True, "ts": NOW - 5000}
        self.assertEqual(st([C("a", "exited", "Exited (143) 1 hour ago")], last=last), ("stopped", None))

    def test_stop_with_sigkill_is_not_an_error(self):
        last = {"op": "stop", "ok": True, "ts": NOW - 5}
        self.assertEqual(st([C("a", "exited", "Exited (137) 1 second ago")], last=last)[0], "stopped")

    def test_pending_ops(self):
        self.assertEqual(st([], op={"op": "start"})[0], "starting")
        self.assertEqual(st([C("a", "running", "Up 1 hour (healthy)")], op={"op": "stop"})[0], "stopping")

    def test_failed_op(self):
        s, e = st([], last={"op": "start", "ok": False, "ts": NOW, "msg": "pull access denied"})
        self.assertEqual((s, e), ("error", "pull access denied"))

    def test_health_progress(self):
        last = {"op": "start", "ok": True, "ts": NOW - 5}
        self.assertEqual(st([C("a", "running", "Up 2 seconds (health: starting)")], last=last)[0], "starting")
        self.assertEqual(st([C("a", "running", "Up 9 seconds (healthy)")], last=last)[0], "running")
        self.assertEqual(st([C("a", "running", "Up 9 seconds (unhealthy)")], last=last)[0], "error")

    def test_probe(self):
        last = {"op": "start", "ok": True, "ts": NOW - 5}
        c = [C("a", "running", "Up 9 seconds")]
        self.assertEqual(st(c, last=last, probe=False)[0], "starting")
        self.assertEqual(st(c, last=last, probe=True)[0], "running")
        self.assertEqual(st(c, last=last, probe=None)[0], "running")

    def test_start_timeout(self):
        last = {"op": "start", "ok": True, "ts": NOW - 400}
        s, e = st([C("a", "running", "Up 400 seconds")], last=last, probe=False)
        self.assertEqual(s, "error")
        self.assertIn("300", e)

    def test_restart_loop(self):
        self.assertEqual(st([C("a", "restarting", "Restarting (1) 3 seconds ago")])[0], "error")


class Catalogue(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.proj = os.path.join(self.tmp, "common", "app")
        os.makedirs(self.proj)
        open(os.path.join(self.proj, "compose.yaml"), "w").write("services: {}\n")
        h.ALLOWED_ROOTS[:] = [os.path.join(self.tmp, "common")]

    def entry(self, **kw):
        e = {"id": "x", "name": "X", "compose": {"dir": self.proj, "files": ["compose.yaml"], "project": "x"}}
        e.update(kw)
        return e

    def test_ok(self):
        a = h.App(self.entry(health={"url": "http://127.0.0.1:1/"}, gpu_group="gpu"))
        self.assertEqual(a.compose_cmd("stop")[:5], ["docker", "compose", "-p", "x", "--project-directory"])

    def test_rejections(self):
        outside = tempfile.mkdtemp()
        open(os.path.join(outside, "compose.yaml"), "w").write("x")
        for bad in (self.entry(id="../etc"), self.entry(id="A b"),
                    self.entry(compose={"dir": outside, "files": ["compose.yaml"], "project": "x"}),
                    self.entry(compose={"dir": self.proj, "files": ["../compose.yaml"], "project": "x"}),
                    self.entry(compose={"dir": self.proj, "files": ["nope.yaml"], "project": "x"}),
                    self.entry(compose={"dir": self.proj, "files": ["compose.yaml"], "project": "x; rm"}),
                    self.entry(health={"url": "http://evil.example/"}),
                    self.entry(url="javascript:alert(1)"),
                    self.entry(url_name="http://vault.aceesh/"),
                    self.entry(url_name="https://evil.example@x/")):
            with self.assertRaises(ValueError, msg=str(bad)):
                h.App(bad)

    def test_url_name_public(self):
        a = h.App(self.entry(url_name="https://vault.aceesh/"))
        self.assertEqual(a.public()["url_name"], "https://vault.aceesh/")

    def test_symlink_escape(self):
        outside = tempfile.mkdtemp()
        open(os.path.join(outside, "compose.yaml"), "w").write("x")
        link = os.path.join(self.tmp, "common", "link")
        os.symlink(outside, link)
        with self.assertRaises(ValueError):
            h.App(self.entry(compose={"dir": link, "files": ["compose.yaml"], "project": "x"}))

    def test_load_reports_invalid(self):
        os.environ["FANCTL_APPS_CONFIG"] = self.tmp
        json.dump({"apps": [self.entry(), self.entry(id="bad id"), self.entry(compose={"dir": "/etc", "project": "y"}, id="y")]},
                  open(os.path.join(self.tmp, "catalogue.json"), "w"))
        apps, invalid = h.load_catalogue()
        self.assertEqual(list(apps), ["x"])
        self.assertEqual(len(invalid), 2)


class GpuGuard(unittest.TestCase):
    def test_two_gpu_apps_cannot_run_together(self):
        tmp = tempfile.mkdtemp()
        root = os.path.join(tmp, "common")
        os.makedirs(os.path.join(root, "a"))
        open(os.path.join(root, "a", "compose.yaml"), "w").close()
        h.ALLOWED_ROOTS[:] = [root]
        mk = lambda i: h.App({"id": i, "name": i.upper(), "gpu_group": "gpu",
                              "compose": {"dir": os.path.join(root, "a"), "project": i}})
        comfy, blender = mk("comfy"), mk("blender")
        apps = {"comfy": comfy, "blender": blender}
        m = h.Manager.__new__(h.Manager)
        m.containers_by_project = staticmethod(lambda: {})
        m.status = lambda app, by=None: {"state": "running" if app.id == "comfy" else "stopped"}
        msg = m._gpu_conflict(blender, apps)
        self.assertIn("COMFY", msg)
        self.assertIsNone(m._gpu_conflict(comfy, apps))      # lui-même ne compte pas
        m.status = lambda app, by=None: {"state": "stopped"}
        self.assertIsNone(m._gpu_conflict(blender, apps))


if __name__ == "__main__":
    unittest.main()
