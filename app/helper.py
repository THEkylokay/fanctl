#!/usr/bin/python3
"""Privileged helper for fanctl. Runs as root (spawned via pkexec).

Two modes:

  helper.py --daemon      Read one command per line from stdin, apply it, and
                          print a reply ("ready", "ok", or "err <msg>"). The GUI
                          starts one long-lived daemon so the user is asked for a
                          password only once, at launch.

  helper.py <op> <arg>    Apply a single command and exit. Used by the CLI.

The set of things this program will write is fixed by ``core.plan_writes``; it
never writes a path chosen by the caller, so the worst an attacker who reaches
the pipe can do is toggle the fan / turbo — the same thing the UI offers.

Safety net: mode "curve" (fan pwm_enable=1, a real duty-cycle knob) only stays
correct as long as something keeps re-writing it as temperature changes — that
"something" is the GUI's tick loop, which lives only as long as the GUI window
is open. If this daemon's stdin closes (GUI closed or crashed) or it is killed
while a curve was engaged, it hands control back to firmware (mode 2) as its
last act before exiting, so the fan never gets stuck at a duty cycle nothing
is watching over anymore.
"""

import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import core  # noqa: E402

_curve_engaged = False


def apply(op, arg):
    """Perform the validated writes for one command, or raise ValueError/OSError."""
    if op == "power_mode":
        # Not a sysfs write — goes through power-profiles-daemon's D-Bus API
        # instead (see core.set_power_mode's docstring for why).
        core.set_power_mode(arg)
        return
    for path, value in core.plan_writes(op, arg):
        with open(path, "w") as f:
            f.write(value + "\n")


def _safe_revert():
    """If a curve was engaged, hand fan control back to firmware (mode 2)."""
    global _curve_engaged
    if not _curve_engaged:
        return
    try:
        apply("fan", "2")
    except Exception:
        pass
    _curve_engaged = False


def _handle_signal(signum, frame):
    _safe_revert()
    sys.exit(0)


def _run_daemon():
    global _curve_engaged
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    print("ready", flush=True)
    try:
        for line in sys.stdin:
            parts = line.split()
            if not parts:
                continue
            if parts[0] == "quit":
                break
            op = parts[0]
            arg = parts[1] if len(parts) > 1 else ""
            try:
                apply(op, arg)
                if op == "curve":
                    _curve_engaged = True
                elif op == "fan":
                    _curve_engaged = False
                print("ok", flush=True)
            except Exception as exc:  # report to client, keep serving
                print("err " + str(exc).replace("\n", " "), flush=True)
    finally:
        # Runs on "quit", on stdin EOF (parent process died), and on any
        # exception that escapes the loop — the one place this must not skip.
        _safe_revert()
    return 0


def main(argv):
    if os.geteuid() != 0:
        sys.stderr.write("fanctl helper must run as root\n")
        return 1

    if argv and argv[0] == "--daemon":
        return _run_daemon()

    if argv:
        op = argv[0]
        arg = argv[1] if len(argv) > 1 else ""
        try:
            apply(op, arg)
            return 0
        except Exception as exc:
            sys.stderr.write("error: %s\n" % exc)
            return 1

    sys.stderr.write("usage: helper.py --daemon | <op> <arg>\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
