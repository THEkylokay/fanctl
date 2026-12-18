"""Custom fan curve profiles: data model, evaluation, and disk persistence.

A curve is a list of (temp_celsius, percent) points, editable only in the
40-90 °C range. Hard rules enforced everywhere (editor AND evaluate()), not
just as UI suggestions:

  * below the lowest point's temperature -> flat, use that point's percent
  * at 90 °C or above -> always 100 % (non-negotiable safety ceiling)
  * below that, the curve can never dip under the smooth floor traced by
    FLOOR_ON_POINTS (CPU boost on) or FLOOR_OFF_POINTS (CPU boost off) — see
    below — you can always go higher, never lower
  * between points the curve is a monotone cubic (PCHIP): smooth, no
    overshoot, never decreasing between two non-decreasing points
  * at most MAX_POINTS points per curve (the pinned 90 °C point included)
  * the coldest point in any curve always sits at exactly MIN_TEMP (40) and
    can only move vertically — this is enforced by the GUI's edit handlers,
    not here, since it's about point *identity* during a drag rather than a
    pure function of (points, temp).

There is a single curve, driven by the hottest of all live sensor readings
(CPU package, CPU max core, GPU, NVMe, board) — not a separate curve per
component. An earlier version tried two curves (CPU/GPU) combined with max(),
but this hardware has exactly one PWM channel driving both fans together (no
per-fan control exists at all — confirmed directly: only pwm1/pwm1_enable
exist, there is no pwm2), so two curves could never actually behave
independently; a single "whatever's hottest" curve gives the same real-world
result with a much simpler UI. Up to 8 saved profiles; there is no default —
it starts empty, and a newly created profile starts at DEFAULT_CURVE (which
exactly traces the floor).

A profile is a full preset, not just a curve: it also carries the CPU turbo
% that goes with it (``turbo_pct``, an int 0-100, or None if this profile
has no turbo setting attached). Selecting a profile re-applies that turbo %
live alongside its curve, e.g. "this curve + 50% turbo" as one saved combo —
turbo isn't gated by fan mode the way the curve is, so it applies regardless
of whether Manual is currently selected. A brand new profile starts with
``turbo_pct: None`` (no turbo change on selection) until explicitly saved.

Same story for ``power_mode`` (one of core.POWER_MODES — "low-power" or
"balanced" — or None if this profile has no power-mode setting attached):
selecting a profile re-applies it live, same as turbo_pct, independent of
fan mode.

And again for ``sleep_blocked``/``auto_lock_enabled`` (bool or None each,
fanctl-web only — see fanctl_web.control): a profile can pin "block
suspend"/"auto-lock after idle" to a specific on/off, so e.g. a "night mode"
profile can carry sleep_blocked=False while a "perf" profile carries
sleep_blocked=True, and picking one applies its own choice. None means this
profile doesn't touch that setting on selection, same as the others.

Same again for ``brightness`` (internal screen, 1-100), ``displays`` (the
connectors that should be on) and ``night_mode`` (bool) — all fanctl-web only.

Profiles are stored per-user (no root needed) at ~/.config/fanctl/profiles.json.
"""

import json
import os
import shutil

import core

MIN_TEMP = 40
MAX_TEMP = 90
MAX_PROFILES = 20
MAX_POINTS = 30

# The minimum possible curve — below this, the curve editor and evaluate()
# both refuse to go. The anchors are joined by a smooth monotone cubic (see
# _smooth), never straight segments, so there is no cliff: the fan ramps up
# progressively and only reaches 100 % at exactly 90 °C.
#
# CPU boost ON runs a lot hotter, so its floor is higher; with boost OFF the
# CPU cannot realistically get near 90 °C and the floor is lower (only the
# 90 °C = 100 % ceiling is common to both).
FLOOR_ON_POINTS = [(40, 0), (62, 0), (70, 14), (80, 20), (83, 32), (85, 50),
                   (87, 67), (89, 88), (90, 100)]
FLOOR_OFF_POINTS = [(40, 0), (62, 0), (70, 10), (80, 16), (84, 22), (86, 30),
                    (88, 48), (89, 70), (90, 100)]
