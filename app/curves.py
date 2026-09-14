"""Custom fan curve profiles: data model, evaluation, and disk persistence.

A curve is a list of (temp_celsius, percent) points, editable only in the
40-90 °C range. Hard rules enforced everywhere (editor AND evaluate()), not
just as UI suggestions:

  * below the lowest point's temperature -> flat, use that point's percent
  * at 90 °C or above -> always 100 % (non-negotiable safety ceiling)
  * below that, the curve can never dip under the piecewise-linear floor
    traced by FLOOR_POINTS (see below) — you can always go higher, never lower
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

Profiles are stored per-user (no root needed) at ~/.config/fanctl/profiles.json.
"""

import json
import os
import shutil

MIN_TEMP = 40
MAX_TEMP = 90
MAX_PROFILES = 8

# The minimum possible curve, as a set of connected points (not a step
# function) — below this, the curve editor and evaluate() both refuse to go.
# New profiles start exactly here; you can always drag points higher.
FLOOR_POINTS = [(40, 0), (50, 0), (60, 0), (70, 15), (75, 25), (80, 40), (90, 100)]
DEFAULT_CURVE = [[t, p] for t, p in FLOOR_POINTS]

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "fanctl")
PROFILES_PATH = os.path.join(CONFIG_DIR, "profiles.json")


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _interp(points, temp_c):
    """Piecewise-linear interpolation through pre-sorted (temp, percent)
    points; flat below the first point and above the last one."""
    if temp_c <= points[0][0]:
        return points[0][1]
    if temp_c >= points[-1][0]:
        return points[-1][1]
    for (t0, p0), (t1, p1) in zip(points, points[1:]):
        if t0 <= temp_c <= t1:
            if t1 == t0:
                return p1
            frac = (temp_c - t0) / (t1 - t0)
            return p0 + frac * (p1 - p0)
    return points[-1][1]  # unreachable given the bounds checks above


def min_percent_for_temp(temp_c):
    """Hard floor: the curve can never be told to run below this percent at
    this temperature, regardless of what a profile stores — traced by the
    connected FLOOR_POINTS rather than a flat step function."""
    return int(round(_interp(FLOOR_POINTS, temp_c)))


def normalize_points(points):
    """Clamp/dedupe/sort raw points and guarantee the curve reaches (90, 100).

    Assumes ``points`` is non-empty. Returns a new sorted list; does not
    mutate the input. Each point's percent is also floor-clamped for its own
    temperature (see min_percent_for_temp) — belt and suspenders alongside
    the same floor applied to evaluate()'s final result, so the editor's
    displayed points and the live behaviour never disagree.
    """
    cleaned = {}
    for t, p in points:
        t = int(clamp(round(t), MIN_TEMP, MAX_TEMP))
        p = int(clamp(round(p), 0, 100))
        p = max(p, min_percent_for_temp(t))
        cleaned[t] = p  # later duplicate at the same temp wins
    if MAX_TEMP in cleaned:
        cleaned[MAX_TEMP] = 100  # 90C is always pinned to 100%, no exceptions
    ordered = sorted(cleaned.items())
    if ordered[-1][0] != MAX_TEMP:
        ordered.append((MAX_TEMP, 100))
    return [list(pt) for pt in ordered]


def evaluate(points, temp_c):
    """Return the fan percent (0-100, int) a curve prescribes at temp_c.

    ``points`` may be empty -> returns None (no valid curve to run).
    The safety floors (see min_percent_for_temp) are applied as a final
    clamp on the result, so no combination of stored points or interpolation
    can produce a value below the floor for a given temperature — even a
    hand-edited profiles.json can't bypass this.
    """
    if not points:
        return None if temp_c < MAX_TEMP else 100
    norm = normalize_points(points)
    result = int(round(_interp(norm, temp_c)))
    return max(result, min_percent_for_temp(temp_c))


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


def new_profile_id(existing):
    used = {p["id"] for p in existing}
    n = 1
    while ("p%d" % n) in used:
        n += 1
    return "p%d" % n
