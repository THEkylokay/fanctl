"""Regression test: the boot-time default profile when nobody is logged in yet.

Bug (2026-12-29): the container applies the profile ~5 s after the PC boots, BEFORE the login. The
screens code then raised a plain RuntimeError (not a ControlError), which escaped from select_profile,
killed the fire-and-forget boot task silently, and the profile's screens / brightness were never applied.

Run:  python3 -m unittest tests.test_boot_profile -v      (from the repo root)
"""
import asyncio
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CFG = tempfile.mkdtemp(prefix="fanctl-test-")
os.environ["XDG_CONFIG_HOME"] = _CFG          # before importing settings / curves
os.environ["FANCTL_CORE_DIR"] = os.path.join(ROOT, "app")
sys.path.insert(0, os.path.join(ROOT, "web", "backend"))

from fanctl_web import control  # noqa: E402
import display  # noqa: E402

KEY = "HKC|E2721H|0000000000001"


class FakeScreen:
    def __init__(self):
        self.key, self.name, self.backend, self.min_level, self.level = KEY, "fake", "ddc", 0.0, 0.0


class BootProfile(unittest.TestCase):
    def test_screens_applied_once_the_session_comes_up(self):
        os.makedirs(os.path.join(_CFG, "fanctl"), exist_ok=True)
        with open(os.path.join(_CFG, "fanctl", "profiles.json"), "w") as f:
            json.dump({"profiles": [{"id": "p2", "name": "perf", "points": [[40, 10], [75, 100]],
                                     "screen_levels": {KEY: 100}, "displays": None, "brightness": None}],
                       "selected_id": "p2"}, f)
        with open(os.path.join(_CFG, "fanctl", "settings.json"), "w") as f:
            json.dump({"version": 1, "default_profile_id": "p2", "last_boot_id": "old-boot"}, f)
        boot_id = os.path.join(_CFG, "boot_id")
        with open(boot_id, "w") as f:
            f.write("new-boot\n")

        session = {"up": False}
        screen = FakeScreen()
        sets = []

        def discover(refresh=False):
            if not session["up"]:
                raise RuntimeError("the desktop session's display configuration is unreachable")
            return [screen]

        def set_level(s, lvl):
            s.level = lvl
            sets.append(lvl)

        saved = (display.discover, display.set_level, getattr(display, "_flush_pending", None),
                 control.core.get_displays, control.BOOT_ID_PATH, control.BOOT_PROFILE_DELAY_S,
                 control.BOOT_SCREENS_POLL_S, control.BOOT_SCREENS_RETRY_S)
        display.discover, display.set_level = discover, set_level
        display._flush_pending = lambda: None
        control.core.get_displays = lambda: [] if session["up"] else None
        control.BOOT_ID_PATH, control.BOOT_PROFILE_DELAY_S = boot_id, 0.01
        control.BOOT_SCREENS_POLL_S, control.BOOT_SCREENS_RETRY_S = 0.05, 0.05
        try:
            async def run():
                ctl = control.FanController()
                task = asyncio.create_task(ctl._apply_boot_profile())
                await asyncio.sleep(0.4)                 # nobody logged in: must be waiting, not dead
                self.assertFalse(task.done(), "boot task died while waiting for the login")
                session["up"] = True                     # the user logs in
                await asyncio.wait_for(task, 5)
                task.result()
                self.assertTrue(sets and sets[-1] == 1.0, "screen level not applied: %r" % sets)
            asyncio.run(run())
        finally:
            (display.discover, display.set_level, fl, control.core.get_displays, control.BOOT_ID_PATH,
             control.BOOT_PROFILE_DELAY_S, control.BOOT_SCREENS_POLL_S, control.BOOT_SCREENS_RETRY_S) = saved
            if fl:
                display._flush_pending = fl


if __name__ == "__main__":
    unittest.main()