FLOOR_POINTS = FLOOR_ON_POINTS  # historical name: the strictest (boost ON) floor
# New profiles start exactly on the strict floor; you can always drag higher.
DEFAULT_CURVE = [[t, p] for t, p in FLOOR_ON_POINTS]

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "fanctl")
PROFILES_PATH = os.path.join(CONFIG_DIR, "profiles.json")


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _smooth(points, temp_c):
    """Monotone cubic (Fritsch-Carlson PCHIP) through pre-sorted points with
    strictly increasing temperatures; flat below the first point and above
    the last one. It is C1-smooth and never overshoots, so a flat run stays
    flat and a rising run never wiggles. Mirrored 1:1 by curveMath.js."""
    n = len(points)
    if temp_c <= points[0][0]:
        return float(points[0][1])
    if temp_c >= points[-1][0]:
        return float(points[-1][1])
    if n == 2:
        (t0, p0), (t1, p1) = points
        return p0 + (temp_c - t0) / (t1 - t0) * (p1 - p0)
    h = [points[i + 1][0] - points[i][0] for i in range(n - 1)]
    delta = [(points[i + 1][1] - points[i][1]) / h[i] for i in range(n - 1)]
    d = [0.0] * n
    for i in range(1, n - 1):
        if delta[i - 1] * delta[i] > 0:
            w1 = 2 * h[i] + h[i - 1]
            w2 = h[i] + 2 * h[i - 1]
            d[i] = (w1 + w2) / (w1 / delta[i - 1] + w2 / delta[i])

    def edge(h0, h1, d0, d1):
        v = ((2 * h0 + h1) * d0 - h0 * d1) / (h0 + h1)
        if v * d0 <= 0:
            return 0.0
        if d0 * d1 <= 0 and abs(v) > 3 * abs(d0):
            return 3 * d0
        return v

    d[0] = edge(h[0], h[1], delta[0], delta[1])
    d[-1] = edge(h[-1], h[-2], delta[-1], delta[-2])
    k = 0
    while k < n - 2 and temp_c > points[k + 1][0]:
        k += 1
    x = (temp_c - points[k][0]) / h[k]
    x2, x3 = x * x, x * x * x
    return ((2 * x3 - 3 * x2 + 1) * points[k][1] + (x3 - 2 * x2 + x) * h[k] * d[k]
            + (-2 * x3 + 3 * x2) * points[k + 1][1] + (x3 - x2) * h[k] * d[k + 1])


def floor_value(temp_c, boost=True):
    """Unrounded floor at temp_c: boost True -> strict (CPU boost on) floor,
    False -> lower (boost off) floor, None -> the lowest of the two (used to
    store points without tying them to the boost state of the moment)."""
    if boost is None:
        return min(_smooth(FLOOR_ON_POINTS, temp_c), _smooth(FLOOR_OFF_POINTS, temp_c))
    return _smooth(FLOOR_ON_POINTS if boost else FLOOR_OFF_POINTS, temp_c)


def min_percent_for_temp(temp_c, boost=True):
    """Hard floor: the curve can never be told to run below this percent at
    this temperature, regardless of what a profile stores."""
    return int(round(floor_value(temp_c, boost)))


def normalize_points(points, boost=None):
    """Clamp/dedupe/sort raw points and guarantee the curve reaches (90, 100).

    Assumes ``points`` is non-empty. Returns a new sorted list; does not
    mutate the input. Each point's percent is also floor-clamped for its own
    temperature (see min_percent_for_temp; ``boost=None`` = the lowest floor,
    evaluate() applies the real one for the live boost state) and the list is
    capped at MAX_POINTS, the pinned 90 °C point included.
    """
    cleaned = {}
    for t, p in points:
        t = int(clamp(round(t), MIN_TEMP, MAX_TEMP))
        p = int(clamp(round(p), 0, 100))
        p = max(p, min_percent_for_temp(t, boost))
        cleaned[t] = p  # later duplicate at the same temp wins
    cleaned[MAX_TEMP] = 100  # 90C is always pinned to 100%, no exceptions
    ordered = sorted(cleaned.items())
    if len(ordered) > MAX_POINTS:
        ordered = ordered[:MAX_POINTS - 1] + [ordered[-1]]
    return [list(pt) for pt in ordered]


