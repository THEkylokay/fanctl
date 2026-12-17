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
    _edid_key: tuple = field(default=(), repr=False)

    @property
    def min_level(self):
        return DIM_MIN if self.backend == "dim" else (LAPTOP_MIN if self.backend == "backlight" else 0.0)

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
        for s in screens:
            if s.builtin:
                s.backend, s.level = "backlight", backlight_get(s.connector)
                if s.level is None:
                    s.backend, s.note = "none", "Mutter exposes no backlight for it"
                continue
            match = _match_ddc(s, _ddc["found"]) if with_ddc else None
            if match:
                bus = match["bus"]
                if refresh or bus not in _ddc_levels:
                    cur = ddc_get(bus)
                    if cur:
                        _ddc["max"][bus] = cur[1] or 100
                        _ddc_levels[bus] = cur[0] / (cur[1] or 100)
                if bus in _ddc_levels:
                    s.backend, s.ddc_bus, s.level = "ddc", bus, _ddc_levels[bus]
                    continue
            if veil:
                s.backend, s.level = "dim", dim_get(s.x, s.y)
                s.note = "software veil: darkens the picture, backlight unchanged"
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
            dim_set(screen.x, screen.y, level)
        else:
            raise RuntimeError(screen.note or "this screen cannot be dimmed")
    screen.level = level
    if remember and screen.key:
        _remember(screen.key, level)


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
