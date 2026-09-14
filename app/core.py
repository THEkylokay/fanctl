"""Shared fanctl logic: sysfs path detection, state reads, and the write whitelist.

Everything here runs as an unprivileged user *except* the writes described by
``plan_writes`` — those are executed by :mod:`helper` running as root. Keeping
the whitelist here means the GUI, the CLI and the root helper all agree on
exactly what is allowed to change, and the root helper never writes a path that
was chosen by the (untrusted) caller.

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
import os

# --- sysfs locations -------------------------------------------------------
HWMON_GLOB = "/sys/class/hwmon/hwmon*"
PSTATE_DIR = "/sys/devices/system/cpu/intel_pstate"
PSTATE_STATUS = os.path.join(PSTATE_DIR, "status")
MAX_PERF = os.path.join(PSTATE_DIR, "max_perf_pct")
MIN_PERF = os.path.join(PSTATE_DIR, "min_perf_pct")
NO_TURBO = os.path.join(PSTATE_DIR, "no_turbo")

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


def pstate_active():
    """True when the intel_pstate driver is in 'active' mode."""
    return _read(PSTATE_STATUS) == "active"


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

    if op == "curve":
        # Live curve enforcement: called repeatedly (every couple seconds) by
        # the GUI's tick loop with the percent its profile prescribes for the
        # current temperature. Puts the fan in duty-cycle mode (1) and writes
        # the corresponding 0-255 value every time, so a dropped write or a
        # brief EC hiccup can't leave a stale duty cycle in place for long.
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
        return [(enable_path, "1"), (value_path, str(raw))]

    raise ValueError("unknown command: %s" % op)
