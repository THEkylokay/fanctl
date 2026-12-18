#!/usr/bin/python3
"""fanctl GUI — live sensors, fan/CPU-turbo control, and a custom fan curve.

Layout is fixed, never rearranges with window size — a 2x2 grid: sensors
top-left, fan mode + CPU turbo top-right, the fan curve graph bottom-left,
profiles (tabs + save/delete) bottom-right. Profiles are full presets, not
just a curve: each one also carries a CPU turbo % (see curves.py's
docstring), so switching profiles re-applies both together.

Fan has three real modes on this hardware (confirmed by direct testing):
  0 = "Maximum Effort" — fixed override, fans locked at full blast
  1 = custom curve — a real 0-255 duty knob, driven live by this app
  2 = "Auto" — firmware decides, and on this hardware it has a known bug
      (can leave both fans at 0 RPM for a minute+ after regaining control)

There is exactly one physical PWM channel on this hardware — confirmed
directly: only pwm1/pwm1_enable exist, there's no pwm2, no per-fan control of
any kind. fan1 and fan2 are read-only tachometers; pwm1 is the only speed
knob, and it drives both fans together. An earlier version tried two curves
(CPU/GPU) combined with max(), on the theory that a cool GPU shouldn't get
extra cooling forced on it just because the CPU is hot — but since there's
only one shared output, that combination is mathematically indistinguishable
from a single curve driven by whichever sensor is hottest, which is what this
version does directly: one curve, driven by the hottest of all live sensors
(CPU package, CPU max core, GPU, NVMe, board).

A curve only keeps being enforced as long as this GUI is open and its tick
loop keeps re-evaluating temperature -> duty. If the app closes or crashes
while a curve is engaged, the root helper hands control back to Auto (mode 2)
on its own as its last act — see helper.py's `_safe_revert`. This app never
leaves the fan pinned at a stale duty cycle with nothing watching it.

There's also a standing safety net independent of any of this: if any sensor
hits 90 C while a fan reads 0 RPM (the known Auto-mode bug), the app forces
Manual mode with 100% right then, regardless of what the user had set.
"""

import copy
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import simpledialog

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import core      # noqa: E402
import curves    # noqa: E402
import sensors   # noqa: E402
import settings  # noqa: E402
import screens_window  # noqa: E402

HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "helper.py")

# --- palette -----------------------------------------------------------
BG = "#1e1f2b"
CARD = "#2a2c3d"
FG = "#e8e9f2"
MUTED = "#9aa0b5"
ACCENT = "#5b8cff"
DANGER = "#ff6b6b"
WARN = "#e0a23a"
OK = "#4ec08a"
TROUGH = "#3a3d52"
GRID_LINE = "#3a3d52"
POINT_FILL = "#ffffff"
ANCHOR_COLOR = "#ff6b6b"  # the pinned 90C->100% marker: always red, never draggable

WARN_C = 60   # deg C: sensor label turns amber at/above
HOT_C = 80    # deg C: sensor label turns red at/above (the user's own ceiling)
STRESS_C = 90  # deg C: at/above this + a stalled fan, force 100% no matter what

TICK_MS = 1000  # main loop cadence — fast enough to give the smoothing below
                # a few real samples inside its window, not just one or two

# Two-stage smoothing for the curve's fan output, so a brief spike-then-drop
# eases the fan back down instead of snapping it the instant the peak passes:
#   1. the INPUT temperature is a rolling average over the last
#      TEMP_SMOOTHING_WINDOW_S seconds, not a single instantaneous reading
#   2. the OUTPUT percentage then follows that: an increase in the target
#      applies immediately (reacting fast to rising heat matters), but a
#      decrease is rate-limited to settle over up to FAN_RELEASE_SECONDS
#      instead of dropping straight to the new, lower value
# On top of both, FAN_SPEED_MARGIN_PCT is added to whatever the curve itself
# would say, as a flat safety cushion.
# The emergency stress override (see _check_stress_override) deliberately
# bypasses all of this — it reacts to the raw instantaneous reading with no
# delay and no margin logic, straight to 100%.
TEMP_SMOOTHING_WINDOW_S = 3.0
FAN_RELEASE_SECONDS = 5.0
FAN_SPEED_MARGIN_PCT = 2

# curve canvas geometry (fixed size; the editor doesn't need to stretch)
CV_W, CV_H = 220, 120
CV_ML, CV_MR, CV_MT, CV_MB = 32, 10, 10, 20
CV_PLOT_W = CV_W - CV_ML - CV_MR
CV_PLOT_H = CV_H - CV_MT - CV_MB


def temp_color(c):
    if c is None:
        return MUTED
    if c >= HOT_C:
        return DANGER
    if c >= WARN_C:
        return WARN
    return OK


