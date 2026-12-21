"""Per-screen brightness: real hardware control where it exists, software dimming where it does not.

Three back-ends, picked per screen:

  backlight  the laptop panel. Set through Mutter's own backlight interface
             (org.gnome.Mutter.DisplayConfig SetBacklight), so no root is needed.
  ddc        an external screen that answers DDC/CI (VCP code 0x10) through ddcutil.
             Real backlight control. The user must be in the `i2c` group (or run as root).
  dim        everything else, notably screens behind a DisplayLink dock (USB-C -> HDMI):
             DisplayLink does not forward DDC/CI at all, and its virtual CRTCs have no gamma
             ramp, so nothing can reach the panel. fanctl instead drives the GNOME Shell
             extension `fanctl-dim@kylokay.local` (D-Bus name org.fanctl.Dim), which lays a
             black veil over that monitor. It darkens the picture; the backlight stays at full
             power, so blacks do not get deeper. That is the honest limit of the workaround.

Nothing here is tied to a particular set of screens: every connected, enabled screen is found
through Mutter, gets the best back-end it supports, and is identified by its EDID (vendor,
product, serial) rather than by its connector or position, so a level stays attached to the same
physical screen when it moves to another port, or when the layout changes. Levels are remembered
in settings.json (`screen_levels`) so they can be put back after a login or a hot-plug.

The same module runs in the desktop app (host session) and in the fanctl-web container (root,
reaching the user's session bus through `setpriv`), which is why the D-Bus calls go through the
`gdbus` command-line client instead of PyGObject.

"Veil everywhere" mode (veil.json, `all`): every screen is driven by the software veil only, the real
backlight / DDC level of the screens that have one being parked at 100 %. All screens then obey the same
law, so the same percentage looks alike, except for the panels' own maximum luminance: each screen has a
`ceiling` (calibration, 30..100 %) so its 100 % can be brought down to the dimmest panel's. The veil actually
applied is level x ceiling.

Everything here is blocking (subprocess calls): call it from a worker thread.
"""

import json
import os
import re
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import settings  # noqa: E402  (shares settings.json with the rest of fanctl)

try:  # PyGObject is a convenience for listing screens on the desktop; the container has none.
    from gi.repository import Gio, GLib
except Exception:  # pragma: no cover - environment without PyGObject
    Gio = GLib = None

DIM_MIN = 0.10       # the extension refuses to go darker than 10 %
CEIL_MIN = 0.30      # calibration ceiling floor: a screen is never capped below 30 % of its own maximum
LAPTOP_MIN = 0.01    # 0 would switch the backlight off entirely
DDC_TIMEOUT = 25     # a DDC read/write can take several seconds on slow monitors
DETECT_TIMEOUT = 90  # `ddcutil detect` probes every bus
SESSION_UID = int(os.environ.get("FANCTL_SESSION_UID", str(os.getuid())))
PERSIST_DELAY = 1.0  # seconds after the last change before levels are written to settings.json


@dataclass
class Screen:
    connector: str                   # Mutter connector, e.g. "HDMI-1", "eDP-1", "DVI-I-1"
    name: str                        # human label, e.g. "HKC E2721H"
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    primary: bool = False
    builtin: bool = False
    backend: str = "none"            # backlight | ddc | dim | none
    ddc_bus: Optional[int] = None
    level: Optional[float] = None    # 0.0 .. 1.0, None when unknown
    note: str = ""
    key: str = ""                    # stable identity: "vendor|product|serial" (EDID)
    hw_backend: str = "none"         # what could drive it for real (backlight | ddc | none), veil aside
    ceiling: float = 1.0             # calibration: veil applied = level x ceiling (veil screens only)
    _edid_key: tuple = field(default=(), repr=False)

    @property
    def min_level(self):
        if self.backend == "dim":
            return min(1.0, DIM_MIN / max(CEIL_MIN, self.ceiling))
        return LAPTOP_MIN if self.backend == "backlight" else 0.0

    def as_dict(self):
        d = {k: v for k, v in self.__dict__.items() if not k.startswith("_")}
        d["min_level"] = self.min_level
        return d


