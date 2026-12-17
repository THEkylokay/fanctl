"""Shared fanctl logic: sysfs path detection, state reads, and the write whitelist.

Everything here runs as an unprivileged user *except* the writes described by
``plan_writes`` (executed by :mod:`helper` running as root) and the handful of
standalone privileged functions below it (``set_power_mode``, ``lock_screen``,
``unlock_screen``, ``set_sleep_blocked``, ``set_auto_lock``) — those go
through D-Bus calls instead of a sysfs write, so they don't fit plan_writes'
(path, value) shape, but they're still only ever invoked from the same
privileged callers (the root helper; fanctl-web's container, which already
runs as root). Most of those go over the SYSTEM bus; ``set_auto_lock``/
``is_auto_lock_enabled`` are the one exception — GNOME's "lock after idle"
setting lives in dconf, reachable only via the desktop SESSION's own bus,
which (unlike the system bus) refuses a connecting peer whose uid doesn't
match the session owner, so those two drop to that uid first (see
``_session_dconf``). Keeping the whitelist here means the GUI, the CLI and
the root helper all agree on exactly what is allowed to change, and the root
helper never writes a path that was chosen by the (untrusted) caller.

Hardware background (HP Victus 16, intel_pstate):
  * Fan mode lives in the ``hp`` hwmon ``pwm*_enable`` file:
      0 = "Maximum Effort" — fixed override, fans run at a constant high speed
      1 = custom curve — the ``pwm*`` sibling file becomes a real 0-255 duty
          knob (confirmed by direct hardware test: writing e.g. 130/255 holds
          the fans at a real intermediate RPM, not just on/off)
      2 = firmware-controlled (default) — the EC decides on its own, and on
          this hardware it has a known bug: it can leave both fans at 0 RPM
          for a minute or more after (re)gaining control, even at high temps
  * CPU turbo cap lives in ``intel_pstate/max_perf_pct`` (16..100 in practice;
    the driver refuses to go below ``min_perf_pct``, which is 16 on this box).
  * Turbo can be turned fully OFF via ``intel_pstate/no_turbo`` (0 = on, 1 = off).
    That 1/0 switch is the real "0%", not ``max_perf_pct``.

Mode 1 is only ever driven by the GUI's live curve loop — nothing keeps
re-asserting a duty cycle once the app that owns the loop is gone, so
:mod:`helper` reverts to mode 2 on its own if its process ever exits while a
curve was engaged (see ``helper._safe_revert``). Never leave mode 1 set
without something actively re-writing the duty cycle.
"""

import glob
import json
import os
import re
import subprocess
import time

# --- sysfs locations -------------------------------------------------------
HWMON_GLOB = "/sys/class/hwmon/hwmon*"
PSTATE_DIR = "/sys/devices/system/cpu/intel_pstate"
PSTATE_STATUS = os.path.join(PSTATE_DIR, "status")
MAX_PERF = os.path.join(PSTATE_DIR, "max_perf_pct")
MIN_PERF = os.path.join(PSTATE_DIR, "min_perf_pct")
NO_TURBO = os.path.join(PSTATE_DIR, "no_turbo")
PLATFORM_PROFILE = "/sys/firmware/acpi/platform_profile"
CPUFREQ_GLOB = "/sys/devices/system/cpu/cpufreq/policy*"

# ACPI platform_profile: the firmware also exposes "performance", but it is
# deliberately never offered anywhere in this app — it's the mode most
# likely to push this hardware somewhere it shouldn't go, and nothing here
# needs it. Only these two are ever offered.
#
# The *names* here are power-profiles-daemon's own ("power-saver"/"balanced"),
# not the raw sysfs ones ("low-power"/"balanced") — see set_power_mode()'s
# docstring for why this has to go through the daemon rather than sysfs.
POWER_MODES = ("power-saver", "balanced")

SLEEP_TARGETS = ("sleep.target", "suspend.target", "hibernate.target", "hybrid-sleep.target")

# --- fan modes -------------------------------------------------------------
FAN_MAX_EFFORT = 0  # fixed override, fans run high, constant
FAN_CURVE = 1        # custom duty cycle via the pwm* value file
FAN_FIRMWARE = 2     # firmware-controlled (default; has the 0-RPM-for-minutes bug)

DEFAULT_MIN_PERF = 16  # fallback if min_perf_pct can't be read


def _read(path):
    """Read and strip a sysfs file, returning None on any error."""
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def _read_int(path):
    v = _read(path)
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def find_fan_pwm():
    """Return the ``pwm*_enable`` path of the ``hp`` hwmon, or None if absent."""
    for hw in sorted(glob.glob(HWMON_GLOB)):
        if _read(os.path.join(hw, "name")) == "hp":
            enables = sorted(glob.glob(os.path.join(hw, "pwm*_enable")))
            if enables:
                return enables[0]
    return None


