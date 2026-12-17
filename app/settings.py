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

import core

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "fanctl")
SETTINGS_PATH = os.path.join(CONFIG_DIR, "settings.json")

FORMAT_VERSION = 1

VALID_FAN_MODES = (0, 1, 2)


def _defaults():
    return {"fan_mode": None, "turbo_pct": None, "power_mode": None, "night_mode": None,
            "displays_known": None, "gpu_clock_cap": None, "cpu_max_mhz": None,
            "default_profile_id": None, "last_boot_id": None, "screen_levels": {}}


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _parse_night_mode(data):
    """Best-effort read of the night-mode bundle fanctl_web's night mode saves
    here: what to put back when leaving it (which monitors were on, the
    internal brightness, and — only when entered via the button — which
    profile/fan mode were live). None if absent/malformed."""
    nm = data.get("night_mode")
    if not isinstance(nm, dict) or not isinstance(nm.get("active"), bool):
        return None
    enabled = nm.get("pre_enabled")
    return {
        "active": nm["active"],
        "pre_profile_id": nm.get("pre_profile_id"),
        "pre_fan_mode": nm.get("pre_fan_mode"),
        "pre_curve_active": nm.get("pre_curve_active"),
        "pre_brightness": nm.get("pre_brightness"),
        "pre_enabled": [c for c in enabled if isinstance(c, str)] if isinstance(enabled, list) else None,
    }


def _parse_displays_known(data):
    """The user's own full monitor arrangement, remembered separately from
    night mode so turning a monitor back on never depends on night-mode
    bookkeeping surviving: {connector: {x, y, scale, transform, primary,
    mode_id}}. Only ever recorded while EVERY connected monitor is on (a
    subset's layout is a derived, repacked one, not the user's)."""
    dk = data.get("displays_known")
    if not isinstance(dk, dict):
        return None
    out = {}
    for conn, g in dk.items():
        if not isinstance(conn, str) or not isinstance(g, dict):
            continue
        try:
            out[conn] = {"x": int(g["x"]), "y": int(g["y"]), "scale": float(g.get("scale", 1.0)),
                         "transform": int(g.get("transform", 0)), "primary": bool(g.get("primary", False)),
                         "mode_id": g.get("mode_id") if isinstance(g.get("mode_id"), str) else None}
        except (KeyError, TypeError, ValueError):
            continue
    return out or None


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
    power_mode = data.get("power_mode")
    if power_mode in core.POWER_MODES:
        out["power_mode"] = power_mode
    gpu_cap = data.get("gpu_clock_cap")
    if isinstance(gpu_cap, int) and not isinstance(gpu_cap, bool) and gpu_cap > 0:
        out["gpu_clock_cap"] = gpu_cap  # MHz; None = no cap (GPU runs free)
    cpu_cap = data.get("cpu_max_mhz")
    if isinstance(cpu_cap, int) and not isinstance(cpu_cap, bool) and cpu_cap > 0:
        out["cpu_max_mhz"] = cpu_cap  # MHz; None = no cap
    out["night_mode"] = _parse_night_mode(data)
    out["displays_known"] = _parse_displays_known(data)
    # Profile to apply once per PC boot (fanctl-web) and the kernel boot id it
    # last did so for, so a mere container restart never re-applies it.
    for key in ("default_profile_id", "last_boot_id"):
        v = data.get(key)
        if isinstance(v, str) and v:
            out[key] = v
    # Per-screen brightness remembered by EDID identity (display.py): {"vendor|product|serial": 0..1}
    levels = data.get("screen_levels")
    out["screen_levels"] = ({k: float(v) for k, v in levels.items()
                             if isinstance(k, str) and isinstance(v, (int, float))
                             and not isinstance(v, bool) and 0.0 <= v <= 1.0}
                            if isinstance(levels, dict) else {})
    return out


def save(fan_mode=None, turbo_pct=None, power_mode=None, night_mode=..., displays_known=...,
         gpu_clock_cap=..., default_profile_id=..., last_boot_id=..., screen_levels=..., cpu_max_mhz=...):
    """Merge-update and persist the saved settings.

    Pass only whichever field actually changed — the other stays whatever
    was last saved. ``night_mode`` uses the ``...`` sentinel (not None) so it
    can be explicitly cleared back to None (day mode) rather than that being
    indistinguishable from "leave it alone" — see fanctl_web.control. Keeps
    one rolling backup of the previous file, and never raises (a failed save
    just means the preference isn't remembered next time, not a crash).
    """
    current = load()
    if fan_mode is not None:
        current["fan_mode"] = fan_mode
    if turbo_pct is not None:
        current["turbo_pct"] = turbo_pct
    if power_mode is not None:
        current["power_mode"] = power_mode
    if night_mode is not ...:
        current["night_mode"] = night_mode
    if displays_known is not ...:
        current["displays_known"] = displays_known
    if gpu_clock_cap is not ...:
        current["gpu_clock_cap"] = gpu_clock_cap  # None clears it (no cap)
    if default_profile_id is not ...:
        current["default_profile_id"] = default_profile_id  # None clears it
    if last_boot_id is not ...:
        current["last_boot_id"] = last_boot_id
    if cpu_max_mhz is not ...:
        current["cpu_max_mhz"] = cpu_max_mhz  # None clears it (no cap)
    if screen_levels is not ...:
        current["screen_levels"] = screen_levels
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
