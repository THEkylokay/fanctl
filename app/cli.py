#!/usr/bin/python3
"""fanctl command-line interface.

The GUI is the main way to drive fanctl, but these subcommands stay available
for scripting. Privileged changes go through the same root helper the GUI uses
(one pkexec prompt per command here, since the CLI is not long-lived).
"""

import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import core  # noqa: E402

HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "helper.py")


def _apply(op, arg):
    """Run one privileged command via pkexec. Returns True on success."""
    rc = subprocess.call(["pkexec", sys.executable, HELPER, op, str(arg)])
    return rc == 0


FAN_LABELS = {
    core.FAN_MAX_EFFORT: "maximum effort (0)",
    core.FAN_CURVE: "manual / fan curve (1) — GUI-only, driven live by the fanctl window",
    core.FAN_FIRMWARE: "auto (2)",
}


def cmd_status():
    s = core.read_state()
    fan = FAN_LABELS.get(s["fan_mode"], str(s["fan_mode"]))
    print("fan mode:   %s" % fan)
    print("pstate:     %s" % ("active" if s["pstate_active"] else "inactive"))
    if s["no_turbo"] == 1:
        print("turbo:      OFF (disabled)")
    else:
        print("turbo:      on")
    if s["max_perf_pct"] is not None:
        print("cpu cap:    %d%%  (floor %d%%)" % (s["max_perf_pct"], s["min_perf_pct"]))
    return 0


def cmd_debug():
    print("intel_pstate status:", core._read(core.PSTATE_STATUS))
    print("no_turbo:           ", core._read(core.NO_TURBO))
    print("max_perf_pct:       ", core._read(core.MAX_PERF))
    print("min_perf_pct:       ", core._read(core.MIN_PERF))
    print("fan pwm_enable:     ", core.find_fan_pwm(), "=", core._read(core.find_fan_pwm() or ""))
    return 0


def cmd_toggle():
    s = core.read_state()
    target = 2 if s["fan_mode"] == 0 else 0
    return 0 if _apply("fan", target) else 1


def cmd_turbo(arg):
    if arg is None:
        print("usage: fanctl turbo <0-100|on|off>", file=sys.stderr)
        return 2
    low = str(arg).lower()
    if low == "off":
        arg = 0
    elif low == "on":
        arg = 100
    return 0 if _apply("turbo", arg) else 1


def cmd_screens(args):
    """List screens, or set one: fanctl screens set <connector|name part> <0-100>."""
    import display
    screens = display.discover()
    if not args or args[0] == "list":
        for s in sorted(screens, key=lambda s: (s.x, s.y)):
            lv = "?" if s.level is None else "%d%%" % round(s.level * 100)
            print("%-9s %-22s %-9s %5s  %s" % (s.connector, s.name, s.backend, lv, s.note))
        return 0
    if args[0] == "set" and len(args) == 3:
        key = args[1].lower()
        hit = [s for s in screens if key == s.connector.lower() or key in s.name.lower()]
        if len(hit) != 1:
            print("fanctl screens: %s screen matches %r" % ("no" if not hit else "several", args[1]), file=sys.stderr)
            return 2
        try:
            display.set_level(hit[0], float(args[2]) / 100.0)
        except Exception as e:  # noqa: BLE001
            print("fanctl screens: %s" % e, file=sys.stderr)
            return 1
        print("%s -> %s%% (%s)" % (hit[0].connector, args[2], hit[0].backend))
        return 0
    print("usage: fanctl screens [list | set <connector|name> <0-100>]", file=sys.stderr)
    return 2


def usage():
    print(
        "fanctl — fan & CPU turbo control\n\n"
        "  fanctl                 launch the GUI (default)\n"
        "  fanctl gui             launch the GUI\n"
        "  fanctl status          show current fan mode and turbo state\n"
        "  fanctl 0 | 2           set fan mode (0 = Maximum Effort, 2 = Auto)\n"
        "  fanctl -s              toggle fan mode (0 <-> 2)\n"
        "                         (custom fan curves are GUI-only: fanctl gui)\n"
        "  fanctl turbo <0-100>   cap CPU max performance (0 = disable turbo)\n"
        "  fanctl turbo on|off    turbo fully on (100%) / disabled\n"
        "  fanctl screens         list screens and their brightness back-end\n"
        "  fanctl screens set <connector|name> <0-100>   set one screen's brightness\n"
        "  fanctl debug           dump raw intel_pstate values\n"
    )


def main(argv):
    if not argv or argv[0] == "gui":
        import gui
        return gui.main()

    cmd = argv[0]
    if cmd == "status":
        return cmd_status()
    if cmd == "debug":
        return cmd_debug()
    if cmd == "screens":
        return cmd_screens(argv[1:])
    if cmd == "-s":
        return cmd_toggle()
    if cmd in ("0", "2"):
        return 0 if _apply("fan", cmd) else 1
    if cmd == "turbo":
        return cmd_turbo(argv[1] if len(argv) > 1 else None)
    if cmd in ("-h", "--help", "help"):
        usage()
        return 0

    usage()
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
