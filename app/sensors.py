"""Read temperatures and fan speeds straight from the kernel.

psensor (and `sensors`) are just frontends over the kernel's hwmon interface and
libsensors — so fanctl doesn't need psensor running at all. We read the same
hwmon sysfs files directly, plus the NVIDIA dGPU (only when it's already powered,
so we never wake a suspended GPU just to read a temperature).
"""

import glob
import os
import subprocess

HWMON_GLOB = "/sys/class/hwmon/hwmon*"


def _read(path):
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


def _hwmon_by_name():
    out = {}
    for h in sorted(glob.glob(HWMON_GLOB)):
        n = _read(os.path.join(h, "name"))
        if n:
            out.setdefault(n, h)
    return out


def _coretemp(h):
    """Return (package_temp, hottest_core) in °C from a coretemp hwmon."""
    pkg = mx = None
    for t in sorted(glob.glob(os.path.join(h, "temp*_input"))):
        label = _read(t[:-len("_input")] + "_label") or ""
        v = _read_int(t)
        if v is None:
            continue
        c = v // 1000
        if label.startswith("Package"):
            pkg = c
        elif label.startswith("Core"):
            mx = c if mx is None else max(mx, c)
    return pkg, mx


def _gpu():
    """NVIDIA dGPU temperature in °C, or None.

    Returns ('active', temp), ('asleep', None) to show it's suspended, or None
    when there is no NVIDIA GPU. Never wakes a runtime-suspended GPU.
    """
    dev = None
    for p in glob.glob("/sys/bus/pci/devices/*"):
        if _read(os.path.join(p, "vendor")) != "0x10de":
            continue
        cls = _read(os.path.join(p, "class")) or ""
        if cls.startswith("0x0300") or cls.startswith("0x0302"):
            dev = p
            break
    if dev is None:
        return None
    if _read(os.path.join(dev, "power/runtime_status")) != "active":
        return ("asleep", None)
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=temperature.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2)
        if r.returncode == 0 and r.stdout.strip():
            return ("active", int(r.stdout.strip().splitlines()[0]))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return ("asleep", None)


def cpu_package_temp():
    """CPU package temperature in °C, or None if coretemp isn't available.

    Used by the curve-control loop, which only cares about this one number.
    """
    by = _hwmon_by_name()
    if "coretemp" not in by:
        return None
    pkg, _mx = _coretemp(by["coretemp"])
    return pkg


def gpu_temp():
    """NVIDIA dGPU temperature in °C, or None if absent/asleep.

    Used by the curve-control loop. Never wakes a suspended GPU (see _gpu()).
    """
    g = _gpu()
    if g is None:
        return None
    return g[1]  # ("asleep", None) or ("active", temp)


def hottest_temp():
    """Highest currently-available reading across every sensor (CPU package,
    CPU max core, GPU, NVMe, board), or None if nothing is available.

    Used by the single fan curve: whichever component is hottest right now
    is what the curve reacts to, since this hardware has only one PWM channel
    for both fans — there's no way to react to CPU and GPU independently.
    """
    vals = [c for _, _, c in read()["temps"] if c is not None]
    return max(vals) if vals else None


def read(include_gpu=True):
    """Curated snapshot for the UI.

    Returns {"temps": [(key, label, celsius|None)],
             "fans":  [(key, label, rpm)],
             "pwm_pct": int|None}.
    """
    by = _hwmon_by_name()
    temps = []

    if "coretemp" in by:
        pkg, mx = _coretemp(by["coretemp"])
        if pkg is not None:
            temps.append(("cpu", "CPU (package)", pkg))
        if mx is not None:
            temps.append(("cpu_max", "CPU (max core)", mx))

    if include_gpu:
        g = _gpu()
        if g is not None:
            temps.append(("gpu", "GPU", g[1]))  # None -> shown as asleep

    if "nvme" in by:
        v = _read_int(os.path.join(by["nvme"], "temp1_input"))
        if v is not None:
            temps.append(("nvme", "NVMe SSD", v // 1000))

    if "acpitz" in by:
        v = _read_int(os.path.join(by["acpitz"], "temp1_input"))
        if v is not None:
            temps.append(("board", "Board (ACPI)", v // 1000))

    fans = []
    pwm_pct = None
    if "hp" in by:
        h = by["hp"]
        for f in sorted(glob.glob(os.path.join(h, "fan*_input"))):
            base = os.path.basename(f).replace("_input", "")   # "fan1"
            rpm = _read_int(f)
            if rpm is not None:
                fans.append((base, "Fan " + base.replace("fan", ""), rpm))
        raw = _read_int(os.path.join(h, "pwm1"))
        if raw is not None:
            pwm_pct = round(raw / 255 * 100)

    return {"temps": temps, "fans": fans, "pwm_pct": pwm_pct}
