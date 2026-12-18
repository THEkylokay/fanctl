"""Locates and imports the real fanctl logic (core/curves/settings/sensors).

This web app does not reimplement any hardware or persistence logic — it
imports the exact same modules the desktop app (../../app) uses, so there is
a single source of truth for what gets written to sysfs and how profiles are
read/saved. In the Docker image these files are copied to /app/fanctl_core
(see ../../Dockerfile); in a source checkout they're found at ../../app
relative to this file, same candidate-list idea as bin/fanctl's launcher.
"""

import os
import sys

_candidates = [
    os.environ.get("FANCTL_CORE_DIR"),
    "/app/fanctl_core",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "app"),
]

for _d in _candidates:
    if _d and os.path.exists(os.path.join(_d, "core.py")):
        sys.path.insert(0, os.path.abspath(_d))
        break
else:
    raise RuntimeError("fanctl_web: could not locate core.py (set FANCTL_CORE_DIR)")

import core      # noqa: E402,F401
import display   # noqa: E402,F401
import curves    # noqa: E402,F401
import sensors   # noqa: E402,F401
import settings  # noqa: E402,F401
import windows   # noqa: E402,F401