# --------------------------------------------------------------------------
# D-Bus through the gdbus client (works on the host and inside the container)
# --------------------------------------------------------------------------

def _session_cmd(cmd):
    env = dict(os.environ)
    if os.geteuid() == 0:   # container: act as the desktop user, on the user's own session bus
        rd = "/run/user/%d" % SESSION_UID
        env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=%s/bus" % rd
        env["XDG_RUNTIME_DIR"] = rd
        cmd = ["setpriv", "--reuid=%d" % SESSION_UID, "--regid=%d" % SESSION_UID, "--clear-groups"] + cmd
    return cmd, env


def _gdbus(dest, path, method, *args, timeout=4):
    cmd, env = _session_cmd(["gdbus", "call", "--session", "--dest", dest, "--object-path", path,
                             "--method", method, *[str(a) for a in args]])
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except FileNotFoundError as exc:
        raise RuntimeError("gdbus / setpriv not available") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("D-Bus call timed out") from exc
    if r.returncode != 0:
        lines = (r.stderr or r.stdout).strip().splitlines()
        raise RuntimeError(lines[-1] if lines else "gdbus call failed")
    return r.stdout.strip()


def _mutter_monitors_gi():
    """Monitors from Mutter's DisplayConfig through PyGObject (desktop app only)."""
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    reply = bus.call_sync("org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
                          "org.gnome.Mutter.DisplayConfig", "GetCurrentState", None, None,
                          Gio.DBusCallFlags.NONE, 3000, None).unpack()
    _serial, monitors, logicals, _props = reply
    info = {}
    for (spec, modes, props) in monitors:
        connector, vendor, product, serial = spec
        cur = next((m for m in modes if m[6].get("is-current")), None)
        info[connector] = {"vendor": vendor, "product": product, "serial": serial,
                           "builtin": bool(props.get("is-builtin")),
                           "display-name": props.get("display-name", connector),
                           "size": (cur[1], cur[2]) if cur else (0, 0)}
    out = []
    for (x, y, scale, transform, primary, specs, _lprops) in logicals:
        for spec in specs:
            i = info.get(spec[0])
            if not i:
                continue
            w, h = i["size"]
            out.append(dict(connector=spec[0], vendor=i["vendor"], product=i["product"],
                            serial=i["serial"], builtin=i["builtin"], x=x, y=y, scale=scale,
                            transform=transform, primary=bool(primary), w=w, h=h))
    return out


def _mutter_monitors_core():
    """Same list through fanctl's core (dbus-next under setpriv) — what the container uses."""
    import core
    mons = core.get_displays()
    if mons is None:
        raise RuntimeError("the desktop session's display configuration is unreachable")
    out = []
    for m in mons:
        if not m.get("enabled") or not m.get("mode"):
            continue
        out.append(dict(connector=m["connector"], vendor=m["vendor"], product=m["product"],
                        serial=m["serial"], builtin=bool(m["builtin"]), x=m.get("x") or 0,
                        y=m.get("y") or 0, scale=m.get("scale") or 1.0,
                        transform=m.get("transform") or 0, primary=bool(m.get("primary")),
                        w=m["mode"]["w"], h=m["mode"]["h"]))
    return out


def mutter_screens():
    """Enabled monitors with their logical geometry, from Mutter's DisplayConfig."""
    raw = _mutter_monitors_gi() if Gio is not None and os.geteuid() != 0 else _mutter_monitors_core()
    screens = []
    for m in raw:
        w, h = m["w"], m["h"]
        if m["transform"] in (1, 3, 5, 7):   # rotated 90/270 degrees
            w, h = h, w
        scale = m["scale"] or 1.0
        s = Screen(connector=m["connector"], name=_label(m), x=m["x"], y=m["y"],
                   w=int(round(w / scale)), h=int(round(h / scale)),
                   primary=m["primary"], builtin=m["builtin"],
                   _edid_key=(m["vendor"], m["product"], m["serial"]))
        screens.append(s)
    # Stable identity: EDID triple; two identical screens without a serial fall back to the connector.
    seen = {}
    for s in screens:
        s.key = "|".join(s._edid_key)
        seen[s.key] = seen.get(s.key, 0) + 1
    for s in screens:
        if seen[s.key] > 1 or not any(s._edid_key):
            s.key += "@" + s.connector
    return screens