def curve_value(points, temp_c, boost=True):
    """Unrounded fan percent a curve prescribes at temp_c (float, may be
    fractional) — smooth curve, then floor clamp. ``points`` must be non-empty."""
    if temp_c >= MAX_TEMP:
        return 100.0
    norm = normalize_points(points, boost)
    return max(_smooth(norm, temp_c), floor_value(temp_c, boost))


def evaluate(points, temp_c, boost=True):
    """Return the fan percent (0-100, int) a curve prescribes at temp_c.

    ``points`` may be empty -> returns None (no valid curve to run).
    The safety floors (see min_percent_for_temp) are applied as a final
    clamp on the result, so no combination of stored points or interpolation
    can produce a value below the floor for a given temperature — even a
    hand-edited profiles.json can't bypass this. ``boost`` is the live CPU
    boost state (strict floor when True, the default and the safe choice).
    """
    if not points:
        return None if temp_c < MAX_TEMP else 100
    return int(round(curve_value(points, temp_c, boost)))


# --- persistence -------------------------------------------------------
#
# A saved curve is precious (it's hand-tuned by the user) and this project's
# own on-disk format has already changed once mid-development (a short-lived
# two-curve "cpu"/"gpu" layout). To make sure a future format change never
# silently drops a saved profile again:
#   - load() recognizes every historical shape this project has used and
#     migrates it, rather than just returning empty for anything unexpected
#   - save() keeps one rolling backup (profiles.json.bak) of whatever was on
#     disk immediately before the write
#   - load() falls back to that backup if the live file can't be read at all
# If a *future* format change is made, add a branch to load() for the shape
# being replaced (see the "cpu"/"gpu" branch below for the pattern) instead
# of just letting old files fall through to empty.

FORMAT_VERSION = 1  # bumped only if the current {"profiles", "selected_id"}
                    # shape itself ever changes; unknown to old fanctl builds,
                    # which is fine — they just ignore the extra key.


def _empty_store():
    return {"profiles": [], "selected_id": None}


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _parse_turbo_pct(p):
    """Best-effort read of a profile's optional turbo_pct: an int 0-100, or
    None if absent/invalid — never raises, since a malformed value here
    shouldn't sink the whole profile the way a bad point would."""
    v = p.get("turbo_pct") if isinstance(p, dict) else None
    if v is None:
        return None
    try:
        v = int(v)
    except (TypeError, ValueError):
        return None
    return v if 0 <= v <= 100 else None


def _parse_power_mode(p):
    """Best-effort read of a profile's optional power_mode: one of
    core.POWER_MODES, or None if absent/invalid (same spirit as
    _parse_turbo_pct — a bad value here never sinks the whole profile)."""
    v = p.get("power_mode") if isinstance(p, dict) else None
    return v if v in core.POWER_MODES else None


def _parse_bool_or_none(p, key):
    """Best-effort read of a profile's optional boolean field (sleep_blocked,
    auto_lock_enabled): True/False, or None if absent/invalid/not attached —
    same "never sinks the whole profile" spirit as the other optional
    fields above."""
    v = p.get(key) if isinstance(p, dict) else None
    return v if isinstance(v, bool) else None


def _parse_brightness(p):
    """Internal-screen brightness 1-100 (0 would switch the panel off, see
    core.MIN_BRIGHTNESS_PCT), or None if absent/invalid."""
    v = p.get("brightness") if isinstance(p, dict) else None
    if isinstance(v, bool) or not isinstance(v, int):
        return None
    return v if core.MIN_BRIGHTNESS_PCT <= v <= 100 else None


def _parse_cpu_max_mhz(p):
    """CPU frequency cap (MHz) attached to a profile, or None (not attached)."""
    v = p.get("cpu_max_mhz") if isinstance(p, dict) else None
    if isinstance(v, bool) or not isinstance(v, int):
        return None
    return v if 100 <= v <= 20000 else None


def _parse_screen_levels(p):
    """Per-screen brightness attached to a profile: {"vendor|product|serial": 0-100}
    (screens identified by EDID, see display.py), or None if not attached."""
    v = p.get("screen_levels") if isinstance(p, dict) else None
    if not isinstance(v, dict):
        return None
    out = {k: int(x) for k, x in v.items()
           if isinstance(k, str) and k and isinstance(x, (int, float))
           and not isinstance(x, bool) and 0 <= x <= 100}
    return out or None