class PrivilegedHelper:
    """Owns the pkexec root-helper subprocess and a serial command queue.

    All pipe I/O runs on one background thread so the Tk loop never blocks;
    replies come back through callbacks the GUI hops onto the Tk thread.
    """

    def __init__(self, on_auth):
        self._on_auth = on_auth
        self._proc = None
        self._q = queue.Queue()
        self._thread = None
        self.authenticated = False

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _spawn(self):
        try:
            self._proc = subprocess.Popen(
                ["pkexec", sys.executable, HELPER, "--daemon"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, bufsize=1,
            )
        except OSError:
            return False
        line = self._proc.stdout.readline()  # blocks until password entered
        return line.strip() == "ready"

    def _run(self):
        ok = self._spawn()
        self.authenticated = ok
        self._on_auth(ok)
        if not ok:
            return
        while True:
            item = self._q.get()
            if item is None:
                break
            op, arg, cb = item
            reply = ""
            try:
                self._proc.stdin.write("%s %s\n" % (op, arg))
                self._proc.stdin.flush()
                reply = self._proc.stdout.readline()
            except (BrokenPipeError, ValueError, OSError):
                reply = ""
            if reply == "":
                self.authenticated = False
                cb(False, "helper stopped")
                self._on_auth(False)
                break
            reply = reply.strip()
            if reply == "ok":
                cb(True, "")
            elif reply.startswith("err"):
                cb(False, reply[3:].strip())
            else:
                cb(False, reply)

    def send(self, op, arg, cb):
        if self.authenticated:
            self._q.put((op, str(arg), cb))

    def stop(self):
        self._q.put(None)
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.stdin.write("quit\n")
                self._proc.stdin.flush()
            except (BrokenPipeError, ValueError, OSError):
                pass
            try:
                self._proc.terminate()
            except OSError:
                pass


class FanctlApp:
    def __init__(self, root):
        self.root = root
        self.dragging = False
        self.state = core.read_state()
        self.temp_rows = {}
        self.fan_rows = {}

        # --- curve/profile state ---
        store = curves.load()
        self.profiles = store["profiles"]
        self.selected_id = store["selected_id"]
        if self.selected_id not in {p["id"] for p in self.profiles}:
            self.selected_id = self.profiles[0]["id"] if self.profiles else None
        self.editing_points = self._points_of(self.selected_id)
        self._pin_left_anchor()
        self._dirty = False
        self._drag_idx = None
        self._drag_x_locked = False

        self.curve_active = False  # True whenever "Manual" is the selected fan mode
        self._last_applied_pct = None
        self._stress_override = False  # True while the 90C/0RPM safety net is driving
        self._temp_history = []  # [(monotonic_timestamp, temp_c), ...] for smoothing
        self._eased_pct = None    # the output-side release smoothing's current value
        self._eased_at = None     # monotonic timestamp of the last _ease_toward() call
        self._startup_restored = False  # guards _restore_startup_settings to run once

        self.helper = PrivilegedHelper(
            on_auth=lambda ok: self.root.after(0, self._on_auth, ok))

        self._build_ui()
        self._sync_from_hardware(move_slider=True)
        self._refresh_sensors()
        self._rebuild_profile_tabs()
        self._redraw_curve()
        self._update_curve_controls_state()
        self._update_curve_onoff_badge()
        self._update_profile_turbo_label()
        self._set_controls_enabled(False)

        self._apply_minsize()

        self.helper.start()  # prompt for the password once, up front
        self.root.after(TICK_MS, self._tick)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _points_of(self, profile_id):
        for p in self.profiles:
            if p["id"] == profile_id:
                return [list(pt) for pt in p["points"]]
        return []

    def _pin_left_anchor(self):
        """Guarantee the coldest point in the curve sits at exactly MIN_TEMP
        (40) — self-heals data saved before this rule existed, so a stray old
        profile can't reopen the "gap on the left of the graph" bug this
        exists to prevent."""
        if not self.editing_points:
            return
        idx = min(range(len(self.editing_points)),
                 key=lambda i: self.editing_points[i][0])
        self.editing_points[idx][0] = curves.MIN_TEMP

    # -- UI -------------------------------------------------------------
    def _build_ui(self):
        r = self.root
        r.title("fanctl")
        r.configure(bg=BG)
        r.geometry("900x830")

        tk.Label(r, text="fanctl", bg=BG, fg=FG,
                 font=("Sans", 20, "bold")).pack(pady=(14, 0))
        tk.Label(r, text="sensors · fan · CPU turbo · curve", bg=BG, fg=MUTED,
                 font=("Sans", 10)).pack()

        self.banner = tk.Frame(r, bg=CARD)
        self.banner.pack(fill="x", padx=16, pady=(12, 6))
        self.banner_lbl = tk.Label(self.banner, text="Authenticating…", bg=CARD,
                                   fg=MUTED, font=("Sans", 10), anchor="w")
        self.banner_lbl.pack(side="left", padx=12, pady=8)
        self.unlock_btn = tk.Button(self.banner, text="Unlock",
                                    command=self._unlock, bg=ACCENT, fg="white",
                                    relief="flat", activebackground=ACCENT,
                                    padx=12, bd=0, cursor="hand2")
        tk.Button(self.banner, text="Screens", command=self._open_screens, bg=CARD,
                  fg=FG, relief="flat", activebackground=ACCENT, padx=12, bd=0,
                  cursor="hand2").pack(side="right", padx=8, pady=6)

        self.content = tk.Frame(r, bg=BG)
        self.content.pack(fill="both", expand=True, padx=16, pady=4)
        for col in (0, 1):
            self.content.grid_columnconfigure(col, weight=1)
        self.content.grid_rowconfigure(0, weight=1)
        self.content.grid_rowconfigure(1, weight=1)

        self.sensors_card = self._build_sensors_card(self.content)
        self.controls_card = self._build_controls_card(self.content)
        self.curves_card = self._build_curves_card(self.content)
        self.profiles_card = self._build_profiles_card(self.content)

        self._apply_layout()

        self.footer = tk.Label(r, text="", bg=BG, fg=MUTED, font=("Sans", 8))
        self.footer.pack(pady=(2, 10))

    def _open_screens(self):
        # Per-screen brightness (laptop backlight / DDC / software veil): see display.py.
        win = getattr(self, "_screens_win", None)
        if win is not None and win.win.winfo_exists():
            win.win.lift()
            return
        self._screens_win = screens_window.ScreensWindow(self.root)

    def _apply_minsize(self):
        """Compute the window's real minimum size from each card's own fixed
        minimum size (set directly on the card frames at construction —
        see _build_sensors_card / _build_controls_card / _build_curves_card),
        by measuring the natural total layout once rather than hand-adding up
        font-dependent chrome heights (title, banner, footer, padding, ...).
        Card sizes themselves were derived the same way, by hand, during
        layout tuning (see docs/debug-dimensions-howto.md) — that covers all
        four cards: sensors, controls, curves, profiles.
        """
        self.root.update_idletasks()
        self.root.minsize(self.root.winfo_reqwidth(), self.root.winfo_reqheight())

    def _apply_layout(self):
        # Fixed 2x2 arrangement, never changes with window size:
        #   sensors  | controls
        #   curves   | profiles
        self.sensors_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8), pady=(0, 8))
        self.controls_card.grid(row=0, column=1, sticky="nsew", pady=(0, 8))
        self.curves_card.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
        self.profiles_card.grid(row=1, column=1, sticky="nsew")

    # -- sensors card -----------------------------------------------------
    def _build_sensors_card(self, parent):
        # Fixed minimum size (230x425), chosen by hand via the debug overlay.
        # pack_propagate(False) makes this a genuine floor the grid will never
        # shrink below; sticky="nsew" in _apply_layout still lets it grow
        # bigger than this if the window is given extra room.
        card = tk.Frame(parent, bg=CARD, width=230, height=425)
        card.pack_propagate(False)

        tk.Label(card, text="Temperatures", bg=CARD, fg=FG,
                 font=("Sans", 12, "bold"), anchor="w").pack(fill="x", padx=12, pady=(12, 4))
        self.temps_body = tk.Frame(card, bg=CARD)
        self.temps_body.pack(fill="x")

        tk.Label(card, text="Fans", bg=CARD, fg=FG,
                 font=("Sans", 12, "bold"), anchor="w").pack(fill="x", padx=12, pady=(14, 4))
        self.fans_body = tk.Frame(card, bg=CARD)
        self.fans_body.pack(fill="x")

        self.pwm_lbl = tk.Label(card, text="", bg=CARD, fg=MUTED,
                                font=("Sans", 9), anchor="w")
        self.pwm_lbl.pack(fill="x", padx=12, pady=(10, 0))
        return card

    def _row(self, parent, store, key, label, value, color):
        row = store.get(key)
        if row is None:
            fr = tk.Frame(parent, bg=CARD)
            fr.pack(fill="x", padx=12, pady=2)
            nl = tk.Label(fr, text=label, bg=CARD, fg=MUTED, font=("Sans", 10),
                          anchor="w")
            nl.pack(side="left")
            vl = tk.Label(fr, text=value, bg=CARD, fg=color,
                          font=("Sans", 12, "bold"), anchor="e")
            vl.pack(side="right")
            store[key] = (nl, vl)
        else:
            nl, vl = row
            nl.configure(text=label)
            vl.configure(text=value, fg=color)

    def _refresh_sensors(self):
        data = sensors.read()
        for key, label, c in data["temps"]:
            value = "asleep" if c is None else "%d°C" % c
            self._row(self.temps_body, self.temp_rows, key, label, value,
                      temp_color(c))
        for key, label, rpm in data["fans"]:
            self._row(self.fans_body, self.fan_rows, key, label, "%d RPM" % rpm,
                      DANGER if rpm == 0 else FG)
        if data["pwm_pct"] is not None:
            self.pwm_lbl.configure(text="Fan duty: %d%%" % data["pwm_pct"])
        return data

    # -- controls card (fan mode + turbo) ----------------------------------
    def _build_controls_card(self, parent):
        # Fixed minimum size (270x425), chosen by hand via the debug overlay.
        card = tk.Frame(parent, bg=CARD, width=270, height=425)
        card.pack_propagate(False)

        tk.Label(card, text="Fan mode", bg=CARD, fg=FG,
                 font=("Sans", 12, "bold"), anchor="w").pack(fill="x", padx=12, pady=(12, 2))
        btn_row = tk.Frame(card, bg=CARD)
        btn_row.pack(fill="x", padx=12, pady=(2, 4))
        self.fan_btns = {}
        # "Maximum\nEffort · 0" is split onto 2 explicit lines so all 3
        # buttons fit inside this card's fixed 270px width — a single-line
        # "Maximum Effort · 0" doesn't fit next to two more buttons at that
        # width, and Tk's own wraplength wrapping isn't reliable enough here
        # to trust with just 3 buttons' worth of space to fit into.
        modes = ((core.FAN_MAX_EFFORT, "Maximum\nEffort · 0"),
                (core.FAN_CURVE, "Manual · 1"),
                (core.FAN_FIRMWARE, "Auto · 2"))
        for i, (mode, label) in enumerate(modes):
            pad = (0, 3) if i == 0 else (3, 0) if i == len(modes) - 1 else (3, 3)
            b = tk.Button(btn_row, text=label, relief="flat", bd=0, height=2,
                          font=("Sans", 8), cursor="hand2",
                          command=lambda m=mode: self._set_fan(m))
            b.pack(side="left", expand=True, fill="x", padx=pad)
            self.fan_btns[mode] = b
        tk.Label(card, text="Maximum Effort = fans locked at full blast · "
                 "Manual = follows the Fan Curve panel · Auto = "
                 "firmware-controlled (has a known 0-RPM startup bug on "
                 "this hardware)",
                 bg=CARD, fg=MUTED, font=("Sans", 8), anchor="w", justify="left",
                 wraplength=300).pack(fill="x", padx=12, pady=(0, 10))

        tk.Label(card, text="CPU Turbo", bg=CARD, fg=FG,
                 font=("Sans", 12, "bold"), anchor="w").pack(fill="x", padx=12, pady=(6, 2))
        body = tk.Frame(card, bg=CARD)
        body.pack(fill="both", expand=True, padx=12, pady=(4, 6))

        ticks = tk.Frame(body, bg=CARD, width=30)
        ticks.pack(side="left", fill="y")
        ticks.pack_propagate(False)
        for val in (100, 75, 50, 25, 0):
            tk.Label(ticks, text=str(val), bg=CARD, fg=MUTED, font=("Sans", 8)).place(
                relx=1.0, rely=(100 - val) / 100.0, anchor="e",
                y=(6 if val == 100 else -6 if val == 0 else 0))

        self.slider = tk.Scale(
            body, from_=100, to=0, orient="vertical", showvalue=False, bg=CARD,
            fg=FG, troughcolor=TROUGH, highlightthickness=0, activebackground=ACCENT,
            sliderrelief="flat", width=24, sliderlength=30, bd=0, length=240,
            command=self._on_slide)
        self.slider.pack(side="left", padx=(4, 16))
        self.slider.bind("<ButtonPress-1>", lambda e: setattr(self, "dragging", True))
        self.slider.bind("<ButtonRelease-1>", self._on_slider_release)

        readout = tk.Frame(body, bg=CARD)
        readout.pack(side="left", fill="both", expand=True)
        self.turbo_value_lbl = tk.Label(readout, text="—", bg=CARD, fg=ACCENT,
                                        font=("Sans", 30, "bold"))
        self.turbo_value_lbl.pack(anchor="w", pady=(20, 0))
        self.turbo_status_lbl = tk.Label(readout, text="", bg=CARD, fg=MUTED,
                                         font=("Sans", 9), anchor="w", justify="left",
                                         wraplength=150)
        self.turbo_status_lbl.pack(anchor="w", pady=(4, 0))
        tk.Label(readout, text="0 disables Turbo Boost.\nThe driver won't go "
                 "below the minimum (%d%%)." % self.state["min_perf_pct"],
                 bg=CARD, fg=MUTED, font=("Sans", 8), anchor="w", justify="left",
                 wraplength=150).pack(anchor="w", pady=(12, 0))
        return card

    # -- curve card -----------------------------------------------------
    def _build_curves_card(self, parent):
        # Fixed minimum size, chosen by hand via the debug overlay. Just the
        # graph now — profile tabs and Save/Delete moved to their own
        # dedicated Profiles card (see _build_profiles_card) so this card
        # only needs to be as wide as the canvas itself.
        card = tk.Frame(parent, bg=CARD, width=230, height=210)
        card.pack_propagate(False)

        header = tk.Frame(card, bg=CARD)
        header.pack(fill="x", padx=12, pady=(12, 2))
        tk.Label(header, text="Fan Curve", bg=CARD, fg=FG,
                 font=("Sans", 12, "bold")).pack(side="left")
        self.curve_onoff_lbl = tk.Label(header, text="OFF", bg=CARD, fg=DANGER,
                                        font=("Sans", 9, "bold"))
        self.curve_onoff_lbl.pack(side="right")

        self.curve_canvas = tk.Canvas(card, width=CV_W, height=CV_H, bg=CARD,
                                      highlightthickness=0)
        self.curve_canvas.pack(pady=(6, 6))
        self.curve_canvas.bind("<ButtonPress-1>", self._on_canvas_press)
        self.curve_canvas.bind("<B1-Motion>", self._on_canvas_drag)
        self.curve_canvas.bind("<ButtonRelease-1>", self._on_canvas_release)
        self.curve_canvas.bind("<Double-Button-1>", self._on_canvas_double)

        self.curve_status_lbl = tk.Label(card, text="Not active", bg=CARD,
                                         fg=MUTED, font=("Sans", 9), anchor="w",
                                         justify="left", wraplength=206)
        self.curve_status_lbl.pack(fill="x", padx=12, pady=(0, 10))

        return card

    # -- profiles card ----------------------------------------------------
    def _build_profiles_card(self, parent):
        # Fixed minimum size, chosen by hand via the debug overlay: a
        # wrapping grid of up to 8 profile tabs (dropdown beyond) + "+", then Save/Delete and
        # status text below. Matches controls_card's width so the two
        # columns line up top and bottom.
        card = tk.Frame(parent, bg=CARD, width=270, height=210)
        card.pack_propagate(False)

        tk.Label(card, text="Profiles", bg=CARD, fg=FG,
                 font=("Sans", 12, "bold"), anchor="w").pack(
            fill="x", padx=12, pady=(12, 4))

        self.tabs_frame = tk.Frame(card, bg=CARD)
        self.tabs_frame.pack(fill="x", padx=12)

        action_row = tk.Frame(card, bg=CARD)
        action_row.pack(fill="x", padx=12, pady=(8, 2))
        self.save_btn = tk.Button(action_row, text="Save", relief="flat", bd=0,
                                  cursor="hand2", command=self._save_profile,
                                  bg=TROUGH, fg=FG, activebackground=TROUGH, padx=8)
        self.save_btn.pack(side="left")
        self.rename_btn = tk.Button(action_row, text="Rename", relief="flat", bd=0,
                                    cursor="hand2", command=self._rename_profile,
                                    bg=TROUGH, fg=FG, activebackground=TROUGH, padx=6,
                                    font=("Sans", 8))
        self.rename_btn.pack(side="left", padx=(4, 0))
        self.dup_btn = tk.Button(action_row, text="Duplicate", relief="flat", bd=0,
                                 cursor="hand2", command=self._duplicate_profile,
                                 bg=TROUGH, fg=FG, activebackground=TROUGH, padx=6,
                                 font=("Sans", 8))
        self.dup_btn.pack(side="left", padx=(4, 0))
        self.delete_btn = tk.Button(action_row, text="Delete", relief="flat", bd=0,
                                    cursor="hand2", command=self._delete_profile,
                                    bg=TROUGH, fg=DANGER, activebackground=TROUGH,
                                    padx=6, font=("Sans", 8))
        self.delete_btn.pack(side="left", padx=(4, 0))

        self.dirty_lbl = tk.Label(card, text="", bg=CARD, fg=MUTED,
                                  font=("Sans", 8), anchor="w")
        self.dirty_lbl.pack(fill="x", padx=12)

        # A profile is a full preset (curve + CPU turbo %), not just a curve
        # — this shows the turbo % that'll be re-applied when this profile is
        # selected, or that Save is about to attach to it.
        self.profile_turbo_lbl = tk.Label(card, text="", bg=CARD, fg=MUTED,
                                          font=("Sans", 8), anchor="w",
                                          justify="left", wraplength=246)
        self.profile_turbo_lbl.pack(fill="x", padx=12, pady=(4, 0))

        return card

    # -- curve canvas: coordinate helpers ------------------------------------
    def _temp_to_x(self, t):
        return CV_ML + (t - curves.MIN_TEMP) / (curves.MAX_TEMP - curves.MIN_TEMP) * CV_PLOT_W

    def _pct_to_y(self, p):
        return CV_MT + (100 - p) / 100 * CV_PLOT_H

    def _x_to_temp(self, x):
        frac = (x - CV_ML) / CV_PLOT_W
        t = curves.MIN_TEMP + frac * (curves.MAX_TEMP - curves.MIN_TEMP)
        return int(curves.clamp(round(t), curves.MIN_TEMP, curves.MAX_TEMP - 1))

    def _y_to_pct(self, y):
        frac = (y - CV_MT) / CV_PLOT_H
        return int(curves.clamp(round(100 - frac * 100), 0, 100))

    def _hit_test(self, x, y, radius=9):
        for i, (t, p) in enumerate(self.editing_points):
            px, py = self._temp_to_x(t), self._pct_to_y(p)
            if (px - x) ** 2 + (py - y) ** 2 <= radius ** 2:
                return i
        return None

    def _redraw_curve(self):
        c = self.curve_canvas
        c.delete("all")
        # Units on every tick (°C on the bottom axis, % on the left one) —
        # bare numbers on both axes made it easy to lose track of which side
        # was temperature and which was fan speed at a glance.
        for t in (40, 50, 60, 70, 80, 90):
            x = self._temp_to_x(t)
            c.create_line(x, CV_MT, x, CV_H - CV_MB, fill=GRID_LINE)
            c.create_text(x, CV_H - CV_MB + 9, text="%d°C" % t, fill=MUTED, font=("Sans", 7))
        for p in (0, 25, 50, 75, 100):
            y = self._pct_to_y(p)
            c.create_line(CV_ML, y, CV_W - CV_MR, y, fill=GRID_LINE)
            c.create_text(CV_ML - 16, y, text="%d%%" % p, fill=MUTED, font=("Sans", 7))

        # Greyed out (line/points muted) when Manual isn't currently applying
        # this curve — still fully editable either way, this is a visual cue
        # only, nothing is locked.
        live_color = ACCENT if self.curve_active else MUTED

        pts = self.editing_points
        coords = []
        if pts:
            # smooth curve (same maths as the live control), sampled every 0.5 degC
            first = min(t for t, _ in pts)
            steps = int((curves.MAX_TEMP - first) * 2)
            for i in range(steps + 1):
                t = first + i / 2
                coords.extend([self._temp_to_x(t),
                               self._pct_to_y(curves.curve_value(pts, t, self._boost()))])
        if len(coords) >= 4:
            c.create_line(*coords, fill=live_color, width=2)

        for t, p in pts:
            x, y = self._temp_to_x(t), self._pct_to_y(p)
            c.create_oval(x - 6, y - 6, x + 6, y + 6, fill=POINT_FILL,
                         outline=live_color, width=2)

        ax, ay = self._temp_to_x(curves.MAX_TEMP), self._pct_to_y(100)
        c.create_oval(ax - 6, ay - 6, ax + 6, ay + 6, fill=ANCHOR_COLOR,
                     outline=ANCHOR_COLOR)
        # The point sits right at the canvas's top-right corner, so the label
        # is anchored to its own right edge and kept at the same height —
        # it grows leftward, over the plot, instead of being centered on the
        # point and clipped by the canvas edge. Text says only "100% (fixed)":
        # the point's own position on the 90 gridline already says which
        # temperature this is.
        c.create_text(ax - 10, ay, text="100% (fixed)", anchor="e",
                     fill=ANCHOR_COLOR, font=("Sans", 7, "bold"))

        if not pts:
            hint = "Create a profile (+) to start" if not self.selected_id \
                else "Click to add a point"
            c.create_text(CV_W / 2, CV_H / 2 - 6, text=hint, fill=MUTED,
                         font=("Sans", 8))

    def _on_canvas_press(self, event):
        if self.selected_id is None:
            return
        idx = self._hit_test(event.x, event.y)
        if idx is not None:
            self._drag_idx = idx
            # The point with the lowest temperature is the pinned left
            # anchor: it can only move vertically, so the curve always
            # reaches x=40 and never leaves a gap on the left of the plot.
            min_temp = min(p[0] for p in self.editing_points)
            self._drag_x_locked = self.editing_points[idx][0] == min_temp
        else:
            is_first = not self.editing_points
            t = curves.MIN_TEMP if is_first else self._x_to_temp(event.x)
            p = self._y_to_pct(event.y)
            p = max(p, curves.min_percent_for_temp(t, self._boost()))
            if len(self.editing_points) >= curves.MAX_POINTS:
                return
            self.editing_points.append([t, p])
            self._drag_idx = len(self.editing_points) - 1
            self._drag_x_locked = is_first
            self._mark_dirty()
        self._redraw_curve()

    def _on_canvas_drag(self, event):
        if self._drag_idx is None:
            return
        t = curves.MIN_TEMP if self._drag_x_locked else self._x_to_temp(event.x)
        p = self._y_to_pct(event.y)
        p = max(p, curves.min_percent_for_temp(t, self._boost()))
        self.editing_points[self._drag_idx] = [t, p]
        self._mark_dirty()
        self._redraw_curve()

    def _on_canvas_release(self, _event):
        if self._drag_idx is not None:
            self.editing_points.sort(key=lambda pt: pt[0])
            self._drag_idx = None
            self._drag_x_locked = False
            self._redraw_curve()
            self._push_live_curve()

    def _on_canvas_double(self, event):
        if self.selected_id is None:
            return
        idx = self._hit_test(event.x, event.y)
        if idx is None:
            return
        min_temp = min(p[0] for p in self.editing_points)
        if self.editing_points[idx][0] == min_temp:
            return  # the left anchor can't be removed, only moved vertically
        del self.editing_points[idx]
        self._mark_dirty()
        self._redraw_curve()
        self._push_live_curve()

    def _mark_dirty(self):
        self._dirty = True
        self.dirty_lbl.configure(text="unsaved changes", fg=WARN)
        self._update_curve_controls_state()

    # -- profile management ---------------------------------------------
    TABS_COLS = 3  # up to 8 profiles + "+" wrap into this many columns
    TABS_MAX_GRID = 8  # beyond this many profiles the tabs become a dropdown (the card has a fixed height)
    PROFILE_NAME_MAX = 16  # keeps a renamed tab from blowing out the grid

    def _rebuild_profile_tabs(self):
        for w in self.tabs_frame.winfo_children():
            w.destroy()
        cols = self.TABS_COLS
        for c in range(cols):
            self.tabs_frame.grid_columnconfigure(c, weight=1)
        if len(self.profiles) > self.TABS_MAX_GRID:
            self._build_profile_dropdown()
            return
        i = 0
        for i, prof in enumerate(self.profiles):
            active = prof["id"] == self.selected_id
            b = tk.Button(self.tabs_frame, text=prof["name"], relief="flat", bd=0,
                         cursor="hand2", font=("Sans", 8),
                         command=lambda pid=prof["id"]: self._select_profile(pid),
                         bg=ACCENT if active else TROUGH,
                         fg="white" if active else FG,
                         activebackground=ACCENT if active else TROUGH, padx=4, pady=3)
            row, col = divmod(i, cols)
            b.grid(row=row, column=col, sticky="ew",
                  padx=(0, 4) if col == 0 else 0, pady=(0, 4))
        if len(self.profiles) < curves.MAX_PROFILES:
            row, col = divmod(len(self.profiles), cols)
            plus = tk.Button(self.tabs_frame, text="+", relief="flat", bd=0,
                             cursor="hand2", command=self._create_profile,
                             bg=TROUGH, fg=OK, activebackground=TROUGH)
            plus.grid(row=row, column=col, sticky="ew",
                     padx=(0, 4) if col == 0 else 0, pady=(0, 4))
        else:
            row, col = divmod(len(self.profiles), cols)
            tk.Label(self.tabs_frame, text="max %d" % curves.MAX_PROFILES, bg=CARD, fg=MUTED
                     ).grid(row=row, column=col, sticky="ew", pady=(0, 4))

    def _build_profile_dropdown(self):
        """Many profiles: one dropdown (current profile) + '+' instead of the tab grid."""
        sel = next((p for p in self.profiles if p["id"] == self.selected_id), self.profiles[0])
        mb = tk.Menubutton(self.tabs_frame, text="%s  ▾" % sel["name"], relief="flat", bd=0,
                           cursor="hand2", font=("Sans", 8), bg=ACCENT, fg="white",
                           activebackground=ACCENT, activeforeground="white", padx=4, pady=3)
        menu = tk.Menu(mb, tearoff=0, bg=TROUGH, fg=FG, activebackground=ACCENT)
        for prof in self.profiles:
            menu.add_command(label=prof["name"],
                             command=lambda pid=prof["id"]: self._select_profile(pid))
        mb.configure(menu=menu)
        mb.grid(row=0, column=0, columnspan=2, sticky="ew", padx=(0, 4), pady=(0, 4))
        if len(self.profiles) < curves.MAX_PROFILES:
            tk.Button(self.tabs_frame, text="+", relief="flat", bd=0, cursor="hand2",
                      command=self._create_profile, bg=TROUGH, fg=OK,
                      activebackground=TROUGH).grid(row=0, column=2, sticky="ew", pady=(0, 4))
        else:
            tk.Label(self.tabs_frame, text="max %d" % curves.MAX_PROFILES, bg=CARD,
                     fg=MUTED).grid(row=0, column=2, sticky="ew", pady=(0, 4))

    def _persist_profiles(self):
        curves.save({"profiles": self.profiles, "selected_id": self.selected_id})

    def _select_profile(self, profile_id):
        self.selected_id = profile_id
        self.editing_points = self._points_of(profile_id)
        self._pin_left_anchor()
        self._dirty = False
        self.dirty_lbl.configure(text="", fg=MUTED)
        self._rebuild_profile_tabs()
        self._redraw_curve()
        self._update_curve_controls_state()
        self._update_profile_turbo_label()
        self._persist_profiles()  # remember which tab was open, for next launch
        self._push_live_curve()
        self._apply_profile_turbo(profile_id)
        self._apply_profile_power_mode(profile_id)

    def _profile(self, profile_id):
        return next((p for p in self.profiles if p["id"] == profile_id), None)

    def _apply_profile_turbo(self, profile_id):
        """A profile is a full preset, not just a curve — re-apply the turbo
        % saved alongside it, live, the moment it's selected. Independent of
        fan mode/curve_active on purpose: turbo isn't gated by fan mode
        anywhere else in this app either, so a profile switch shouldn't be
        the one place that's inconsistent.
        """
        if not self.helper.authenticated:
            return
        prof = self._profile(profile_id)
        if prof is None or prof.get("turbo_pct") is None:
            return
        self.turbo_status_lbl.configure(text="applying…", fg=MUTED)
        self.helper.send("turbo", prof["turbo_pct"], self._mk_cb(
            on_ok=self._after_turbo_ok,
            on_err=lambda m: self.turbo_status_lbl.configure(text=m, fg=DANGER)))

    def _apply_profile_power_mode(self, profile_id):
        """Same idea as _apply_profile_turbo: a profile's power_mode (if it
        has one attached — set from the web UI, since this desktop app has
        no control for it yet) is re-applied live on selection too."""
        if not self.helper.authenticated:
            return
        prof = self._profile(profile_id)
        if prof is None or prof.get("power_mode") is None:
            return
        self.helper.send("power_mode", prof["power_mode"], self._mk_cb(
            on_ok=lambda: None, on_err=lambda m: self._flash_banner("Power mode: " + m, DANGER)))

    def _update_profile_turbo_label(self):
        prof = self._profile(self.selected_id)
        turbo_pct = prof.get("turbo_pct") if prof else None
        if turbo_pct is None:
            self.profile_turbo_lbl.configure(
                text="No turbo % attached — Save to attach the current one.")
        else:
            self.profile_turbo_lbl.configure(
                text="Turbo: %s (applied on select)" % self._fmt_turbo(turbo_pct))

    def _rename_profile(self):
        prof = self._profile(self.selected_id)
        if prof is None:
            return
        new_name = simpledialog.askstring(
            "Rename profile", "New name:", initialvalue=prof["name"], parent=self.root)
        if new_name is None:
            return  # cancelled
        new_name = new_name.strip()[:self.PROFILE_NAME_MAX]
        if not new_name or new_name == prof["name"]:
            return
        prof["name"] = new_name
        self._persist_profiles()
        self._rebuild_profile_tabs()

    def _create_profile(self):
        pid = curves.new_profile_id(self.profiles)
        name = "Profile %d" % (len(self.profiles) + 1)
        # New profiles start at the minimum possible curve (DEFAULT_CURVE
        # traces the safety floor exactly) — never lower, only ever raised —
        # and with no turbo % attached, so creating one never changes turbo
        # out from under you; Save attaches whatever's on the slider then.
        self.profiles.append({"id": pid, "name": name,
                              "points": [list(pt) for pt in curves.DEFAULT_CURVE],
                              "turbo_pct": None, "power_mode": None})
        self._persist_profiles()
        self._select_profile(pid)

    def _duplicate_profile(self):
        """Copy the selected profile (curve as shown + attached settings), append it, select it."""
        src = self._profile(self.selected_id)
        if src is None or len(self.profiles) >= curves.MAX_PROFILES:
            return
        new = copy.deepcopy(src)
        new["id"] = curves.new_profile_id(self.profiles)
        new["name"] = curves.duplicate_name(src["name"], [p["name"] for p in self.profiles],
                                            self.PROFILE_NAME_MAX)
        new["points"] = [list(pt) for pt in self.editing_points]
        self.profiles.append(new)
        self._persist_profiles()
        self._select_profile(new["id"])

    def _delete_profile(self):
        if self.selected_id is None:
            return
        self.profiles = [p for p in self.profiles if p["id"] != self.selected_id]
        if self.profiles:
            self._select_profile(self.profiles[0]["id"])
        else:
            self.selected_id = None
            self.editing_points = []
            self._dirty = False
            self._persist_profiles()
            self._rebuild_profile_tabs()
            self._redraw_curve()
            self._update_curve_controls_state()
            self._update_profile_turbo_label()
            if self.curve_active:
                # Nothing left for Manual mode to follow — fall back to Auto
                # rather than leave the fan pinned at a stale duty cycle.
                self._set_fan(core.FAN_FIRMWARE)

    def _save_profile(self):
        """Persist the curve being edited AND the turbo % currently on the
        slider into the selected profile — a profile is a full preset (see
        curves.py's docstring), not just a curve, so Save captures both
        halves of "this curve + this turbo %" as one saved combo.
        """
        if self.selected_id is None:
            return
        turbo_pct = int(float(self.slider.get()))
        for p in self.profiles:
            if p["id"] == self.selected_id:
                p["points"] = [list(pt) for pt in self.editing_points]
                p["turbo_pct"] = turbo_pct
                break
        self._persist_profiles()
        self._dirty = False
        self.dirty_lbl.configure(text="saved ✓", fg=OK)
        self._update_profile_turbo_label()

    def _update_curve_controls_state(self):
        has_profile = self.selected_id is not None
        state = "normal" if has_profile else "disabled"
        self.save_btn.configure(state=state)
        self.rename_btn.configure(state=state)
        self.delete_btn.configure(state=state)

    def _update_curve_onoff_badge(self):
        if self.curve_active:
            self.curve_onoff_lbl.configure(text="ON", fg=OK)
        else:
            self.curve_onoff_lbl.configure(text="OFF", fg=DANGER)

    # -- curve engage/disengage -------------------------------------------
    # There's no separate Apply/Stop step: selecting "Manual" in Fan mode
    # engages the curve, selecting Maximum Effort or Auto disengages it, and
    # any edit (drag, delete, switching profile tabs) pushes live immediately
    # whenever Manual is already selected — see _push_live_curve.
    def _push_live_curve(self):
        if self.curve_active:
            self._last_applied_pct = None  # force a fresh write even if % is unchanged
            self._drive_curve()

    def _smoothed_hottest_temp(self):
        """Rolling average of hottest_temp() readings over the last
        TEMP_SMOOTHING_WINDOW_S seconds.

        Without this, the curve reacts to a single instantaneous reading each
        tick: a brief spike (say 90C for one tick, then 60C the next) made the
        fan blast for a split second and then immediately drop back down —
        technically "correct" per the curve, but it looked and sounded like
        the fan was twitching. Averaging over a short window means a spike
        that doesn't stick around fades out of the average gradually over the
        next couple of ticks instead of vanishing the instant it passes,
        while a spike that DOES stick around (temp stays close to the peak)
        keeps the average high and the fan stays proportionally fast — same
        curve, same percentages, just fed a steadier temperature.
        """
        temp = sensors.hottest_temp()
        now = time.monotonic()
        if temp is not None:
            self._temp_history.append((now, temp))
        cutoff = now - TEMP_SMOOTHING_WINDOW_S
        self._temp_history = [(t, v) for t, v in self._temp_history if t >= cutoff]
        if not self._temp_history:
            return temp
        return sum(v for _, v in self._temp_history) / len(self._temp_history)

    def _ease_toward(self, target):
        """Rate-limit the applied percentage's *decreases* so it settles down
        over FAN_RELEASE_SECONDS instead of snapping straight to a lower
        target the instant the smoothed temperature drops. Increases apply
        immediately — reacting fast to rising heat matters more than
        reacting fast to falling heat, which is exactly the "don't let it
        slow down right away" behaviour this whole feature is for. Returns
        an int 0-100.
        """
        now = time.monotonic()
        if self._eased_pct is None:
            self._eased_pct = float(target)
            self._eased_at = now
            return int(round(self._eased_pct))
        elapsed = now - self._eased_at
        self._eased_at = now
        if target >= self._eased_pct:
            self._eased_pct = float(target)  # rises: no rate limit
        else:
            max_drop = (100.0 / FAN_RELEASE_SECONDS) * elapsed
            self._eased_pct = max(target, self._eased_pct - max_drop)
        return int(round(self._eased_pct))

    def _drive_curve(self):
        if not self.curve_active:
            return
        temp = self._smoothed_hottest_temp()
        if temp is None or not self.editing_points:
            self.curve_status_lbl.configure(text="No curve data available", fg=DANGER)
            return
        raw_pct = curves.evaluate(self.editing_points, temp, self._boost())
        if raw_pct is None:
            return
        target = min(100, raw_pct + FAN_SPEED_MARGIN_PCT)
        pct = self._ease_toward(target)
        if pct != self._last_applied_pct:
            self._last_applied_pct = pct
            self.helper.send("curve", pct, self._mk_cb(
                on_ok=lambda: self._on_curve_applied(temp, pct),
                on_err=lambda m: self.curve_status_lbl.configure(text=m, fg=DANGER)))
        else:
            self._on_curve_applied(temp, pct)

    def _on_curve_applied(self, temp, pct):
        if self._stress_override:
            self.curve_status_lbl.configure(
                text="⚠ STRESS OVERRIDE — forcing 100% (a sensor hit 90°C "
                     "while a fan was at 0 RPM)", fg=DANGER)
            return
        name = next((p["name"] for p in self.profiles
                    if p["id"] == self.selected_id), "profile")
        self.curve_status_lbl.configure(
            text="🌀 %s — %d°C (hottest) → %d%%" % (name, temp, pct), fg=OK)

    # -- emergency safety net -------------------------------------------
    def _check_stress_override(self, sensor_data):
        """If any sensor is at/above 90C while a fan reads 0 RPM, force
        Manual mode at 100% immediately, regardless of the current fan mode
        or any curve the user set up — 90C always means 100%, no exceptions,
        and this is what actually enforces that when Auto's own bug is the
        thing failing to react.
        """
        if self.curve_active or not self.helper.authenticated:
            return
        if self.state.get("fan_mode") != core.FAN_FIRMWARE:
            return
        hot = any(c is not None and c >= STRESS_C for _, _, c in sensor_data["temps"])
        stalled = any(rpm == 0 for _, _, rpm in sensor_data["fans"])
        if not (hot and stalled):
            return
        self._stress_override = True
        self.curve_active = True
        self._last_applied_pct = None
        self._eased_pct = 100.0  # so normal curve-driving, once this override
        self._eased_at = time.monotonic()  # ends, eases DOWN from 100, not up
        self._refresh_fan_buttons(core.FAN_CURVE)
        self._update_curve_onoff_badge()
        self._redraw_curve()
        self.helper.send("curve", 100, self._mk_cb(
            on_ok=lambda: self._on_curve_applied(None, 100),
            on_err=lambda m: self.curve_status_lbl.configure(text=m, fg=DANGER)))

    # -- shared hardware state --------------------------------------------
    def _fmt_turbo(self, v):
        return "OFF" if v == 0 else "%d%%" % v

    def _refresh_fan_buttons(self, active):
        for mode, b in self.fan_btns.items():
            if mode == active:
                b.configure(bg=ACCENT, fg="white", activebackground=ACCENT)
            else:
                b.configure(bg=TROUGH, fg=FG, activebackground=TROUGH)

    def _boost(self):
        """CPU boost on? Picks the strict or the lower fan floor. Unknown -> on (safe)."""
        st = getattr(self, "state", None) or {}
        return st.get("turbo_value") != 0

    def _sync_from_hardware(self, move_slider=False):
        self.state = core.read_state()
        s = self.state
        if not self.curve_active:
            self._refresh_fan_buttons(s["fan_mode"])
        tv = s["turbo_value"]
        if tv is not None and move_slider and not self.dragging:
            self.slider.set(tv)
            self._on_slide(tv)
        bits = ["pstate: %s" % ("active" if s["pstate_active"] else "inactive")]
        if s["max_perf_pct"] is not None:
            bits.append("cap %d%%" % s["max_perf_pct"])
        bits.append("turbo %s" % ("off" if s["no_turbo"] == 1 else "on"))
        if s["power_mode"]:
            bits.append("power: %s" % s["power_mode"])
        self.footer.configure(text="   ·   ".join(bits))
        if not s["pstate_active"]:
            self.turbo_status_lbl.configure(text="intel_pstate inactive", fg=DANGER)

    def _on_slide(self, val):
        v = int(float(val))
        self.turbo_value_lbl.configure(text=self._fmt_turbo(v),
                                       fg=DANGER if v == 0 else ACCENT)

    # -- actions ------------------------------------------------------------
    def _set_fan(self, mode):
        if not self.helper.authenticated:
            self._unlock()
            return

        if mode == core.FAN_CURVE:
            # "Manual": the curve takes over.
            if not self.editing_points:
                self.curve_status_lbl.configure(
                    text="Add at least one point first", fg=DANGER)
                return
            settings.save(fan_mode=mode)  # remembered for next launch, no Save button needed
            self._stress_override = False
            self.curve_active = True
            self._last_applied_pct = None  # force an immediate push, don't wait for the tick
            self._temp_history = []  # start the input average fresh, not from a stale run
            self._eased_pct = None   # start the output release-smoothing fresh too
            self._eased_at = None
            self._refresh_fan_buttons(mode)
            self._update_curve_onoff_badge()
            self._redraw_curve()
            self.curve_status_lbl.configure(text="applying…", fg=MUTED)
            self._drive_curve()
            return

        # Maximum Effort / Auto: a plain fan write, and it always disengages
        # the curve — this is the only "stop" a curve ever needs.
        settings.save(fan_mode=mode)  # remembered for next launch, no Save button needed
        self._stress_override = False
        self.curve_active = False
        self.curve_status_lbl.configure(text="Not active", fg=MUTED)
        self._update_curve_onoff_badge()
        self._redraw_curve()
        self._refresh_fan_buttons(mode)
        self.helper.send("fan", mode, self._mk_cb(
            on_ok=lambda: self._sync_from_hardware(),
            on_err=lambda m: (self._sync_from_hardware(),
                              self._flash_banner("Fan: " + m, DANGER))))

    def _on_slider_release(self, _e):
        self.dragging = False
        if not self.helper.authenticated:
            self._unlock()
            self._sync_from_hardware(move_slider=True)
            return
        value = int(float(self.slider.get()))
        self.turbo_status_lbl.configure(text="applying…", fg=MUTED)
        self.helper.send("turbo", value, self._mk_cb(
            on_ok=self._after_turbo_ok,
            on_err=lambda m: self.turbo_status_lbl.configure(text=m, fg=DANGER)))

    def _after_turbo_ok(self):
        self._sync_from_hardware(move_slider=True)
        s = self.state
        if s["turbo_value"] is not None:
            settings.save(turbo_pct=s["turbo_value"])  # remembered for next launch
        if s["no_turbo"] == 1:
            self.turbo_status_lbl.configure(text="turbo disabled ✓", fg=OK)
        elif s["max_perf_pct"] == s["min_perf_pct"]:
            self.turbo_status_lbl.configure(
                text="applied ✓  %d%% (driver minimum)" % s["max_perf_pct"], fg=OK)
        else:
            self.turbo_status_lbl.configure(
                text="applied ✓  %d%%" % s["max_perf_pct"], fg=OK)

    def _mk_cb(self, on_ok, on_err):
        def cb(ok, msg):
            self.root.after(0, on_ok if ok else (lambda: on_err(msg)))
        return cb

    # -- auth ---------------------------------------------------------------
    def _unlock(self):
        if self.helper.authenticated:
            return
        self.banner_lbl.configure(text="Authenticating…", fg=MUTED)
        self.unlock_btn.pack_forget()
        self.helper = PrivilegedHelper(
            on_auth=lambda ok: self.root.after(0, self._on_auth, ok))
        self.helper.start()

    def _on_auth(self, ok):
        if ok:
            self.banner_lbl.configure(text="🔓  Ready — changes apply instantly", fg=OK)
            self.unlock_btn.pack_forget()
            self._set_controls_enabled(True)
            self._restore_startup_settings()
        else:
            self.banner_lbl.configure(text="🔒  Locked — authentication required", fg=DANGER)
            self.unlock_btn.configure(text="Unlock")
            self.unlock_btn.pack(side="right", padx=12, pady=6)
            self._set_controls_enabled(False)

    def _restore_startup_settings(self):
        """Re-apply the last fan mode and turbo % on the first successful
        authentication of this run — a reboot resets both to the kernel
        driver's own defaults (Auto, full turbo), so without this every
        reboot would silently undo what was chosen last time. Guarded to
        run only once per launch: a later re-auth (e.g. after the helper
        died and the user clicked Unlock again) must not clobber whatever
        is live by then.
        """
        if self._startup_restored:
            return
        self._startup_restored = True
        saved = settings.load()
        if saved["turbo_pct"] is not None:
            self.helper.send("turbo", saved["turbo_pct"], self._mk_cb(
                on_ok=lambda: self._sync_from_hardware(move_slider=True),
                on_err=lambda m: None))
        if saved["fan_mode"] is not None:
            self._set_fan(saved["fan_mode"])
        if saved["power_mode"] is not None:
            self.helper.send("power_mode", saved["power_mode"], self._mk_cb(
                on_ok=lambda: self._sync_from_hardware(), on_err=lambda m: None))

    def _set_controls_enabled(self, enabled):
        state = "normal" if enabled else "disabled"
        for b in self.fan_btns.values():
            b.configure(state=state)
        self.slider.configure(state=state)
        self._update_curve_controls_state()

    def _flash_banner(self, text, color):
        self.banner_lbl.configure(text=text, fg=color)
        self.root.after(2500, lambda: self._on_auth(self.helper.authenticated))

    # -- loop ---------------------------------------------------------------
    def _tick(self):
        if not self.dragging:
            self._sync_from_hardware(move_slider=False)
        sensor_data = self._refresh_sensors()
        self._check_stress_override(sensor_data)
        if self.curve_active and self.helper.authenticated:
            self._drive_curve()
        self.root.after(TICK_MS, self._tick)

    def _on_close(self):
        self.helper.stop()
        self.root.destroy()


def main():
    root = tk.Tk()
    FanctlApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