def _label(i):
    if i["builtin"]:
        return "Laptop screen"
    vendor = i["vendor"] if i["vendor"] not in ("", "unknown") else ""
    return (vendor + " " + i["product"]).strip() or i["connector"]


# --------------------------------------------------------------------------
# Laptop panel (Mutter's own backlight interface, no root needed)
# --------------------------------------------------------------------------

_MUTTER = ("org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
           "org.gnome.Mutter.DisplayConfig")


def _backlights():
    """(serial, {connector: (min, max, value)}) from the Mutter `Backlight` property."""
    out = _gdbus(_MUTTER[0], _MUTTER[1], "org.freedesktop.DBus.Properties.Get", _MUTTER[2], "Backlight")
    serial = int(re.search(r"uint32 (\d+)", out).group(1))
    items = {}
    for blk in re.findall(r"\{[^{}]*\}", out):
        c = re.search(r"'connector': <'([^']+)'>", blk)
        lo, hi, val = (re.search(r"'%s': <(-?\d+)>" % k, blk) for k in ("min", "max", "value"))
        if c and lo and hi and val and "'active': <true>" in blk:
            items[c.group(1)] = (int(lo.group(1)), int(hi.group(1)), int(val.group(1)))
    return serial, items


def backlight_get(connector):
    """Laptop brightness 0..1 for this connector, or None when Mutter exposes none."""
    try:
        _serial, bl = _backlights()
        lo, hi, val = bl[connector]
        return (val - lo) / (hi - lo) if hi > lo else None
    except Exception:
        return None


def backlight_set(connector, level):
    serial, bl = _backlights()
    lo, hi, _val = bl[connector]
    value = int(round(lo + max(LAPTOP_MIN, min(1.0, level)) * (hi - lo)))
    _gdbus(_MUTTER[0], _MUTTER[1], _MUTTER[2] + ".SetBacklight", serial, "'%s'" % connector, value)


# --------------------------------------------------------------------------
# DDC/CI through ddcutil
# --------------------------------------------------------------------------

_DETECT_BLOCK = re.compile(r"^Display \d+\n(.*?)(?=^\S|\Z)", re.S | re.M)


def ddc_detect():
    """[{bus, model, serial}] for every screen that answers DDC/CI."""
    try:
        out = subprocess.run(["ddcutil", "detect"], capture_output=True, text=True,
                             timeout=DETECT_TIMEOUT).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    found = []
    for blk in _DETECT_BLOCK.finditer(out):
        t = blk.group(1)
        bus = re.search(r"I2C bus:\s+/dev/i2c-(\d+)", t)
        model = re.search(r"Model:\s+(.*)", t)
        serial = re.search(r"Serial number:\s+(.*)", t)
        if bus:
            found.append({"bus": int(bus.group(1)),
                          "model": (model.group(1).strip() if model else ""),
                          "serial": (serial.group(1).strip() if serial else "")})
    return found


def ddc_get(bus):
    """(current, max) of VCP 0x10 on this bus, or None."""
    try:
        out = subprocess.run(["ddcutil", "--bus", str(bus), "--brief", "getvcp", "10"],
                             capture_output=True, text=True, timeout=DDC_TIMEOUT).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"VCP 10 C (\d+) (\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if m else None


_NOVERIFY = ["--noverify"]   # some ddcutil builds (Debian's 2.2.0-dev) refuse the flag: see ddc_set