def _parse_displays(p):
    """Connectors that should be ON when this profile is selected (every
    other connected monitor goes off), or None if not attached. An empty
    list is treated as not attached: nothing here may ever blank everything."""
    v = p.get("displays") if isinstance(p, dict) else None
    if not isinstance(v, list):
        return None
    names = [c for c in v if isinstance(c, str) and c]
    return names or None


def _parse_single_store(data):
    """Parse the current {"profiles": [...], "selected_id": ...} shape."""
    raw_profiles = data.get("profiles") if isinstance(data, dict) else None
    profiles = []
    if isinstance(raw_profiles, list):
        for p in raw_profiles[:MAX_PROFILES]:
            try:
                profiles.append({
                    "id": str(p["id"]),
                    "name": str(p["name"]),
                    "points": [[int(t), int(pct)] for t, pct in p["points"]],
                    "turbo_pct": _parse_turbo_pct(p),
                    "power_mode": _parse_power_mode(p),
                    "sleep_blocked": _parse_bool_or_none(p, "sleep_blocked"),
                    "auto_lock_enabled": _parse_bool_or_none(p, "auto_lock_enabled"),
                    "brightness": _parse_brightness(p),
                    "cpu_max_mhz": _parse_cpu_max_mhz(p),
                    "screen_levels": _parse_screen_levels(p),
                    "displays": _parse_displays(p),
                    "night_mode": _parse_bool_or_none(p, "night_mode"),
                })
            except (KeyError, TypeError, ValueError):
                continue
    selected_id = data.get("selected_id") if isinstance(data, dict) else None
    return {"profiles": profiles, "selected_id": selected_id}


def load():
    """Return {"profiles": [...], "selected_id": str|None}. Never raises.

    Tries the live file, then its backup, then gives up to an empty store —
    and recognizes prior on-disk formats along the way (see module docstring
    above) so a fanctl update never silently erases a saved curve.
    """
    data = _read_json(PROFILES_PATH)
    if data is None:
        data = _read_json(PROFILES_PATH + ".bak")
    if not isinstance(data, dict):
        return _empty_store()

    if "profiles" in data:
        return _parse_single_store(data)

    if "cpu" in data or "gpu" in data:
        # The short-lived two-curve (CPU/GPU) format: migrate by keeping the
        # CPU source's profiles (CPU was the default/primary curve a user
        # would have set up first), falling back to GPU's if CPU was empty.
        migrated = _parse_single_store(data.get("cpu") or {})
        if migrated["profiles"]:
            return migrated
        return _parse_single_store(data.get("gpu") or {})

    return _empty_store()


def save(store):
    """Persist {"profiles": [...], "selected_id": ...} to disk.

    Keeps one rolling backup of whatever was there before this write, so a
    corrupted or unexpectedly-shaped write still leaves a recovery point —
    see load()'s fallback to it.
    """
    os.makedirs(CONFIG_DIR, exist_ok=True)
    if os.path.exists(PROFILES_PATH):
        try:
            shutil.copyfile(PROFILES_PATH, PROFILES_PATH + ".bak")
        except OSError:
            pass  # best-effort; never block a real save over a backup failure
    to_write = dict(store)
    to_write["version"] = FORMAT_VERSION
    tmp = PROFILES_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(to_write, f, indent=2)
    os.replace(tmp, PROFILES_PATH)


def duplicate_name(name, existing, max_len=40):
    """Name for a copy of a profile: "<name> (copie)", then "(copie 2)"... Never collides
    (case-insensitively) with ``existing`` names; the original name is cut to fit ``max_len``."""
    taken = {str(n).strip().lower() for n in existing}
    n = 1
    while True:
        suffix = " (copie)" if n == 1 else " (copie %d)" % n
        cand = name.strip()[:max(1, max_len - len(suffix))].rstrip() + suffix
        if cand.lower() not in taken:
            return cand
        n += 1


def new_profile_id(existing):
    used = {p["id"] for p in existing}
    n = 1
    while ("p%d" % n) in used:
        n += 1
    return "p%d" % n
