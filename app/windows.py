"""Window placement rules: client of the `fanctl-windows` GNOME Shell extension (D-Bus org.fanctl.Windows).

Why an extension and not a plain script: only the shell can move windows on Wayland. Why not the
existing "Deja Window": it remembers a window's screen as Mutter's monitor NUMBER, which changes
from one boot to the next (DisplayLink screens enumerate late and in any order), so windows came
back on the wrong screen. Here a screen is identified by its EDID key (the same `vendor|product|serial`
as display.py) and the window's position is stored relative to that screen.

A rule, one per application (WM_CLASS):
    {id, enabled, auto, screen, x, y, w, h, maximized, workspace}
x, y: offset from the screen's top-left corner; auto: follow the window when it is moved by hand.

Like display.py this runs both on the desktop and inside the fanctl-web container, hence `gdbus`.
Everything is blocking: call it from a worker thread.
"""

import ast
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import display  # noqa: E402  (shares the D-Bus plumbing)

_W = ("org.fanctl.Windows", "/org/fanctl/Windows")
EXT_UUID = "fanctl-windows@kylokay.local"
_FIELDS = ("id", "enabled", "auto", "screen", "x", "y", "w", "h", "maximized", "workspace")


def _gv(s):
    """A Python string as a GVariant text literal (what gdbus expects on its command line)."""
    return "'" + str(s).replace("\\", "\\\\").replace("'", "\\'") + "'"


def _call(method, *args, timeout=6):
    out = display._gdbus(_W[0], _W[1], "org.fanctl.Windows." + method, *args, timeout=timeout)
    try:
        return ast.literal_eval(out)[0]
    except (ValueError, SyntaxError, IndexError) as exc:
        raise RuntimeError("unexpected answer from org.fanctl.Windows") from exc


def available():
    try:
        _call("State", timeout=2)
        return True
    except Exception:
        return False


def state():
    """{options, rules: {id: rule}, layout: [{index,key,connector,x,y,w,h,primary}], open: {id: [titles]}}"""
    return json.loads(_call("State"))


def set_rule(rule):
    clean = {k: rule.get(k) for k in _FIELDS if k in rule}
    if not clean.get("id"):
        raise ValueError("règle sans identifiant")
    return json.loads(_call("SetRule", _gv(json.dumps(clean))))


def delete_rule(rule_id):
    _call_void("DeleteRule", _gv(rule_id))


def capture(rule_id):
    """Learn the rule from the window as it is right now."""
    return json.loads(_call("Capture", _gv(rule_id)))


def apply(rule_id=None):
    """Put the open windows back where their rules say. Returns how many were moved."""
    return int(_call("Apply", _gv(rule_id)) if rule_id else _call("ApplyAll"))


def set_options(options):
    _call_void("SetOptions", _gv(json.dumps(options)))


def _call_void(method, *args):
    display._gdbus(_W[0], _W[1], "org.fanctl.Windows." + method, *args, timeout=6)