def ddc_set(bus, level, maximum=100):
    """Write VCP 0x10. Verification (a read-back) is switched off when ddcutil allows it: it
    doubles the time of every write and the slider sends many."""
    global _NOVERIFY
    value = int(round(max(0.0, min(1.0, level)) * maximum))

    def run(flags):
        try:
            return subprocess.run(["ddcutil", "--bus", str(bus), *flags, "setvcp", "10", str(value)],
                                  capture_output=True, text=True, timeout=DDC_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("the screen did not answer DDC/CI in time") from exc

    r = run(_NOVERIFY)
    if r.returncode != 0 and "--verify and --noverify" in (r.stderr + r.stdout):
        _NOVERIFY = []          # this build already skips verification (or sets it elsewhere)
        r = run(_NOVERIFY)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or "ddcutil setvcp failed")


# --------------------------------------------------------------------------
# Software veil (GNOME Shell extension fanctl-dim)
# --------------------------------------------------------------------------

_DIM = ("org.fanctl.Dim", "/org/fanctl/Dim")
EXT_UUID = "fanctl-dim@kylokay.local"


def _dim_list():
    out = _gdbus(_DIM[0], _DIM[1], "org.fanctl.Dim.List", timeout=2)
    m = re.match(r"\('(.*)',\)$", out, re.S)
    if not m:
        raise RuntimeError("unexpected answer from org.fanctl.Dim")
    return json.loads(m.group(1).replace("\\'", "'"))


def dim_available():
    try:
        _dim_list()
        return True
    except Exception:
        return False


def dim_ensure_enabled():
    """Turn the veil extension on if GNOME already knows it (it needs one login after install)."""
    if dim_available():
        return True
    try:   # only possible from the desktop session itself, not from the container
        subprocess.run(["gnome-extensions", "enable", EXT_UUID], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    import time
    for _ in range(10):
        time.sleep(0.3)
        if dim_available():
            return True
    return False


def dim_get(x, y):
    try:
        for m in _dim_list():
            if m["x"] == x and m["y"] == y:
                return float(m["level"])
    except Exception:
        pass
    return None


def dim_map():
    """{(x, y): applied veil level} of every screen the extension knows, in one call."""
    try:
        return {(m["x"], m["y"]): float(m["level"]) for m in _dim_list()}
    except Exception:
        return {}


# -- veil mode + calibration (veil.json: {"all": bool, "ceilings": {key: 0.3..1}, "hw_backup": {key: 0..1}}) --

VEIL_PATH = os.path.join(settings.CONFIG_DIR, "veil.json")


def _veil_cfg():
    try:
        with open(VEIL_PATH) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    ceil = d.get("ceilings") if isinstance(d.get("ceilings"), dict) else {}
    back = d.get("hw_backup") if isinstance(d.get("hw_backup"), dict) else {}
    return {"all": bool(d.get("all")),
            "ceilings": {k: max(CEIL_MIN, min(1.0, float(v))) for k, v in ceil.items() if isinstance(v, (int, float))},
            "hw_backup": {k: max(0.0, min(1.0, float(v))) for k, v in back.items() if isinstance(v, (int, float))}}


def _veil_cfg_save(cfg):
    try:
        os.makedirs(settings.CONFIG_DIR, exist_ok=True)
        tmp = VEIL_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, VEIL_PATH)
    except OSError:
        pass


def veil_all_enabled():
    return _veil_cfg()["all"]


def dim_set(x, y, level):
    _gdbus(_DIM[0], _DIM[1], "org.fanctl.Dim.SetLevel", int(x), int(y),
           "%.4f" % max(DIM_MIN, min(1.0, level)))


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------

_lock = threading.RLock()
_ddc = {"sig": None, "found": [], "max": {}}   # cached `ddcutil detect`, redone when the screens change
_ddc_levels = {}                               # bus -> last level (DDC reads are slow)