def find_fan_pwm_value():
    """Return the ``pwm*`` duty-cycle sibling of :func:`find_fan_pwm`, or None."""
    enable_path = find_fan_pwm()
    if not enable_path or not enable_path.endswith("_enable"):
        return None
    value_path = enable_path[: -len("_enable")]
    return value_path if os.path.exists(value_path) else None


# --- CPU frequency cap ------------------------------------------------------
# One cpufreq "policy" per core cluster (hybrid CPUs: P-cores and E-cores have
# different ceilings). The cap is scaling_max_freq of every policy, never above
# that policy's own hardware maximum; "no cap" puts every policy back at it.
def cpu_policies():
    """[(policy_dir, min_khz, max_khz)] from cpuinfo_{min,max}_freq."""
    out = []
    for d in sorted(glob.glob(CPUFREQ_GLOB)):
        lo, hi = _read_int(d + "/cpuinfo_min_freq"), _read_int(d + "/cpuinfo_max_freq")
        if lo and hi:
            out.append((d, lo, hi))
    return out


def cpu_freq_range_mhz():
    """(lowest, highest) MHz the cap slider may use, or None without cpufreq."""
    pols = cpu_policies()
    if not pols:
        return None
    return (max(p[1] for p in pols) // 1000, max(p[2] for p in pols) // 1000)


def get_cpu_max_mhz():
    """The cap currently in force in MHz, or None when no cluster is below its
    hardware maximum."""
    capped = []
    for d, _lo, hi in cpu_policies():
        cur = _read_int(d + "/scaling_max_freq")
        if cur is not None and cur < hi:
            capped.append(cur)
    return max(capped) // 1000 if capped else None


def pstate_active():
    """True when the intel_pstate driver is in 'active' mode."""
    return _read(PSTATE_STATUS) == "active"


def _dbus_call(dest, path, method, *args, timeout=5):
    """Run one dbus-send system-bus call and return its stdout, or raise
    OSError with the daemon's own error text. A subprocess per call (rather
    than a persistent D-Bus client library) is deliberate: it's the only
    approach here that was actually verified to work reliably — a
    dbus-next-based client hung indefinitely on this exact system bus when
    read()ing a reply, and ops in this module are all simple one-shot
    request/response calls with no need to hold anything open."""
    try:
        result = subprocess.run(
            ["dbus-send", "--system", "--print-reply", "--dest=" + dest, path, method, *args],
            check=True, capture_output=True, timeout=timeout, text=True,
        )
        return result.stdout
    except FileNotFoundError as exc:
        raise OSError("dbus-send not available") from exc
    except subprocess.TimeoutExpired as exc:
        raise OSError("%s did not respond in time" % dest) from exc
    except subprocess.CalledProcessError as exc:
        msg = (exc.stderr or str(exc)).strip().splitlines()[-1] if exc.stderr else str(exc)
        raise OSError(msg) from exc


def get_power_mode():
    """The live profile as power-profiles-daemon itself sees it (one of
    POWER_MODES, "performance", or None if the daemon isn't reachable) —
    read via the same D-Bus property the GNOME quick-settings menu reads,
    not the raw sysfs file (see set_power_mode()'s docstring for why those
    two can disagree)."""
    try:
        out = _dbus_call(
            "org.freedesktop.UPower.PowerProfiles", "/org/freedesktop/UPower/PowerProfiles",
            "org.freedesktop.DBus.Properties.Get",
            "string:org.freedesktop.UPower.PowerProfiles", "string:ActiveProfile",
        )
    except OSError:
        return None
    m = re.search(r'string\s+"([^"]*)"', out)
    return m.group(1) if m else None


def set_power_mode(mode):
    """Change the live power profile via power-profiles-daemon's D-Bus API —
    deliberately NOT a write to PLATFORM_PROFILE. power-profiles-daemon owns
    that sysfs file (it's the one translating its own profile names to the
    platform driver's, e.g. "power-saver" -> "low-power" on this hardware)
    and is also the *only* thing GNOME's quick-settings menu reads from.
    Writing the sysfs file directly changes the raw value but never tells
    the daemon, so its cached ActiveProfile (and the menu) silently falls
    out of sync — confirmed directly: a raw sysfs write left the menu
    showing the old profile and reverted on the daemon's next policy pass.
    This call goes through the exact same D-Bus property the menu itself
    uses, so both always agree."""
    if mode not in POWER_MODES:
        raise ValueError("power mode must be one of: %s" % ", ".join(POWER_MODES))
    try:
        _dbus_call(
            "org.freedesktop.UPower.PowerProfiles", "/org/freedesktop/UPower/PowerProfiles",
            "org.freedesktop.DBus.Properties.Set",
            "string:org.freedesktop.UPower.PowerProfiles", "string:ActiveProfile",
            "variant:string:%s" % mode,
        )
    except OSError as exc:
        raise ValueError(str(exc)) from exc


def _set_active_profile_raw(name):
    """Like set_power_mode() but skips the POWER_MODES whitelist — the one
    legitimate internal use of "performance" in this whole app, see
    unstick_fan(). Never call this with user-supplied input."""
    _dbus_call(
        "org.freedesktop.UPower.PowerProfiles", "/org/freedesktop/UPower/PowerProfiles",
        "org.freedesktop.DBus.Properties.Set",
        "string:org.freedesktop.UPower.PowerProfiles", "string:ActiveProfile",
        "variant:string:%s" % name,
    )


def unstick_fan():
    """Recovery for a known HP Victus 16 EC bug: after some as-yet-unproven
    trigger (observed after rapid pwm1_enable writes; also observed after
    heavy power-profile D-Bus traffic during unrelated testing — the exact
    threshold isn't pinned down), the EC stops honoring ANY pwm1 write at
    all. The fan then sits pinned at whatever duty it last had — confirmed
    directly, twice, on real hardware: neither writing pwm1 again nor
    switching fan mode (0/1/2) gets any response, but cycling the ACPI power
    profile through "performance" (even for ~1.5s) reliably jolts the EC
    back into listening. Restores whatever profile was active before the
    jolt, defaulting to "balanced" if that wasn't one of POWER_MODES.
    """
    before = get_power_mode()
    target = before if before in POWER_MODES else "balanced"
    try:
        _set_active_profile_raw("power-saver")
        time.sleep(1.5)
        _set_active_profile_raw("performance")
        time.sleep(1.5)
        _set_active_profile_raw(target)
    except OSError as exc:
        raise ValueError(str(exc)) from exc


def lock_screen():
    """Lock every active session, via logind — same effect as the Ubuntu
    lock-screen shortcut."""
    try:
        _dbus_call("org.freedesktop.login1", "/org/freedesktop/login1",
                   "org.freedesktop.login1.Manager.LockSessions")
    except OSError as exc:
        raise ValueError(str(exc)) from exc


def unlock_screen():
    """Unlock every session. Callers MUST gate this behind their own
    confirmation (see fanctl_web.api's /api/system/unlock) — this D-Bus
    call itself takes no credential of any kind, it just unlocks."""
    try:
        _dbus_call("org.freedesktop.login1", "/org/freedesktop/login1",
                   "org.freedesktop.login1.Manager.UnlockSessions")
    except OSError as exc:
        raise ValueError(str(exc)) from exc


def is_sleep_blocked():
    """True if a previous set_sleep_blocked(True) is still in effect.

    Via systemd1's GetUnitFileState (not the ``systemctl`` CLI — this way
    nothing here needs systemd actually installed, just the D-Bus call,
    same as every other function in this module). Checks sleep.target only
    as a representative of all SLEEP_TARGETS, which set_sleep_blocked()
    always (un)masks together — one dbus-send call instead of four, since
    this runs on every tick."""
    try:
        out = _dbus_call("org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                         "org.freedesktop.systemd1.Manager.GetUnitFileState",
                         "string:" + SLEEP_TARGETS[0])
    except OSError:
        return False
    m = re.search(r'string\s+"([^"]*)"', out)
    return bool(m and m.group(1).startswith("masked"))


def set_sleep_blocked(blocked):
    """Runtime-mask (or unmask) every systemd sleep/suspend/hibernate target
    via systemd1's own D-Bus API, so NOTHING on this box can suspend it —
    not GNOME's idle timer, not the lid switch, not a stray `systemctl
    suspend` — until explicitly unblocked.

    Deliberately NOT logind's Inhibit() (a lock held open for the life of
    the process that requested it): that would silently stop protecting
    anything the moment this container restarts or crashes, which is
    exactly the failure mode to avoid for "never let this sleep while I'm
    remote". Masking is persistent systemd state on the HOST, independent
    of whether this container is even running, and "runtime" (not
    permanent) means it's gone on the next real reboot regardless, so a
    forgotten toggle can't survive a true restart either.
    """
    # No quotes around each element: dbus-send's array:string: parser only
    # wants those when a value itself contains a comma/space, and unlike a
    # shell invocation (which strips a word's own embedded quotes before
    # dbus-send ever sees them), subprocess.run() here hands argv straight
    # to execve — literal quote characters would reach dbus-send as part of
    # the value and get rejected as InvalidArgs.
    array_arg = "array:string:" + ",".join(SLEEP_TARGETS)
    try:
        if blocked:
            _dbus_call("org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                       "org.freedesktop.systemd1.Manager.MaskUnitFiles",
                       array_arg, "boolean:true", "boolean:true")
        else:
            _dbus_call("org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                       "org.freedesktop.systemd1.Manager.UnmaskUnitFiles",
                       array_arg, "boolean:true")
        # Mask/UnmaskUnitFiles only rewrite the symlinks on disk — confirmed
        # directly, the hard way: the box actually suspended twice (17:27 and
        # 18:09) hours after masking had supposedly been turned on, because
        # the RUNNING systemd manager keeps its old in-memory unit graph
        # until told to reload. `systemctl mask` always does this reload for
        # you; calling MaskUnitFiles over D-Bus directly does not. Without
        # this, every read (is_sleep_blocked, `systemctl is-enabled`) looked
        # correct — they check the filesystem, not the live daemon — while
        # the actual suspend path sailed right through regardless.
        _dbus_call("org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                   "org.freedesktop.systemd1.Manager.Reload")
    except OSError as exc:
        raise ValueError(str(exc)) from exc


SESSION_UID = int(os.environ.get("FANCTL_SESSION_UID", "1000"))
_SESSION_RUNTIME_DIR = "/run/user/%d" % SESSION_UID
AUTO_LOCK_KEY = "/org/gnome/desktop/screensaver/lock-enabled"


def _session_dconf(*args, timeout=5):
    """Run one dconf call against the desktop SESSION's own dconf — not the
    system bus everything else in this module uses. GNOME's "lock after
    idle" setting lives in dconf (a per-user store), which only the session's
    own bus can reach, and that bus flatly refuses a connection whose peer
    uid doesn't match the session owner (confirmed directly: as root it
    didn't error, it just never replied — SASL EXTERNAL auth silently
    stalling, not a D-Bus-level rejection). ``setpriv`` drops to that uid for
    just this one subprocess, the same way sudo/su would, so the connection
    presents as the right user without this whole process needing to run
    unprivileged.

    Reads don't actually go over that bus at all, which cost a real bug here
    once already: dconf's "read" is a local mmap of the user's own gvdb file
    (only "write" talks to the session's D-Bus writer service), resolved via
    $XDG_CONFIG_HOME — which inside this container pointed at fanctl's own
    /config, not the real desktop user's ~/.config, so every read silently
    saw an empty database and reported "never overridden" no matter what the
    real value was. XDG_CONFIG_HOME is overridden to /session-dconf for this
    subprocess only (see ../../docker-compose.yml's bind mount of the real
    ~/.config/dconf there, read-only — writes still go through the D-Bus
    service above, never through this mount)."""
    env = dict(os.environ)
    env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=%s/bus" % _SESSION_RUNTIME_DIR
    env["XDG_RUNTIME_DIR"] = _SESSION_RUNTIME_DIR
    env["XDG_CONFIG_HOME"] = "/session-dconf"
    try:
        result = subprocess.run(
            ["setpriv", "--reuid=%d" % SESSION_UID, "--regid=%d" % SESSION_UID, "--clear-groups",
             "dconf", *args],
            capture_output=True, timeout=timeout, text=True, env=env,
        )
    except FileNotFoundError as exc:
        raise OSError("setpriv/dconf not available") from exc
    except subprocess.TimeoutExpired as exc:
        raise OSError("session dconf did not respond in time") from exc
    if result.returncode != 0:
        raise OSError((result.stderr or "dconf failed").strip())
    return result.stdout.strip()


def is_auto_lock_enabled():
    """True/False, or None if the session bus isn't reachable (e.g.
    FANCTL_SESSION_UID pointing at a uid with no active desktop session)."""
    try:
        out = _session_dconf("read", AUTO_LOCK_KEY)
    except OSError:
        return None
    if out == "":
        return True  # never explicitly overridden -> GNOME's own schema default
    return out == "true"


def set_auto_lock(enabled):
    """Enable/disable GNOME locking the session after its idle timeout.
    Independent of lock_screen()/unlock_screen() (immediate, one-shot
    actions) and set_sleep_blocked() (whether the box can suspend at all) —
    this only governs whether idling asks for a password again afterwards."""
    try:
        _session_dconf("write", AUTO_LOCK_KEY, "true" if enabled else "false")
    except OSError as exc:
        raise ValueError(str(exc)) from exc


# --- backlight (internal display only) --------------------------------------
BACKLIGHT_GLOB = "/sys/class/backlight/*"


def _find_backlight():
    paths = sorted(glob.glob(BACKLIGHT_GLOB))
    return paths[0] if paths else None


def get_brightness():
    """0-100, or None if no backlight device is found."""
    bl = _find_backlight()
    if not bl:
        return None
    cur = _read_int(os.path.join(bl, "brightness"))
    mx = _read_int(os.path.join(bl, "max_brightness"))
    if cur is None or not mx:
        return None
    return round(cur / mx * 100)


# 0 on a backlight device doesn't mean "darkest" — it switches the panel's
# light off entirely (black screen, indistinguishable from the display being
# off). Confirmed the hard way: "minimum brightness" for night mode used to be
# 0 and blanked the laptop screen. 1% is the floor everywhere now.
MIN_BRIGHTNESS_PCT = 1
NIGHT_BRIGHTNESS_PCT = MIN_BRIGHTNESS_PCT


def set_brightness(pct):
    """pct: 1-100, scaled to this panel's own max_brightness (not a fixed
    0-255 range — that varies a lot between backlight drivers)."""
    if not isinstance(pct, int) or isinstance(pct, bool) or not MIN_BRIGHTNESS_PCT <= pct <= 100:
        raise ValueError("brightness must be an integer %d-100 (0 would switch the screen off)"
                         % MIN_BRIGHTNESS_PCT)
    bl = _find_backlight()
    if not bl:
        raise ValueError("no backlight device found")
    mx = _read_int(os.path.join(bl, "max_brightness"))
    if not mx:
        raise ValueError("backlight max_brightness unavailable")
    raw = max(0, min(mx, round(pct / 100 * mx)))
    try:
        with open(os.path.join(bl, "brightness"), "w") as f:
            f.write(str(raw) + "\n")
    except OSError as exc:
        raise ValueError(str(exc)) from exc


# --- external monitors (Mutter/Wayland — xrandr doesn't reach real outputs
# under Wayland, only Xwayland's virtual screen) -----------------------------
#
# Session bus again (see _session_dconf) — same setpriv treatment. Mutter's
# DisplayConfig.ApplyMonitorsConfig takes a deeply nested type that isn't
# realistically hand-written as dbus-send/gdbus command-line literals, so this
# shells out to a tiny inline script using dbus-next (a pure-Python D-Bus
# client) to build it as real typed Python data instead.
#
# Hard-won facts about Mutter's side, all confirmed live against a real
# 4-monitor setup (laptop panel + 3 externals):
#  * A config is silently IGNORED (the call still returns "ok", nothing on
#    screen changes) unless the enabled monitors form one connected block
#    whose top-left corner is (0, 0) — no gaps, no overlap. Disabling a
#    monitor in the middle of a layout therefore needs the remaining ones
#    re-laid-out, not just filtered; see _MUTTER_SCRIPT's layout().
#  * So never trust "ok": the script reads the state back and reports which
#    monitors are really enabled, and callers compare that to what they asked.
#  * Mode ids ("2560x1440@119.998") are per monitor and a DISABLED monitor has
#    no "is-current" mode any more, so the mode to restore has to be remembered
#    by the caller (see fanctl_web.control's known-geometry store).
#  * Applied as "temporary" (method 1), not "persistent" (2): a persistent
#    night-mode config would also be what Mutter re-applies on the next
#    hotplug/boot for this set of monitors, i.e. night mode silently outliving
#    the session. Temporary falls back to the user's own saved layout.
_MUTTER_SCRIPT = r"""
import asyncio, json, re, sys
from dbus_next.aio import MessageBus
from dbus_next import BusType, Message

DEST = "org.gnome.Mutter.DisplayConfig"
PATH = "/org/gnome/Mutter/DisplayConfig"

async def call(bus, member, signature=None, body=None):
    kwargs = dict(destination=DEST, path=PATH, interface=DEST, member=member)
    if signature:
        kwargs.update(signature=signature, body=body)
    return await asyncio.wait_for(bus.call(Message(**kwargs)), timeout=8)

def parse(body):
    serial, monitors, logical, _props = body
    live = {}
    for x, y, scale, transform, primary, lms, _p in logical:
        for mm in lms:
            live[mm[0]] = dict(x=x, y=y, scale=scale, transform=transform, primary=bool(primary))
    out = []
    for spec, modes, props in monitors:
        conn, vendor, product, serial_s = spec
        cur = pref = None
        mlist = []
        for mode_id, w, h, refresh, _ps, _scales, mprops in modes:
            m = dict(id=mode_id, w=w, h=h, refresh=refresh)
            mlist.append(m)
            flags = {k: v.value for k, v in mprops.items()}
            if flags.get("is-current"):
                cur = m
            if flags.get("is-preferred"):
                pref = m
        builtin = props["is-builtin"].value if "is-builtin" in props else conn.startswith(("eDP", "LVDS"))
        entry = dict(connector=conn, vendor=vendor, product=product, serial=serial_s,
                     builtin=bool(builtin), enabled=conn in live,
                     mode=cur or pref or (mlist[0] if mlist else None),
                     mode_ids=[m["id"] for m in mlist],
                     _modes={m["id"]: m for m in mlist})
        entry.update(live.get(conn, {}))
        out.append(entry)
    return serial, out

def touching(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    if ax + aw == bx or bx + bw == ax:
        return min(ay + ah, by + bh) > max(ay, by)
    if ay + ah == by or by + bh == ay:
        return min(ax + aw, bx + bw) > max(ax, bx)
    return False

def overlapping(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return not (ax + aw <= bx or bx + bw <= ax or ay + ah <= by or by + bh <= ay)

def valid(rects):
    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            if overlapping(rects[i], rects[j]):
                return False
    seen, todo = {0}, [0]
    while todo:
        i = todo.pop()
        for j in range(len(rects)):
            if j not in seen and touching(rects[i], rects[j]):
                seen.add(j)
                todo.append(j)
    return len(seen) == len(rects)

def layout(items):
    # items: dicts with x, y (maybe None), w, h. Keeps the user's own
    # arrangement if the subset still forms one valid block; otherwise packs
    # them left to right by their original order. Returns [(x, y)].
    if all(i["x"] is not None and i["y"] is not None for i in items):
        minx = min(i["x"] for i in items)
        miny = min(i["y"] for i in items)
        rects = [(i["x"] - minx, i["y"] - miny, i["w"], i["h"]) for i in items]
        if valid(rects):
            return [(r[0], r[1]) for r in rects]
    order = sorted(range(len(items)), key=lambda k: (items[k]["x"] if items[k]["x"] is not None else 10**9,
                                                    items[k]["y"] if items[k]["y"] is not None else 0))
    pos = {}
    x = 0
    for k in order:
        pos[k] = (x, 0)
        x += items[k]["w"]
    return [pos[k] for k in range(len(items))]

async def main():
    bus = await asyncio.wait_for(MessageBus(bus_type=BusType.SESSION).connect(), timeout=5)
    action = sys.argv[1]
    if action == "casts":
        # Live screen-cast / remote-desktop sessions (OBS, portals, ...):
        # Mutter exports one object per session under .../Session.
        async def kids(dest, path):
            try:
                r = await asyncio.wait_for(bus.call(Message(
                    destination=dest, path=path, member="Introspect",
                    interface="org.freedesktop.DBus.Introspectable")), timeout=5)
                return re.findall(r'<node name="([^"]+)"', r.body[0])
            except Exception:
                return []
        n = 0
        for d, p in (("org.gnome.Mutter.ScreenCast", "/org/gnome/Mutter/ScreenCast/Session"),
                     ("org.gnome.Mutter.RemoteDesktop", "/org/gnome/Mutter/RemoteDesktop/Session")):
            n += len(await kids(d, p))
        print(json.dumps({"casts": n}))
        return
    serial, mons = parse((await call(bus, "GetCurrentState")).body)
    if action == "info":
        print(json.dumps({"monitors": [{k: v for k, v in m.items() if k != "_modes"} for m in mons]}))
        return

    spec = json.loads(sys.argv[2])
    by_conn = {m["connector"]: m for m in mons}
    items = []
    for e in spec:
        m = by_conn.get(e["connector"])
        if not m or not e.get("enabled") or not m["mode"]:
            continue
        mode = m["_modes"].get(e.get("mode_id")) or m["mode"]
        scale = float(e.get("scale") or 1.0)
        transform = int(e.get("transform") or 0)
        lw, lh = (mode["h"], mode["w"]) if transform in (1, 3, 5, 7) else (mode["w"], mode["h"])
        items.append(dict(connector=e["connector"], mode_id=mode["id"], scale=scale, transform=transform,
                          primary=bool(e.get("primary")), x=e.get("x"), y=e.get("y"),
                          w=round(lw / scale), h=round(lh / scale)))
    if not items:
        print("error: refusing to disable every monitor", file=sys.stderr)
        sys.exit(1)
    positions = layout(items)
    primaries = [i for i in items if i["primary"]]
    primary_conn = (primaries[0] if len(primaries) == 1 else
                    min(zip(items, positions), key=lambda t: (t[1][0], t[1][1]))[0])["connector"]
    body = [[pos[0], pos[1], i["scale"], i["transform"], i["connector"] == primary_conn,
             [[i["connector"], i["mode_id"], {}]]] for i, pos in zip(items, positions)]
    await call(bus, "ApplyMonitorsConfig", "uua(iiduba(ssa{sv}))a{sv}", [serial, 1, body, {}])
    await asyncio.sleep(0.8)
    _serial, after = parse((await call(bus, "GetCurrentState")).body)
    print(json.dumps({"enabled": [m["connector"] for m in after if m["enabled"]]}))

asyncio.run(main())
"""


def _session_mutter(*args, timeout=14):
    env = dict(os.environ)
    env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=%s/bus" % _SESSION_RUNTIME_DIR
    env["XDG_RUNTIME_DIR"] = _SESSION_RUNTIME_DIR
    try:
        result = subprocess.run(
            ["setpriv", "--reuid=%d" % SESSION_UID, "--regid=%d" % SESSION_UID, "--clear-groups",
             "python3", "-c", _MUTTER_SCRIPT, *args],
            capture_output=True, timeout=timeout, text=True, env=env,
        )
    except FileNotFoundError as exc:
        raise OSError("setpriv/python3 not available") from exc
    except subprocess.TimeoutExpired as exc:
        raise OSError("mutter did not respond in time") from exc
    if result.returncode != 0:
        raise OSError((result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "mutter call failed"))
    return result.stdout.strip()


INTERNAL_CONNECTOR = "eDP-1"


def get_displays():
    """Every monitor Mutter currently knows about, enabled or not:
    [{"connector","vendor","product","serial","builtin","enabled","mode":
    {"id","w","h","refresh"},"mode_ids":[...], + x/y/scale/transform/primary
    only when enabled}], or None if the session bus isn't reachable."""
    try:
        return json.loads(_session_mutter("info"))["monitors"]
    except (OSError, ValueError, KeyError):
        return None


def active_casts():
    """Number of live screen-cast / remote-desktop sessions on the desktop
    (OBS capturing a monitor, a portal screenshare...), or None if unknown.
    Switching a captured monitor off tears that stream down inside GNOME
    Shell, and the shell has segfaulted doing so — taking the whole login
    session (every app and agent) with it. Callers must not drop monitors
    while this is > 0."""
    try:
        return int(json.loads(_session_mutter("casts"))["casts"])
    except (OSError, ValueError, KeyError):
        return None


def apply_displays(spec):
    """spec: one entry per monitor to consider —
    {"connector","enabled","x","y","scale","transform","primary","mode_id"}.
    Disabled/absent entries end up off; the enabled ones are laid out as one
    valid block (see the notes above). Returns the connectors that are
    REALLY enabled afterwards, read back from Mutter — compare that to what
    you asked for rather than trusting the call to have taken effect."""
    try:
        return json.loads(_session_mutter("apply", json.dumps(spec)))["enabled"]
    except (OSError, ValueError, KeyError) as exc:
        raise ValueError(str(exc)) from exc


def read_state():
    """Snapshot the current state for display. All reads are unprivileged."""
    fan_path = find_fan_pwm()
    fan_mode = _read_int(fan_path) if fan_path else None

    no_turbo = _read_int(NO_TURBO)
    max_perf = _read_int(MAX_PERF)
    min_perf = _read_int(MIN_PERF)
    if min_perf is None:
        min_perf = DEFAULT_MIN_PERF

    # The slider position the UI should show: 0 when turbo is fully disabled,
    # otherwise the current performance cap.
    if no_turbo == 1:
        turbo_value = 0
    else:
        turbo_value = max_perf

    return {
        "fan_path": fan_path,
        "fan_mode": fan_mode,          # 0, 2, or None
        "pstate_active": pstate_active(),
        "no_turbo": no_turbo,          # 0, 1, or None
        "max_perf_pct": max_perf,      # int or None
        "min_perf_pct": min_perf,      # int (>=fallback)
        "turbo_value": turbo_value,    # 0..100 or None
        "cpu_max_mhz": get_cpu_max_mhz(),  # frequency cap in MHz, None = no cap
        "power_mode": get_power_mode(),  # "power-saver"/"balanced"/"performance"/None
        "sleep_blocked": is_sleep_blocked(),
        "auto_lock_enabled": is_auto_lock_enabled(),  # True/False/None
        "brightness": get_brightness(),  # 0-100 or None; cheap sysfs read, unlike
                                          # list_connectors() which isn't in here
                                          # on purpose — it shells out a whole
                                          # python3+dbus-next subprocess, too slow
                                          # to afford on every tick.
    }


def plan_writes(op, arg):
    """Validate a command and return the list of ``(path, value)`` writes to make.

    This is the *only* gate deciding what the root helper may touch. It raises
    ``ValueError`` on anything not explicitly allowed, and it derives every path
    itself from the whitelist — the caller supplies only ``op`` and ``arg``.
    """
    if op == "fan":
        if str(arg) not in ("0", "2"):
            raise ValueError("fan mode must be 0 or 2")
        fan_path = find_fan_pwm()
        if not fan_path:
            raise ValueError("hp hwmon fan interface not found")
        return [(fan_path, str(arg))]

    if op == "turbo":
        try:
            pct = int(arg)
        except (TypeError, ValueError):
            raise ValueError("turbo must be an integer 0-100")
        if not 0 <= pct <= 100:
            raise ValueError("turbo must be between 0 and 100")
        if not pstate_active():
            raise ValueError("intel_pstate is not active")
        if pct == 0:
            # The real 0%: turn Intel Turbo Boost fully off.
            return [(NO_TURBO, "1")]
        # Any positive value: make sure turbo is on, then cap max performance.
        # (The driver clamps values below min_perf_pct up to that floor.)
        return [(NO_TURBO, "0"), (MAX_PERF, str(pct))]

    if op == "cpu_max_mhz":
        # CPU frequency cap in MHz; 0 = remove the cap (back to each cluster's maximum).
        try:
            mhz = int(arg)
        except (TypeError, ValueError):
            raise ValueError("cpu max frequency must be an integer (MHz, 0 = no cap)")
        pols = cpu_policies()
        if not pols:
            raise ValueError("cpufreq is not available")
        lo, hi = cpu_freq_range_mhz()
        if mhz != 0 and not lo <= mhz <= hi:
            raise ValueError("cpu max frequency must be %d-%d MHz (or 0 for no cap)" % (lo, hi))
        return [(d + "/scaling_max_freq",
                 str(pmax if mhz == 0 else max(pmin, min(pmax, mhz * 1000))))
                for d, pmin, pmax in pols]

    if op == "curve":
        # Live curve enforcement: called repeatedly (every couple seconds) by
        # the GUI's tick loop with the percent its profile prescribes for the
        # current temperature. Puts the fan in duty-cycle mode (1) and writes
        # the corresponding 0-255 value every time, so a dropped write or a
        # brief EC hiccup can't leave a stale duty cycle in place for long.
        #
        # The enable write itself is skipped once it already reads "1":
        # a curve session runs this every tick for as long as the GUI stays
        # open (hours to days), and re-sending the same mode switch to the
        # EC that many times turned out to be able to wedge it — the fans
        # got stuck pinned at a fixed high RPM, deaf to any further write
        # (enable, value, or even switching to mode 0/2), until a
        # platform_profile cycle jolted the EC back. Only writing it on an
        # actual transition cuts that traffic to once per curve-engage.
        try:
            pct = int(arg)
        except (TypeError, ValueError):
            raise ValueError("curve percent must be an integer 0-100")
        if not 0 <= pct <= 100:
            raise ValueError("curve percent must be between 0 and 100")
        enable_path = find_fan_pwm()
        value_path = find_fan_pwm_value()
        if not enable_path or not value_path:
            raise ValueError("hp hwmon fan interface not found")
        raw = int(round(pct / 100 * 255))
        raw = max(0, min(255, raw))
        writes = []
        if _read(enable_path) != "1":
            writes.append((enable_path, "1"))
        writes.append((value_path, str(raw)))
        return writes

    raise ValueError("unknown command: %s" % op)


# --- NVIDIA GPU clock cap ---------------------------------------------------
# The laptop firmware locks the GPU power limit (nvidia-smi -pl is refused:
# "not supported in current scope"), but locking the graphics clock range
# works and is fully reversible (-rgc). Needs root: the web container has it.
GPU_CLOCK_MIN_MHZ = 210    # lowest clock the driver accepts on this GPU
GPU_CLOCK_MAX_MHZ = 3105   # RTX 4070 Laptop max boost


def set_gpu_clock_cap(mhz):
    """Cap the GPU's graphics clock at ``mhz`` (int), or remove the cap
    (``None``). Raises ValueError with nvidia-smi's own message on failure."""
    if mhz is None:
        cmd = ["nvidia-smi", "-rgc"]
    else:
        if isinstance(mhz, bool) or not isinstance(mhz, int) \
                or not GPU_CLOCK_MIN_MHZ <= mhz <= GPU_CLOCK_MAX_MHZ:
            raise ValueError("gpu clock must be %d-%d MHz" % (GPU_CLOCK_MIN_MHZ, GPU_CLOCK_MAX_MHZ))
        cmd = ["nvidia-smi", "-lgc", "%d,%d" % (GPU_CLOCK_MIN_MHZ, mhz)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("nvidia-smi unavailable: %s" % exc)
    if r.returncode != 0:
        raise ValueError((r.stdout + r.stderr).strip().splitlines()[0] if (r.stdout + r.stderr).strip()
                         else "nvidia-smi failed")
