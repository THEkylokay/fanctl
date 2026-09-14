"""Startup preferences: the last fan mode and CPU turbo % the user chose,
restored automatically the next time fanctl starts.

This matters specifically because a reboot resets the kernel driver settings
fanctl controls (pwm*_enable, max_perf_pct, no_turbo) back to their own
defaults — they're volatile, not persisted by the kernel across boots — so
without this, every reboot would silently drop back to Auto / full turbo
regardless of what was last chosen.

Stored per-user (no root needed) at ~/.config/fanctl/settings.json, with the
same resilience approach as curves.py's profile storage: a version tag and a
rolling backup, so a future fanctl update that changes this file's shape
never silently discards it (see curves.py's module docstring for the same
reasoning in more detail).
"""

import json
import os
import shutil

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "fanctl")
SETTINGS_PATH = os.path.join(CONFIG_DIR, "settings.json")

FORMAT_VERSION = 1

VALID_FAN_MODES = (0, 1, 2)


def _defaults():
    return {"fan_mode": None, "turbo_pct": None}


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def load():
    """Return {"fan_mode": int|None, "turbo_pct": int|None}. Never raises.

    None for either field means "nothing saved yet" — the caller should
    leave that setting alone rather than applying a value.
    """
    data = _read_json(SETTINGS_PATH)
    if data is None:
        data = _read_json(SETTINGS_PATH + ".bak")
    if not isinstance(data, dict):
        return _defaults()
    out = _defaults()
    fan_mode = data.get("fan_mode")
    if fan_mode in VALID_FAN_MODES:
        out["fan_mode"] = fan_mode
    turbo_pct = data.get("turbo_pct")
    if isinstance(turbo_pct, int) and not isinstance(turbo_pct, bool) and 0 <= turbo_pct <= 100:
        out["turbo_pct"] = turbo_pct
    return out


def save(fan_mode=None, turbo_pct=None):
    """Merge-update and persist the saved settings.

    Pass only whichever field actually changed — the other stays whatever
    was last saved. Keeps one rolling backup of the previous file, and never
    raises (a failed save just means the preference isn't remembered next
    time, not a crash).
    """
    current = load()
    if fan_mode is not None:
        current["fan_mode"] = fan_mode
    if turbo_pct is not None:
        current["turbo_pct"] = turbo_pct
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        if os.path.exists(SETTINGS_PATH):
            try:
                shutil.copyfile(SETTINGS_PATH, SETTINGS_PATH + ".bak")
            except OSError:
                pass
        to_write = dict(current)
        to_write["version"] = FORMAT_VERSION
        tmp = SETTINGS_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(to_write, f, indent=2)
        os.replace(tmp, SETTINGS_PATH)
    except OSError:
        pass