def _match_ddc(s, found):
    _vendor, product, serial = s._edid_key
    return next((d for d in found if d["model"] and d["model"] == product
                 and (not serial or not d["serial"] or d["serial"] == serial)), None)


def discover(with_ddc=True, force=False, refresh=False):
    """List the connected screens and pick a back-end for each one.

    `ddcutil detect` takes seconds, so it is only redone when the set of connected screens changed
    (or `force`); DDC levels are only read from the screen when `refresh` is set or on first sight.
    """
    with _lock:
        screens = mutter_screens()
        sig = frozenset((s.key, s.connector) for s in screens)
        if with_ddc and (force or _ddc["sig"] != sig):
            _ddc["found"], _ddc["sig"], _ddc["max"] = ddc_detect(), sig, {}
            _ddc_levels.clear()
        veil = dim_ensure_enabled()
        cfg = _veil_cfg()
        all_veil = cfg["all"] and veil
        applied = dim_map() if veil else {}
        for s in screens:
            s.ceiling = cfg["ceilings"].get(s.key, 1.0)
            hw_level = None
            if s.builtin:
                hw_level = backlight_get(s.connector)
                if hw_level is not None:
                    s.hw_backend = "backlight"
            else:
                match = _match_ddc(s, _ddc["found"]) if with_ddc else None
                if match:
                    bus = match["bus"]
                    if not all_veil and (refresh or bus not in _ddc_levels):   # slow: not needed in veil mode
                        cur = ddc_get(bus)
                        if cur:
                            _ddc["max"][bus] = cur[1] or 100
                            _ddc_levels[bus] = cur[0] / (cur[1] or 100)
                    if all_veil or bus in _ddc_levels:
                        s.hw_backend, s.ddc_bus, hw_level = "ddc", bus, _ddc_levels.get(bus)
            if not all_veil and s.hw_backend != "none" and hw_level is not None:
                s.backend, s.level = s.hw_backend, hw_level
                # A veil left behind on a screen the UI now drives by its real backlight would darken it
                # for good and be invisible to every slider: lift it.
                eff = applied.get((s.x, s.y))
                if veil and eff is not None and eff < 0.999:
                    try:
                        dim_set(s.x, s.y, 1.0)
                    except Exception:
                        pass
                continue
            if veil:
                s.backend = "dim"
                eff = applied.get((s.x, s.y))
                s.level = None if eff is None else min(1.0, eff / s.ceiling)
                s.note = "software veil: darkens the picture, backlight unchanged"
            elif s.builtin:
                s.note = "Mutter exposes no backlight for it"
            else:
                s.note = "no DDC/CI; enable the fanctl-dim GNOME extension (log out and in once)"
        return screens


def veil_available():
    return dim_available()


def set_level(screen, level, remember=True):
    """Apply `level` (0..1) to `screen` using its back-end. Raises on failure."""
    level = max(screen.min_level, min(1.0, float(level)))
    with _lock:
        if screen.backend == "backlight":
            backlight_set(screen.connector, level)
        elif screen.backend == "ddc":
            ddc_set(screen.ddc_bus, level, _ddc["max"].get(screen.ddc_bus, 100))
            _ddc_levels[screen.ddc_bus] = level
        elif screen.backend == "dim":
            dim_set(screen.x, screen.y, level * screen.ceiling)
        else:
            raise RuntimeError(screen.note or "this screen cannot be dimmed")
    screen.level = level
    if remember and screen.key:
        _remember(screen.key, level)


def _hw_set(s, level):
    """Drive the real backlight / DDC level of a screen, ignoring the veil."""
    if s.hw_backend == "backlight":
        backlight_set(s.connector, level)
    elif s.hw_backend == "ddc" and s.ddc_bus is not None:
        ddc_set(s.ddc_bus, level, _ddc["max"].get(s.ddc_bus, 100))
        _ddc_levels[s.ddc_bus] = level


def set_ceiling(screen, ceiling):
    """Calibration: bring this screen's 100 % down to `ceiling` of its own maximum, then re-apply its level."""
    ceiling = max(CEIL_MIN, min(1.0, float(ceiling)))
    with _lock:
        cfg = _veil_cfg()
        cfg["ceilings"][screen.key] = ceiling
        _veil_cfg_save(cfg)
        screen.ceiling = ceiling
        if screen.backend == "dim" and screen.level is not None:
            set_level(screen, max(screen.min_level, screen.level))


def set_veil_all(enabled, screens):
    """Switch "veil everywhere" on or off for `screens` (from discover()). On: each screen's current level
    becomes its veil level and its real backlight / DDC is parked at 100 %. Off: real levels are put back,
    the veil is lifted from the screens that have a real control. Raises RuntimeError without the extension."""
    with _lock:
        if enabled and not dim_available():
            raise RuntimeError("the software veil (fanctl-dim GNOME extension) is not running")
        cfg = _veil_cfg()
        saved = saved_levels()
        if enabled and not cfg["all"]:
            cfg["all"] = True
            cfg["hw_backup"] = {s.key: s.level for s in screens
                                if s.hw_backend != "none" and s.backend in ("backlight", "ddc") and s.level is not None}
            _veil_cfg_save(cfg)
            for s in screens:
                if s.hw_backend == "none":
                    continue
                start = s.level if s.key in cfg["hw_backup"] else saved.get(s.key, 1.0)
                s.backend = "dim"      # veil first, then the backlight up: no flash of full brightness
                s.level = max(DIM_MIN / max(CEIL_MIN, s.ceiling), min(1.0, start if start is not None else 1.0))
                set_level(s, s.level)
                _hw_set(s, 1.0)
        elif not enabled and cfg["all"]:
            cfg["all"] = False
            backup = cfg["hw_backup"]
            cfg["hw_backup"] = {}
            _veil_cfg_save(cfg)
            for s in screens:
                if s.hw_backend == "none":
                    continue
                lv = backup.get(s.key, 1.0)
                _hw_set(s, max(LAPTOP_MIN if s.hw_backend == "backlight" else 0.0, lv))
                try:
                    dim_set(s.x, s.y, 1.0)
                except Exception:
                    pass
                s.backend, s.level = s.hw_backend, lv
                _remember(s.key, lv)
    _flush_pending()


# -- equalizer: same real light output on every screen -----------------------------------------------
#
# Measured once with a lux meter at 100 % (lux.json: {key: {"max": lux, "mid_pct": %, "mid_lux": lux}}).
# Light output is modelled as  lux(level) = max x level^gamma.  gamma is 1 for a real backlight (laptop,
# DDC) and 2.2 for the software veil (it blends black in the encoded sRGB space, so the light falls like a
# display gamma); when an optional second measurement (mid_pct / mid_lux) exists, gamma is fitted from it.
# For a common target T, each screen is set to (T / max)^(1/gamma), within what the screen can do.

LUX_PATH = os.path.join(settings.CONFIG_DIR, "lux.json")
GAMMA_DEFAULT = {"backlight": 1.0, "ddc": 1.0, "dim": 2.2}


def lux_cfg():
    try:
        with open(LUX_PATH) as f:
            raw = json.load(f)
    except (OSError, ValueError):
        raw = {}
    out = {}
    for k, v in (raw.items() if isinstance(raw, dict) else []):
        if isinstance(v, dict) and isinstance(v.get("max"), (int, float)) and v["max"] > 0:
            e = {"max": float(v["max"])}
            mp, ml = v.get("mid_pct"), v.get("mid_lux")
            if isinstance(mp, (int, float)) and isinstance(ml, (int, float)) and 0 < mp < 100 and 0 < ml < e["max"]:
                e["mid_pct"], e["mid_lux"] = float(mp), float(ml)
            out[k] = e
    return out


def lux_save(key, lux_max, mid_pct=None, mid_lux=None):
    """Store (or, with lux_max None, forget) the measurements of one screen."""
    with _lock:
        cfg = lux_cfg()
        if lux_max is None:
            cfg.pop(key, None)
        else:
            if not lux_max > 0:
                raise ValueError("lux must be positive")
            e = {"max": float(lux_max)}
            if mid_pct and mid_lux:
                if not (0 < mid_pct < 100 and 0 < mid_lux < lux_max):
                    raise ValueError("the second measure must be below the maximum (0 < % < 100, lux < max)")
                e["mid_pct"], e["mid_lux"] = float(mid_pct), float(mid_lux)
            cfg[key] = e
        os.makedirs(settings.CONFIG_DIR, exist_ok=True)
        tmp = LUX_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, LUX_PATH)


def screen_gamma(screen, entry):
    import math
    if entry and "mid_pct" in entry:
        return max(0.3, min(4.0, math.log(entry["mid_lux"] / entry["max"]) / math.log(entry["mid_pct"] / 100.0)))
    return GAMMA_DEFAULT.get(screen.backend, 1.0)


def equalize(screens, pct=None, lux=None):
    """Levels that give every measured, adjustable screen the same light output.

    The target is `lux`, or `pct` % of the weakest screen's maximum (so 100 % = everyone as bright as the
    weakest can get). Returns {"ref_lux", "target_lux", "levels": {key: {"level": 0..1 rounded to 1 %,
    "lux": expected, "gamma", "clamped": None|"min"|"max"}}, "skipped": [keys without measure]}."""
    cfg = lux_cfg()
    rows = [(s, cfg[s.key]) for s in screens if s.backend != "none" and s.key in cfg]
    skipped = [s.key for s in screens if s.backend != "none" and s.key not in cfg]
    if not rows:
        return {"ref_lux": None, "target_lux": None, "levels": {}, "skipped": skipped}
    ref = min(e["max"] for _s, e in rows)
    target = float(lux) if lux is not None else ref * max(0.0, min(100.0, float(pct))) / 100.0
    levels = {}
    for s, e in rows:
        g = screen_gamma(s, e)
        x = (target / e["max"]) ** (1.0 / g) if target > 0 else 0.0
        clamped = None
        lo = s.min_level
        if x > 1.0:
            x, clamped = 1.0, "max"
        x = round(x * 100) / 100.0
        if x < lo:
            x, clamped = lo, "min"
        levels[s.key] = {"level": round(x, 2), "lux": round(e["max"] * x ** g, 1), "gamma": round(g, 2), "clamped": clamped}
    return {"ref_lux": round(ref, 1), "target_lux": round(target, 1), "levels": levels, "skipped": skipped}


# -- remembered levels (settings.json: screen_levels {key: 0..1}) ------------

_pending = {}
_timer = None


def _flush_pending():
    global _timer
    with _lock:
        todo = dict(_pending)
        _pending.clear()
        _timer = None
    if todo:
        merged = dict(settings.load().get("screen_levels") or {})
        merged.update({k: round(v, 3) for k, v in todo.items()})
        settings.save(screen_levels=merged)


def _remember(key, level):
    """Coalesce a slider drag into one write of settings.json."""
    global _timer
    with _lock:
        _pending[key] = level
        if _timer is None:
            _timer = threading.Timer(PERSIST_DELAY, _flush_pending)
            _timer.daemon = True
            _timer.start()


def saved_levels():
    return dict(settings.load().get("screen_levels") or {})


def restore_saved(screens, tolerance=0.02):
    """Put back the remembered level of every screen whose level can be set without side effects
    (DDC and software veil; the laptop backlight is kept by the system itself). Returns the
    connectors that were changed."""
    saved = saved_levels()
    changed = []
    for s in screens:
        want = saved.get(s.key)
        if want is None or s.backend not in ("ddc", "dim"):
            continue
        if s.level is None or abs(s.level - want) > tolerance:
            try:
                set_level(s, want, remember=False)
                changed.append(s.connector)
            except Exception:
                pass
    return changed
