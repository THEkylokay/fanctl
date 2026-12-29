"""Hardware control: the web equivalent of gui.py's FanctlApp + helper.py.

There is no privilege-separation dance here (no pkexec, no root helper
subprocess) because the whole point of the container is to run as root with
the relevant sysfs paths bind-mounted in (see ../../docker-compose.yml) — the
"privileged helper" pattern in the desktop app exists specifically to avoid
running a whole Tk GUI as root, which doesn't apply to a headless container.

This module otherwise ports the exact same live-curve logic as gui.py
(smoothing, release easing, the +2% margin, the 90C/0RPM stress override) so
the web app's fan behaviour matches the desktop app's, tick for tick. Only
one FanController exists per process; api.py creates it once at startup.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import time

from . import fanctl_core  # noqa: F401  (sets up sys.path, see that module)
import core
import curves
import display
import sensors
import settings
import windows

log = logging.getLogger("fanctl_web.control")

TICK_SECONDS = 1.0
TEMP_SMOOTHING_WINDOW_S = 3.0
FAN_RELEASE_SECONDS = 5.0
FAN_SPEED_MARGIN_PCT = 2
STRESS_C = 90

# Stuck-fan auto-recovery (see core.unstick_fan): how long the real duty
# readback has to keep disagreeing with what we last told it to be before
# this counts as "the EC stopped listening" rather than normal lag, and how
# long to wait between automatic recovery attempts so a genuinely unfixable
# problem doesn't turn into a tight retry loop hammering the power profile.
STUCK_TOLERANCE_PCT = 5
STUCK_CONFIRM_SECONDS = 8.0
UNSTICK_COOLDOWN_SECONDS = 60.0
UNSTICK_MAX_ATTEMPTS = 3


NIGHT_PROFILE_NAME = "night mode"
BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"  # kernel-wide: same value inside the container
BOOT_PROFILE_DELAY_S = 5.0  # let hwmon / D-Bus settle before the boot-time profile
# The container starts at boot, before anyone logs in: the desktop (screens, laptop backlight)
# only answers once the session is up. How long we wait for that, and how often / how many
# times the profile's per-screen levels are retried once it does (the DisplayLink veil
# extension loads a few seconds after the login).
BOOT_SCREENS_WAIT_S = 15 * 60
BOOT_SCREENS_POLL_S = 3.0
BOOT_SCREENS_RETRIES = 20
BOOT_SCREENS_RETRY_S = 4.0
ERROR_TTL_SECONDS = 60.0

# Pause between two monitors being switched off, and how long to wait for the
# desktop to answer again after each one. Dropping several monitors in ONE
# ApplyMonitorsConfig (perf -> night mode: 4 screens -> 1) has crashed GNOME
# Shell with SIGSEGV in libmutter's meta_monitor_mode_foreach_crtc (frame
# clock dispatching for an output that was just torn down; the two DisplayLink
# "evdi" screens make it worse), taking the whole user session down with it.
# Switching them off one at a time, letting the compositor finish its frames
# and checking it still answers in between, avoids that window.
DISPLAY_DROP_SETTLE_S = 2.5


class ControlError(Exception):
    """Raised for any rejected command — message is safe to show the user."""


class FanController:
    def __init__(self) -> None:
        store = curves.load()
        self.profiles: list[dict] = store["profiles"]
        self.selected_id: str | None = store["selected_id"]
        if self.selected_id not in {p["id"] for p in self.profiles}:
            self.selected_id = self.profiles[0]["id"] if self.profiles else None

        self.curve_active = False
        self._boost = True  # CPU boost on? (set from hardware every tick)
        self._gpu_cap: int | None = settings.load()["gpu_clock_cap"]  # MHz, None = no cap
        self._gpu_cap_at = 0.0  # monotonic time of the last (re)application
        self._cpu_cap: int | None = settings.load()["cpu_max_mhz"]  # MHz, None = no cap
        self._cpu_cap_at = 0.0
        self._stress_override = False
        self._last_applied_pct: int | None = None
        self._temp_history: list[tuple[float, float]] = []
        self._eased_pct: float | None = None
        self._eased_at: float | None = None
        self._curve_text = "Not active"
        self._err_text: str | None = None
        self._err_at = 0.0

        self._stuck_since: float | None = None
        self._last_unstick_attempt: float | None = None
        self._unstick_attempts = 0

        saved = settings.load()
        self._default_profile_id: str | None = saved["default_profile_id"]
        if self._default_profile_id not in {p["id"] for p in self.profiles}:
            self._default_profile_id = None

        saved_night = saved["night_mode"]
        self._night_mode_active = bool(saved_night and saved_night.get("active"))

        self._lock = asyncio.Lock()
        self._display_lock = asyncio.Lock()
        self._screens_lock = asyncio.Lock()      # one discovery at a time (ddcutil is slow)
        self._screens: list = []                 # last discovery (display.Screen objects)
        self._screens_sig = None                 # what the last restore of saved levels was done for
        self._screen_locks: dict[str, asyncio.Lock] = {}
        self._task: asyncio.Task | None = None
        self._on_tick = None  # optional callback(snapshot) set by api.py for SSE
        self.extra_snapshot = None  # optional callable() -> dict merged into every snapshot (api.py)

    # A recorded problem is only worth showing while it's recent: the UI has
    # no way to dismiss one, and a stale "écrans : ..." from an hour ago would
    # read as if something were still broken.
    @property
    def _last_error(self) -> str | None:
        if self._err_text and time.monotonic() - self._err_at < ERROR_TTL_SECONDS:
            return self._err_text
        return None

    @_last_error.setter
    def _last_error(self, value: str | None) -> None:
        self._err_text = value
        self._err_at = time.monotonic() if value else 0.0

    # -- lifecycle --------------------------------------------------------
    def start(self, on_tick=None) -> None:
        self._on_tick = on_tick
        self._apply_startup_settings()
        self._task = asyncio.create_task(self._tick_loop())
        self._boot_task = asyncio.create_task(self._apply_boot_profile())
        self._screens_task = asyncio.create_task(self._screens_watch())

    async def stop(self) -> None:
        for t in (self._task, getattr(self, "_boot_task", None), getattr(self, "_screens_task", None)):
            if t is not None:
                t.cancel()

    async def _apply_boot_profile(self) -> None:
        """Once per PC boot (not per container restart), select the profile the
        user marked as the startup default. The kernel boot id tells the two
        apart; the very first run only records it, so enabling this feature
        never changes the live settings by itself."""
        try:
            with open(BOOT_ID_PATH) as f:
                boot_id = f.read().strip()
        except OSError:
            return
        last = settings.load()["last_boot_id"]
        if boot_id == last:
            return
        settings.save(last_boot_id=boot_id)  # before applying: never retry in a loop
        if last is None or self._default_profile_id is None:
            return
        await asyncio.sleep(BOOT_PROFILE_DELAY_S)
        if self._profile(self._default_profile_id) is None:
            return
        try:
            log.info("boot: applying default profile %s", self._default_profile_id)
            session_up = await asyncio.to_thread(core.get_displays) is not None
            await self._soft("Profil par défaut", self.select_profile(self._default_profile_id))
            if not session_up:
                # Nobody is logged in yet: the screens, the laptop backlight and the per-screen
                # levels of the profile could not be applied above, and once the login happens
                # the screens watcher would put back the LAST remembered levels (night movie
                # mode at 0 % on every screen, for instance). Do those parts when the desktop answers.
                await self._apply_boot_screens(self._default_profile_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            # this task is fire-and-forget: without this, a bug here is invisible
            log.exception("boot: default profile failed")

    async def _apply_boot_screens(self, profile_id: str) -> None:
        """Second half of the boot-time profile: wait for the desktop session, then apply the
        profile's screens, laptop brightness and per-screen brightness."""
        deadline = time.monotonic() + BOOT_SCREENS_WAIT_S
        while await asyncio.to_thread(core.get_displays) is None:
            if time.monotonic() > deadline:
                log.warning("boot: no desktop session after %d s, screens of profile %s not applied",
                            BOOT_SCREENS_WAIT_S, profile_id)
                return
            await asyncio.sleep(BOOT_SCREENS_POLL_S)
        prof = self._profile(profile_id)
        if prof is None:
            return
        log.info("boot: desktop session is up, applying the screens of profile %s", profile_id)
        if prof.get("displays") is not None:
            await self._soft("Écrans", self._apply_enabled(prof["displays"]))
        if prof.get("brightness") is not None:
            await self._soft("Luminosité", self.set_brightness(prof["brightness"], only_if_changed=True))
        levels = prof.get("screen_levels")
        if not levels:
            return
        for _ in range(BOOT_SCREENS_RETRIES):
            done = await self._apply_profile_screens(levels, second_pass=False)
            if set(levels) <= done:
                break
            await asyncio.sleep(BOOT_SCREENS_RETRY_S)   # veil extension / dock still coming up

    async def set_default_profile(self, profile_id: str | None) -> None:
        if profile_id is not None and self._profile(profile_id) is None:
            raise ControlError("no such profile")
        self._default_profile_id = profile_id
        settings.save(default_profile_id=profile_id)

    def _apply_startup_settings(self) -> None:
        """Re-apply whatever was last chosen, same reasoning as gui.py's
        _restore_startup_settings: the kernel driver settings this app
        controls reset to their own defaults on every boot/container start."""
        saved = settings.load()
        if saved["turbo_pct"] is not None:
            self._write("turbo", saved["turbo_pct"])
        if saved["power_mode"] is not None:
            self._write("power_mode", saved["power_mode"])
        if saved["cpu_max_mhz"] is not None:
            try:
                self._write("cpu_max_mhz", saved["cpu_max_mhz"])
            except ControlError as exc:
                log.warning("cpu cap not restored: %s", exc)
        if saved["fan_mode"] == core.FAN_CURVE:
            self.curve_active = True
        elif saved["fan_mode"] is not None:
            self._write("fan", saved["fan_mode"])

    # -- low-level write ----------------------------------------------------
    def _write(self, op: str, arg) -> None:
        """Synchronous; only ever called while holding self._lock (or at
        single-threaded startup, before the tick loop exists)."""
        if op == "power_mode":
            # Not a sysfs write — goes through power-profiles-daemon's D-Bus
            # API instead (see core.set_power_mode's docstring for why).
            try:
                core.set_power_mode(arg)
            except ValueError as exc:
                raise ControlError(str(exc)) from exc
            return
        try:
            writes = core.plan_writes(op, arg)
        except ValueError as exc:
            raise ControlError(str(exc)) from exc
        for path, value in writes:
            try:
                with open(path, "w") as f:
                    f.write(value + "\n")
            except OSError as exc:
                raise ControlError("%s: %s" % (path, exc)) from exc

    async def _apply(self, op: str, arg) -> None:
        async with self._lock:
            self._write(op, arg)

    # -- profile lookups ------------------------------------------------------
    def _profile(self, profile_id) -> dict | None:
        return next((p for p in self.profiles if p["id"] == profile_id), None)

    def _persist_profiles(self) -> None:
        curves.save({"profiles": self.profiles, "selected_id": self.selected_id})

    # -- public commands (mirror gui.py's _set_fan / _on_slider_release / ...) --
    async def set_fan_mode(self, mode: int) -> None:
        if mode not in (core.FAN_MAX_EFFORT, core.FAN_CURVE, core.FAN_FIRMWARE):
            raise ControlError("fan mode must be 0, 1, or 2")
        if mode == core.FAN_CURVE:
            if not self._profile(self.selected_id) or not self._profile(self.selected_id)["points"]:
                raise ControlError("select a profile with a curve first")
            self.curve_active = True
            self._stress_override = False
            self._last_applied_pct = None
            self._temp_history = []
            self._eased_pct = None
            self._eased_at = None
            settings.save(fan_mode=mode)
            await self._drive_curve()  # push an immediate value, don't wait for the next tick
            return
        self.curve_active = False
        self._stress_override = False
        self._curve_text = "Not active"
        settings.save(fan_mode=mode)
        await self._apply("fan", mode)

    async def set_turbo(self, pct: int) -> None:
        if not isinstance(pct, int) or not 0 <= pct <= 100:
            raise ControlError("turbo must be an integer 0-100")
        await self._apply("turbo", pct)
        settings.save(turbo_pct=pct)

    async def set_cpu_max(self, mhz) -> None:
        """Cap the CPU frequency (MHz), or remove the cap (None / 0 / the top of the range)."""
        rng = core.cpu_freq_range_mhz()
        if rng is None:
            raise ControlError("cpufreq indisponible sur cette machine")
        if mhz in (None, 0):
            mhz = None
        elif isinstance(mhz, bool) or not isinstance(mhz, int) or not rng[0] <= mhz <= rng[1]:
            raise ControlError("cpu clock must be %d-%d MHz or null" % rng)
        elif mhz >= rng[1]:
            mhz = None
        await self._apply("cpu_max_mhz", mhz or 0)
        self._cpu_cap = mhz
        self._cpu_cap_at = time.monotonic()
        settings.save(cpu_max_mhz=mhz)

    async def _keep_cpu_cap(self, now: float) -> None:
        """Something else (power-profiles-daemon, a resume from sleep…) may move
        scaling_max_freq: re-assert the wanted cap every 30 s, only when it drifted."""
        if now - self._cpu_cap_at < 30:
            return
        self._cpu_cap_at = now
        if await asyncio.to_thread(core.get_cpu_max_mhz) == self._cpu_cap:
            return
        try:
            await self._apply("cpu_max_mhz", self._cpu_cap or 0)
        except ControlError as exc:
            self._last_error = "CPU : %s" % exc

    async def set_gpu_clock(self, mhz) -> None:
        """Cap the GPU's graphics clock (MHz) or remove the cap (None / 0)."""
        mhz = None if mhz in (None, 0) else mhz
        if mhz is not None and (isinstance(mhz, bool) or not isinstance(mhz, int)
                                or not core.GPU_CLOCK_MIN_MHZ <= mhz <= core.GPU_CLOCK_MAX_MHZ):
            raise ControlError("gpu clock must be %d-%d MHz or null"
                               % (core.GPU_CLOCK_MIN_MHZ, core.GPU_CLOCK_MAX_MHZ))
        async with self._lock:
            try:
                await asyncio.to_thread(core.set_gpu_clock_cap, mhz)
            except ValueError as exc:
                raise ControlError(str(exc)) from exc
        self._gpu_cap = mhz
        self._gpu_cap_at = time.monotonic()
        settings.save(gpu_clock_cap=mhz)

    async def _keep_gpu_cap(self, now: float) -> None:
        """The driver drops a clock lock whenever it unloads (GPU powered down,
        no client), so while a cap is wanted re-assert it every 30 s — but only
        while the GPU is already awake: never wake it just for this."""
        if self._gpu_cap is None or now - self._gpu_cap_at < 30:
            return
        self._gpu_cap_at = now
        gpu = await asyncio.to_thread(sensors._gpu)
        if not gpu or gpu[0] != "active":
            return
        try:
            await asyncio.to_thread(core.set_gpu_clock_cap, self._gpu_cap)
        except ValueError as exc:
            self._last_error = "GPU : %s" % exc

    async def set_power_mode(self, mode: str) -> None:
        if mode not in core.POWER_MODES:
            raise ControlError("power mode must be one of: %s" % ", ".join(core.POWER_MODES))
        await self._apply("power_mode", mode)
        settings.save(power_mode=mode)

    async def _soft(self, label: str, coro) -> None:
        """Run one optional part of selecting a profile; a failure in it is
        reported but never stops the rest of the profile from applying."""
        try:
            await coro
        except ControlError as exc:
            self._last_error = "%s : %s" % (label, exc)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # e.g. the screens code raising RuntimeError because nobody is logged in yet: that
            # must not abort the rest of the profile (nor kill the boot task silently).
            log.warning("%s : %s", label, exc)
            self._last_error = "%s : %s" % (label, exc)

    async def select_profile(self, profile_id: str, *, skip_night: bool = False) -> None:
        prof = self._profile(profile_id)
        if prof is None:
            raise ControlError("no such profile")
        self.selected_id = profile_id
        self._persist_profiles()
        if prof.get("turbo_pct") is not None:
            await self._apply("turbo", prof["turbo_pct"])
            settings.save(turbo_pct=prof["turbo_pct"])
        if prof.get("power_mode") is not None:
            await self._apply("power_mode", prof["power_mode"])
            settings.save(power_mode=prof["power_mode"])
        if prof.get("cpu_max_mhz") is not None:
            await self._soft("Fréquence CPU", self.set_cpu_max(prof["cpu_max_mhz"]))
        if prof.get("sleep_blocked") is not None:
            await self._soft("Veille", self.set_sleep_blocked(prof["sleep_blocked"]))
        if prof.get("auto_lock_enabled") is not None:
            await self._soft("Verrouillage auto", self.set_auto_lock(prof["auto_lock_enabled"]))
        if not skip_night:
            nm = prof.get("night_mode")
            if nm is True and not self._night_mode_active:
                await self._soft("Mode nuit", self._night_enter_plain())
            elif nm is False and self._night_mode_active:
                await self._soft("Mode jour", self._night_exit())
        # After the night handling on purpose: a profile's own explicit
        # screens/brightness win over the generic night preset.
        if prof.get("displays") is not None:
            await self._soft("Écrans", self._apply_enabled(prof["displays"]))
        if prof.get("brightness") is not None:
            await self._soft("Luminosité", self.set_brightness(prof["brightness"], only_if_changed=True))
        if prof.get("screen_levels"):
            await self._soft("Luminosité des écrans", self._apply_profile_screens(prof["screen_levels"]))
        if self.curve_active:
            self._last_applied_pct = None  # force a fresh write for the new curve
            await self._drive_curve()

    async def create_profile(self) -> dict:
        if len(self.profiles) >= curves.MAX_PROFILES:
            raise ControlError("maximum of %d profiles" % curves.MAX_PROFILES)
        pid = curves.new_profile_id(self.profiles)
        prof = {"id": pid, "name": "Profile %d" % (len(self.profiles) + 1),
                "points": [list(pt) for pt in curves.DEFAULT_CURVE],
                "turbo_pct": None, "power_mode": None,
                "sleep_blocked": None, "auto_lock_enabled": None,
                "brightness": None, "displays": None, "night_mode": None}
        self.profiles.append(prof)
        self.selected_id = pid
        self._persist_profiles()
        return prof

    async def duplicate_profile(self, profile_id: str, points=None) -> dict:
        """Copy a profile (curve + every attached setting) under a new id and name, appended at the
        end of the list and selected. ``points`` = the curve currently shown in the editor (may hold
        unsaved edits); omitted = the saved curve. Nothing is applied: the copy is what is already live."""
        if len(self.profiles) >= curves.MAX_PROFILES:
            raise ControlError("maximum of %d profiles" % curves.MAX_PROFILES)
        src = self._profile(profile_id)
        if src is None:
            raise ControlError("no such profile")
        prof = copy.deepcopy(src)
        prof["id"] = curves.new_profile_id(self.profiles)
        prof["name"] = curves.duplicate_name(src["name"], [p["name"] for p in self.profiles])
        self.profiles.append(prof)
        if points is not None:
            try:
                await self.update_profile(prof["id"], {"points": points})
            except ControlError:
                self.profiles.remove(prof)
                raise
        self.selected_id = prof["id"]
        self._persist_profiles()
        return prof

    @staticmethod
    def _validate_attachment(key: str, value):
        """Normalized value for one attachable setting, or ControlError. None
        always means "detach" (this profile stops touching that setting)."""
        if value is None:
            return None
        if key == "turbo_pct":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
                raise ControlError("turbo_pct must be an integer 0-100 or null")
        elif key == "power_mode":
            if value not in core.POWER_MODES:
                raise ControlError("power_mode must be one of: %s" % ", ".join(core.POWER_MODES))
        elif key in ("sleep_blocked", "auto_lock_enabled", "night_mode"):
            if not isinstance(value, bool):
                raise ControlError("%s must be a boolean or null" % key)
        elif key == "brightness":
            if isinstance(value, bool) or not isinstance(value, int) or not core.MIN_BRIGHTNESS_PCT <= value <= 100:
                raise ControlError("brightness must be an integer %d-100 or null" % core.MIN_BRIGHTNESS_PCT)
        elif key == "cpu_max_mhz":
            rng = core.cpu_freq_range_mhz()
            if isinstance(value, bool) or not isinstance(value, int) or (rng and not rng[0] <= value <= rng[1]):
                raise ControlError("cpu_max_mhz must be an integer MHz in the CPU range or null")
        elif key == "screen_levels":
            if (not isinstance(value, dict) or not value
                    or not all(isinstance(k, str) and k and isinstance(v, (int, float)) and not isinstance(v, bool)
                               and 0 <= v <= 100 for k, v in value.items())):
                raise ControlError("screen_levels must be {screen key: 0-100} or null")
            value = {k: int(v) for k, v in value.items()}
        elif key == "displays":
            if not isinstance(value, list) or not value or not all(isinstance(c, str) and c for c in value):
                raise ControlError("displays must be a non-empty list of connector names or null")
        return value

    ATTACHABLE = ("turbo_pct", "power_mode", "sleep_blocked", "auto_lock_enabled",
                  "brightness", "displays", "night_mode", "cpu_max_mhz", "screen_levels")

    async def _capture_system(self, prof: dict) -> dict:
        """What "Enregistrer" attaches to a profile: every system setting as
        it is RIGHT NOW (read live from the machine, not from what the browser
        thinks). Saving a daytime profile while night mode happens to be on
        captures the pre-night screens/brightness instead, so night mode can't
        leak into a profile that isn't the night one."""
        hw = await asyncio.to_thread(core.read_state)
        out = {
            "turbo_pct": hw.get("turbo_value"),
            "power_mode": hw.get("power_mode") if hw.get("power_mode") in core.POWER_MODES else None,
            "sleep_blocked": hw.get("sleep_blocked"),
            "auto_lock_enabled": hw.get("auto_lock_enabled"),
            "brightness": hw.get("brightness"),
            "night_mode": self._night_mode_active,
            # every CPU cluster at its maximum = "no cap" = stored as the top of the range
            "cpu_max_mhz": hw.get("cpu_max_mhz") or (core.cpu_freq_range_mhz() or (None, None))[1],
        }
        # Per-screen brightness, by EDID identity. Not while night mode is on (the other
        # screens are off and the levels seen then aren't this profile's).
        if not (self._night_mode_active and prof["name"].strip().lower() != NIGHT_PROFILE_NAME):
            try:
                screens = await asyncio.to_thread(display.discover, refresh=True)
                lv = {s.key: round(s.level * 100) for s in screens
                      if s.backend != "none" and s.level is not None}
                out["screen_levels"] = lv or None
            except Exception as exc:
                log.warning("capture screen levels: %s", exc)
        mons = await asyncio.to_thread(core.get_displays)
        out["displays"] = [m["connector"] for m in mons if m["enabled"]] if mons else None
        is_night_profile = prof["name"].strip().lower() == NIGHT_PROFILE_NAME
        saved = settings.load()["night_mode"]
        if self._night_mode_active and not is_night_profile and saved:
            out["night_mode"] = False
            out["displays"] = saved.get("pre_enabled") or out["displays"]
            out["brightness"] = saved.get("pre_brightness") or out["brightness"]
        if out["brightness"] is not None:
            out["brightness"] = max(core.MIN_BRIGHTNESS_PCT, min(100, int(out["brightness"])))
        return out

    async def update_profile(self, profile_id: str, changes: dict) -> dict:
        """Partial update from a request body. Only keys actually present are
        touched, so "not sent" (leave alone) stays distinguishable from null
        (detach that setting). ``capture_system: true`` additionally attaches
        every ATTACHABLE setting from the machine's live state — see
        _capture_system."""
        prof = self._profile(profile_id)
        if prof is None:
            raise ControlError("no such profile")
        if "name" in changes and changes["name"] is not None:
            name = str(changes["name"]).strip()[:40]
            if name:
                prof["name"] = name
        if changes.get("points") is not None:
            try:
                pts = [[int(t), int(p)] for t, p in changes["points"]]
            except (TypeError, ValueError) as exc:
                raise ControlError("invalid curve points") from exc
            if not pts:
                raise ControlError("a curve needs at least one point")
            if len(pts) > curves.MAX_POINTS:
                raise ControlError("maximum of %d points per curve" % curves.MAX_POINTS)
            prof["points"] = pts
        updates = {}
        if changes.get("capture_system"):
            updates.update(await self._capture_system(prof))
        updates.update({k: changes[k] for k in self.ATTACHABLE if k in changes})
        for key, value in updates.items():
            prof[key] = self._validate_attachment(key, value)
        self._persist_profiles()
        if profile_id == self.selected_id and changes.get("points") is not None and self.curve_active:
            self._last_applied_pct = None
            await self._drive_curve()
        return prof

    # -- system: lock / unlock / sleep-block ---------------------------------
    # Scoped to the web app only (not the desktop app, which is already in
    # front of the user) — this exists specifically for "I'm managing this
    # box remotely and it must not fall asleep or sit unlocked".
    async def lock_screen(self) -> None:
        async with self._lock:
            try:
                await asyncio.to_thread(core.lock_screen)
            except ValueError as exc:
                raise ControlError(str(exc)) from exc

    async def unlock_screen(self) -> None:
        """Caller (api.py) MUST have already re-checked the fanctl-web
        password before calling this — see that route's docstring."""
        async with self._lock:
            try:
                await asyncio.to_thread(core.unlock_screen)
            except ValueError as exc:
                raise ControlError(str(exc)) from exc

    async def set_auto_lock(self, enabled: bool) -> None:
        async with self._lock:
            try:
                await asyncio.to_thread(core.set_auto_lock, enabled)
            except ValueError as exc:
                raise ControlError(str(exc)) from exc

    async def set_sleep_blocked(self, blocked: bool) -> None:
        async with self._lock:
            try:
                await asyncio.to_thread(core.set_sleep_blocked, blocked)
            except ValueError as exc:
                raise ControlError(str(exc)) from exc

    async def unstick_fan(self) -> None:
        """Manual trigger for core.unstick_fan() — same recovery the tick
        loop runs on its own when it detects a stuck fan (see
        _check_stuck_fan), exposed as a button for "I can already tell it's
        stuck, don't make me wait 8 seconds for auto-detection"."""
        async with self._lock:
            try:
                await asyncio.to_thread(core.unstick_fan)
            except ValueError as exc:
                raise ControlError(str(exc)) from exc
            finally:
                self._last_applied_pct = None  # force a fresh write next tick
                self._stuck_since = None

    # -- screens, brightness ---------------------------------------------------
    @staticmethod
    def _mode_size(mode_id: str | None, fallback: dict | None) -> tuple[int, int]:
        m = re.match(r"(\d+)x(\d+)", mode_id or "")
        if m:
            return int(m.group(1)), int(m.group(2))
        if fallback:
            return fallback["w"], fallback["h"]
        return 1920, 1080

    def _remember_if_complete(self, mons: list[dict]) -> dict:
        """The user's own arrangement is only trustworthy while every
        connected monitor is on — a subset's layout has been repacked by us.
        Remembered in settings.json on its own, deliberately NOT inside the
        night-mode bundle: turning a screen back on must never depend on night
        mode's bookkeeping having survived."""
        if mons and all(m["enabled"] for m in mons):
            known = {m["connector"]: {
                "x": m["x"], "y": m["y"], "scale": m["scale"], "transform": m["transform"],
                "primary": m["primary"], "mode_id": m["mode"]["id"] if m["mode"] else None,
            } for m in mons}
            if known != (settings.load()["displays_known"] or {}):
                settings.save(displays_known=known)
            return known
        return settings.load()["displays_known"] or {}

    def _display_view(self, mons: list[dict], known: dict) -> dict:
        out, edge = [], 0
        for m in mons:
            g = m if m["enabled"] else known.get(m["connector"])
            mode_id = (m["mode"]["id"] if m["enabled"] and m["mode"] else
                       (known.get(m["connector"]) or {}).get("mode_id") or (m["mode"] or {}).get("id"))
            w, h = self._mode_size(mode_id, m["mode"])
            scale = float((g or {}).get("scale") or 1.0)
            if int((g or {}).get("transform") or 0) in (1, 3, 5, 7):
                w, h = h, w
            w, h = round(w / scale), round(h / scale)
            out.append({"connector": m["connector"], "builtin": m["builtin"], "enabled": m["enabled"],
                        "primary": bool((g or {}).get("primary")), "w": w, "h": h,
                        "x": (g or {}).get("x"), "y": (g or {}).get("y"),
                        "name": (m["product"] or "").strip() or m["connector"],
                        "vendor": m["vendor"], "refresh": round((m["mode"] or {}).get("refresh") or 0),
                        "res": "%dx%d" % self._mode_size(mode_id, m["mode"])})
        # A monitor we've never seen enabled has no remembered position: park it
        # to the right of everything else so it can still be drawn and toggled.
        for v in out:
            if v["x"] is not None:
                edge = max(edge, v["x"] + v["w"])
        for v in out:
            if v["x"] is None:
                v["x"], v["y"], edge = edge, 0, edge + v["w"]
        return {"monitors": out}

    async def displays_view(self) -> dict:
        mons = await asyncio.to_thread(core.get_displays)
        if mons is None:
            raise ControlError("la configuration d'affichage de la session est injoignable")
        return self._display_view(mons, self._remember_if_complete(mons))

    async def set_displays(self, enabled: list[str]) -> dict:
        """Turn exactly ``enabled`` on and every other connected monitor off.
        Positions and modes come from the remembered full arrangement (so a
        monitor comes back where and how it was), and the result is checked
        against what Mutter really reports — it will happily say "ok" to a
        config it then ignores."""
        async with self._display_lock:
            mons = await asyncio.to_thread(core.get_displays)
            if mons is None:
                raise ControlError("la configuration d'affichage de la session est injoignable")
            connected = [m["connector"] for m in mons]
            want = [c for c in dict.fromkeys(enabled) if c in connected]
            if not want:
                raise ControlError("garde au moins un écran allumé")
            known = self._remember_if_complete(mons)

            def spec_for(on: set) -> list[dict]:
                out = []
                for m in mons:
                    g = known.get(m["connector"]) or (m if m["enabled"] else {})
                    out.append({"connector": m["connector"], "enabled": m["connector"] in on,
                                "x": g.get("x"), "y": g.get("y"), "scale": g.get("scale", 1.0),
                                "transform": g.get("transform", 0), "primary": g.get("primary", False),
                                "mode_id": g.get("mode_id")})
                return out

            async def apply(on: set) -> list[str]:
                try:
                    after = await asyncio.to_thread(core.apply_displays, spec_for(on))
                except ValueError as exc:
                    raise ControlError(str(exc)) from exc
                if set(after) != set(on):
                    raise ControlError("le bureau a ignoré la configuration (actifs : %s)"
                                       % ", ".join(sorted(after)))
                return after

            now_on = [m["connector"] for m in mons if m["enabled"]]
            to_drop = [c for c in now_on if c not in want]
            if to_drop:
                # Switching a monitor off while something captures the screen
                # (OBS, a portal screenshare) crashed GNOME Shell with SIGSEGV
                # and took the whole login session down (2026-12-14 23:14).
                # Refuse instead; and if the desktop can't even say, refuse too.
                casts = await asyncio.to_thread(core.active_casts)
                if casts is None:
                    raise ControlError("impossible de savoir si une capture d'écran est active : "
                                       "écrans laissés tels quels par sécurité")
                if casts:
                    raise ControlError("une capture d'écran est active (OBS ?) : écrans laissés allumés, "
                                       "sinon GNOME Shell plante et la session est perdue — "
                                       "arrête la capture puis réessaie")
            if len(to_drop) > 1:
                # Never drop more than one monitor per compositor reconfiguration
                # (see DISPLAY_DROP_SETTLE_S). External screens go first and the
                # laptop panel last; each step must leave the desktop answering
                # before the next one starts, otherwise stop right there with
                # the remaining screens still on.
                # Order: DisplayLink/evdi screens first, then the others, the
                # primary one and the laptop panel last.
                builtin = {m["connector"] for m in mons if m["builtin"]}
                primary = {c for c, g in known.items() if g.get("primary")}
                to_drop.sort(key=lambda c: (c in builtin, c in primary, not c.startswith("DVI")))
                on = set(now_on)
                for conn in to_drop[:-1]:
                    if await asyncio.to_thread(core.active_casts) != 0:
                        raise ControlError("une capture d'écran vient de démarrer : arrêt avant "
                                           "d'éteindre %s" % conn)
                    on.discard(conn)
                    await apply(on)
                    await asyncio.sleep(DISPLAY_DROP_SETTLE_S)
                    if await asyncio.to_thread(core.get_displays) is None:
                        raise ControlError("le bureau ne répond plus après l'extinction de %s : "
                                           "arrêt avant d'éteindre les autres écrans" % conn)
            if to_drop and await asyncio.to_thread(core.active_casts) != 0:
                raise ControlError("une capture d'écran vient de démarrer : arrêt avant "
                                   "d'éteindre les derniers écrans")
            await apply(set(want))
        # The layout just changed: the software veil is keyed by position, so put every
        # screen's remembered brightness back where it belongs, without delaying the answer.
        asyncio.get_running_loop().call_later(
            1.5, lambda: asyncio.ensure_future(self._screens_refresh()))
        return await self.displays_view()

    async def _apply_enabled(self, enabled: list[str]) -> None:
        """set_displays, but only when it would change anything — selecting a
        profile must not blank the screens for a second to re-apply the
        arrangement they already have."""
        mons = await asyncio.to_thread(core.get_displays)
        if mons is None:
            raise ControlError("la configuration d'affichage de la session est injoignable")
        connected = {m["connector"] for m in mons}
        want = {c for c in enabled if c in connected}
        if not want or want == {m["connector"] for m in mons if m["enabled"]}:
            return
        await self.set_displays(sorted(want))

    # -- per-screen brightness (display.py: laptop backlight, DDC/CI, software veil) -------
    SCREENS_WATCH_SECONDS = 12

    async def _screens_refresh(self, refresh: bool = False) -> list:
        """(Re)discover the screens. Whenever the set of screens, their positions or what can
        control them changed (login, hot-plug, layout change, veil extension coming up), the
        remembered level of every DDC / veil screen is put back, by EDID identity."""
        async with self._screens_lock:
            def work():
                screens = display.discover(refresh=refresh)
                sig = frozenset((s.key, s.connector, s.backend, s.x, s.y) for s in screens)
                if sig != self._screens_sig:
                    display.restore_saved(screens)
                    self._screens_sig = sig
                return screens
            self._screens = await asyncio.to_thread(work)
            return self._screens

    async def _screens_watch(self) -> None:
        try:
            await asyncio.sleep(3)
            while True:
                try:
                    await self._screens_refresh()
                except Exception as exc:  # keep watching whatever happens
                    log.warning("screens watch: %s", exc)
                await asyncio.sleep(self.SCREENS_WATCH_SECONDS)
        except asyncio.CancelledError:
            return

    @staticmethod
    def _screen_json(s) -> dict:
        return {"key": s.key, "connector": s.connector, "name": s.name, "backend": s.backend,
                "level": None if s.level is None else round(s.level * 100),
                "min": round(s.min_level * 100), "primary": s.primary, "builtin": s.builtin,
                "note": s.note, "ceiling": round(s.ceiling * 100), "hw": s.hw_backend != "none"}

    async def screens_view(self, refresh: bool = False) -> dict:
        try:
            screens = await self._screens_refresh(refresh)
        except Exception as exc:
            raise ControlError("écrans injoignables : %s" % exc) from exc
        return {"screens": [self._screen_json(s) for s in sorted(screens, key=lambda s: (s.x, s.y))],
                "veil_all": display.veil_all_enabled() and any(s.backend == "dim" for s in screens),
                "veil_ok": display.veil_available()}

    # -- equalizer (display.equalize): same real light output on every measured screen ------------

    async def equalizer_view(self) -> dict:
        try:
            screens = await self._screens_refresh()
        except Exception as exc:
            raise ControlError("écrans injoignables : %s" % exc) from exc
        cfg = display.lux_cfg()
        rows = []
        for s in sorted(screens, key=lambda s: (s.x, s.y)):
            e = cfg.get(s.key) or {}
            rows.append({"key": s.key, "connector": s.connector, "name": s.name, "backend": s.backend,
                         "lux_max": e.get("max"), "mid_pct": e.get("mid_pct"), "mid_lux": e.get("mid_lux"),
                         "gamma": round(display.screen_gamma(s, e), 2) if e else None})
        return {"screens": rows}

    async def equalizer_save(self, key: str, lux_max, mid_pct, mid_lux) -> dict:
        try:
            await asyncio.to_thread(display.lux_save, key, lux_max, mid_pct, mid_lux)
        except ValueError as exc:
            raise ControlError(str(exc)) from exc
        return await self.equalizer_view()

    async def equalize(self, pct, lux, apply: bool) -> dict:
        """Compute (and with `apply`, set) the per-screen levels that equalize the light output."""
        screens = await self._screens_refresh()
        res = await asyncio.to_thread(display.equalize, screens, pct, lux)
        by_key = {s.key: s for s in screens}
        out = {}
        for key, r in res["levels"].items():
            s = by_key[key]
            out[key] = {"connector": s.connector, "name": s.name, "pct": round(r["level"] * 100), "lux": r["lux"],
                        "gamma": r["gamma"], "clamped": r["clamped"]}
        if apply:
            for key, r in out.items():
                await self.set_screen_level(key, float(r["pct"]))
        return {"ref_lux": res["ref_lux"], "target_lux": res["target_lux"], "levels": out,
                "skipped": [{"key": k, "name": by_key[k].name} for k in res["skipped"]], "applied": apply}

    async def set_veil_all(self, enabled: bool) -> dict:
        """"Voile partout" : tous les écrans pilotés par le seul voile logiciel (voir display.py)."""
        async with self._screens_lock:
            def work():
                screens = display.discover(refresh=True)
                display.set_veil_all(enabled, screens)
                self._screens_sig = None          # la surveillance recalcule tout au prochain passage
            try:
                await asyncio.to_thread(work)
            except Exception as exc:
                raise ControlError("voile : %s" % exc) from exc
        return await self.screens_view(refresh=True)

    async def set_screen_ceiling(self, key: str, pct: float) -> int:
        screen = next((s for s in self._screens if s.key == key), None)
        if screen is None:
            raise ControlError("écran introuvable (débranché ?)")
        async with self._screen_locks.setdefault(key, asyncio.Lock()):
            try:
                await asyncio.to_thread(display.set_ceiling, screen, pct / 100.0)
            except Exception as exc:
                raise ControlError("%s : %s" % (screen.name, exc)) from exc
        return round(screen.ceiling * 100)

    # -- window placement (GNOME extension fanctl-windows) ----------------------

    async def windows_call(self, fn, *args):
        try:
            return await asyncio.to_thread(fn, *args)
        except ValueError as exc:
            raise ControlError(str(exc)) from exc
        except Exception as exc:
            raise ControlError("fenêtres : %s (extension fanctl-windows activée ? session à rouvrir ?)" % exc) from exc

    async def _apply_profile_screens(self, levels: dict, second_pass: bool = True) -> set:
        """Put a profile's per-screen brightness on the screens it knows (by EDID identity);
        screens it doesn't know, or that are unplugged, are left alone. The layout may still
        be settling after the profile's screens were switched, so a second pass follows.
        Returns the keys that were actually set."""
        done: set = set()

        def work():
            screens = display.discover(refresh=True)
            by_key = {s.key: s for s in screens}
            for key, pct in levels.items():
                s = by_key.get(key)
                if s is not None and s.backend != "none":
                    try:
                        display.set_level(s, max(s.min_level, pct / 100.0))
                        done.add(key)
                    except Exception as exc:
                        log.warning("profile brightness %s: %s", s.name, exc)
            display._flush_pending()   # saved levels = the profile's, so the watcher agrees
            return screens
        async with self._screens_lock:
            self._screens = await asyncio.to_thread(work)
        if second_pass:
            asyncio.get_running_loop().call_later(
                3.0, lambda: asyncio.ensure_future(self._apply_profile_screens(levels, False)))
        return done

    async def set_screen_level(self, key: str, pct: float) -> int:
        screen = next((s for s in self._screens if s.key == key), None)
        if screen is None:   # screens changed since the last look
            screens = await self._screens_refresh()
            screen = next((s for s in screens if s.key == key), None)
        if screen is None:
            raise ControlError("écran introuvable (débranché ?)")
        if screen.backend == "none":
            raise ControlError(screen.note or "cet écran n'est pas réglable")
        lock = self._screen_locks.setdefault(key, asyncio.Lock())
        async with lock:
            try:
                await asyncio.to_thread(display.set_level, screen, pct / 100.0)
            except Exception as exc:
                raise ControlError("%s : %s" % (screen.name, exc)) from exc
        return round(screen.level * 100)

    async def set_brightness(self, pct: int, *, only_if_changed: bool = False) -> None:
        if only_if_changed and await asyncio.to_thread(core.get_brightness) == pct:
            return
        try:
            await asyncio.to_thread(core.set_brightness, pct)
        except ValueError as exc:
            raise ControlError(str(exc)) from exc

    # -- night mode ------------------------------------------------------------
    @staticmethod
    def _find_night_profile(profiles: list[dict]) -> dict | None:
        return next((p for p in profiles if p["name"].strip().lower() == NIGHT_PROFILE_NAME), None)

    async def _night_capture(self, extra: dict) -> dict:
        """Everything night mode will need to put back, read BEFORE anything
        is changed."""
        mons = await asyncio.to_thread(core.get_displays)
        if mons is None:
            raise ControlError("la configuration d'affichage de la session est injoignable")
        self._remember_if_complete(mons)
        return {"active": True,
                "pre_enabled": [m["connector"] for m in mons if m["enabled"]],
                "pre_brightness": await asyncio.to_thread(core.get_brightness),
                "internal": [m["connector"] for m in mons if m["builtin"]],
                **extra}

    async def _night_enter_plain(self) -> None:
        """Night mode as a side effect of selecting a night_mode profile —
        nothing to remember about which profile/fan mode came before."""
        await self._night_start(await self._night_capture({}))

    async def _night_start(self, pre: dict) -> None:
        """Keep the laptop's own screen on (dimmed to the floor — 0 would
        switch its light off entirely), turn every other monitor off."""
        if self._night_mode_active:
            return
        internal = pre.pop("internal", [])
        settings.save(night_mode=pre)
        self._night_mode_active = True
        problems = []
        if internal:
            try:
                await self._apply_enabled(internal[:1])
            except ControlError as exc:
                problems.append("écrans : %s" % exc)
        if pre.get("pre_brightness") is not None:
            try:
                await self.set_brightness(core.NIGHT_BRIGHTNESS_PCT)
            except ControlError as exc:
                problems.append("luminosité : %s" % exc)
        if problems:
            self._last_error = "Mode nuit — " + " · ".join(problems)

    async def _night_exit(self) -> dict | None:
        """Put the screens and brightness back. The saved state is only
        cleared once that actually worked, so a failed attempt can simply be
        retried instead of leaving monitors off with nothing left to restore
        them from."""
        saved = settings.load()["night_mode"]
        if not saved or not saved.get("active"):
            self._night_mode_active = False
            return None
        if saved.get("pre_enabled"):
            await self._apply_enabled(saved["pre_enabled"])
        if saved.get("pre_brightness") is not None:
            await self.set_brightness(max(core.MIN_BRIGHTNESS_PCT, saved["pre_brightness"]))
        settings.save(night_mode=None)
        self._night_mode_active = False
        return saved

    async def enter_night_mode(self) -> None:
        if self._night_mode_active:
            return
        night = self._find_night_profile(self.profiles)
        if night is None:
            raise ControlError('aucun profil nommé "night mode" — crée-en un d\'abord')
        hw = await asyncio.to_thread(core.read_state)
        pre = await self._night_capture({"pre_profile_id": self.selected_id,
                                         "pre_fan_mode": hw.get("fan_mode"),
                                         "pre_curve_active": self.curve_active})
        await self.select_profile(night["id"], skip_night=True)
        await self.set_fan_mode(core.FAN_CURVE)
        await self._night_start(pre)

    async def exit_night_mode(self) -> None:
        saved = await self._night_exit()
        if saved is None:
            return
        pre_id = saved.get("pre_profile_id")
        if pre_id and self._profile(pre_id):
            await self.select_profile(pre_id, skip_night=True)
        if saved.get("pre_curve_active"):
            await self.set_fan_mode(core.FAN_CURVE)
        elif saved.get("pre_fan_mode") in (core.FAN_MAX_EFFORT, core.FAN_FIRMWARE):
            await self.set_fan_mode(saved["pre_fan_mode"])

    async def delete_profile(self, profile_id: str) -> None:
        if self._profile(profile_id) is None:
            raise ControlError("no such profile")
        self.profiles = [p for p in self.profiles if p["id"] != profile_id]
        if profile_id == self._default_profile_id:
            await self.set_default_profile(None)
        if profile_id == self.selected_id:
            self.selected_id = self.profiles[0]["id"] if self.profiles else None
            if not self.profiles and self.curve_active:
                await self.set_fan_mode(core.FAN_FIRMWARE)  # nothing left to follow
        self._persist_profiles()

    # -- live curve loop (ports gui.py's _tick / _drive_curve / _ease_toward) --
    def _smoothed_hottest_temp(self, now: float) -> float | None:
        temp = sensors.hottest_temp()
        if temp is not None:
            self._temp_history.append((now, temp))
        cutoff = now - TEMP_SMOOTHING_WINDOW_S
        self._temp_history = [(t, v) for t, v in self._temp_history if t >= cutoff]
        if not self._temp_history:
            return temp
        return sum(v for _, v in self._temp_history) / len(self._temp_history)

    def _ease_toward(self, target: int, now: float) -> int:
        if self._eased_pct is None:
            self._eased_pct = float(target)
            self._eased_at = now
            return int(round(self._eased_pct))
        elapsed = now - self._eased_at
        self._eased_at = now
        if target >= self._eased_pct:
            self._eased_pct = float(target)
        else:
            max_drop = (100.0 / FAN_RELEASE_SECONDS) * elapsed
            self._eased_pct = max(target, self._eased_pct - max_drop)
        return int(round(self._eased_pct))

    async def _drive_curve(self) -> None:
        if not self.curve_active:
            return
        now = time.monotonic()
        temp = self._smoothed_hottest_temp(now)
        prof = self._profile(self.selected_id)
        points = prof["points"] if prof else []
        if temp is None or not points:
            self._curve_text = "No curve data available"
            return
        # CPU boost state (refreshed every tick) picks the floor: strict with
        # boost on, lower with it off. Unknown -> on, the safe side.
        raw_pct = curves.evaluate(points, temp, self._boost)
        if raw_pct is None:
            return
        target = min(100, raw_pct + FAN_SPEED_MARGIN_PCT)
        pct = self._ease_toward(target, now)
        if pct != self._last_applied_pct:
            self._last_applied_pct = pct
            try:
                await self._apply("curve", pct)
            except ControlError as exc:
                self._curve_text = str(exc)
                self._last_error = str(exc)
                return
        if self._stress_override:
            self._curve_text = "STRESS OVERRIDE — forcing 100% (a sensor hit 90C while a fan was at 0 RPM)"
        else:
            name = prof["name"] if prof else "profile"
            self._curve_text = "%s — %d°C (hottest) → %d%%" % (name, temp, pct)

    def _check_stress_override(self, sensor_data: dict, hw: dict) -> None:
        if self.curve_active:
            return
        if hw.get("fan_mode") != core.FAN_FIRMWARE:
            return
        hot = any(c is not None and c >= STRESS_C for _, _, c in sensor_data["temps"])
        stalled = any(rpm == 0 for _, _, rpm in sensor_data["fans"])
        if not (hot and stalled):
            return
        self._stress_override = True
        self.curve_active = True
        self._last_applied_pct = None
        self._eased_pct = 100.0
        self._eased_at = time.monotonic()

    async def _check_stuck_fan(self, sensor_data: dict, now: float) -> None:
        """Detects the known HP Victus 16 EC bug where it stops honoring any
        pwm1 write (see core.unstick_fan's docstring for the full story —
        this has now happened twice on real hardware with no software fix
        that prevents it outright, only a recovery once it's noticed). The
        tell: we keep telling the fan a duty via _drive_curve, but the real
        readback (sensor_data["pwm_pct"]) stops moving to match it at all.
        """
        if not self.curve_active or self._last_applied_pct is None:
            self._stuck_since = None
            return
        actual = sensor_data["pwm_pct"]
        if actual is None or abs(actual - self._last_applied_pct) <= STUCK_TOLERANCE_PCT:
            self._stuck_since = None
            self._unstick_attempts = 0
            return
        if self._stuck_since is None:
            self._stuck_since = now
            return
        if now - self._stuck_since < STUCK_CONFIRM_SECONDS:
            return
        if self._last_unstick_attempt is not None and now - self._last_unstick_attempt < UNSTICK_COOLDOWN_SECONDS:
            return
        if self._unstick_attempts >= UNSTICK_MAX_ATTEMPTS:
            return  # stop auto-retrying a problem it can't actually fix; last_error stays visible
        self._last_unstick_attempt = now
        self._unstick_attempts += 1
        self._curve_text = "⚠ Ventilo bloqué détecté — déblocage automatique en cours…"
        try:
            await asyncio.to_thread(core.unstick_fan)
            self._last_error = None
        except ValueError as exc:
            self._last_error = "Déblocage auto a échoué : %s" % exc
        finally:
            self._last_applied_pct = None
            self._stuck_since = None

    async def _tick_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(TICK_SECONDS)
                try:
                    # core.read_state() now also shells out to D-Bus/systemctl
                    # (power mode, sleep-block status) — fetched once here and
                    # reused for both the stress-check and the snapshot below,
                    # instead of once each, to keep the per-tick subprocess
                    # count down.
                    now = time.monotonic()
                    sensor_data = sensors.read()
                    hw = core.read_state()
                    self._boost = hw.get("turbo_value") != 0
                    self._check_stress_override(sensor_data, hw)
                    if self.curve_active:
                        await self._drive_curve()
                    await self._check_stuck_fan(sensor_data, now)
                    await self._keep_gpu_cap(now)
                    await self._keep_cpu_cap(now)
                    if self._on_tick is not None:
                        self._on_tick(self.snapshot(sensor_data, hw))
                except Exception:  # keep the loop alive no matter what
                    log.exception("tick failed")
        except asyncio.CancelledError:
            return

    # -- snapshot for the API / SSE -----------------------------------------
    def snapshot(self, sensor_data: dict | None = None, hw: dict | None = None) -> dict:
        if sensor_data is None:
            sensor_data = sensors.read()
        if hw is None:
            hw = core.read_state()
        return {
            "temps": [{"key": k, "label": lbl, "c": c} for k, lbl, c in sensor_data["temps"]],
            "fans": [{"key": k, "label": lbl, "rpm": rpm} for k, lbl, rpm in sensor_data["fans"]],
            "pwm_pct": sensor_data["pwm_pct"],
            "fan_mode": hw["fan_mode"],
            "curve_active": self.curve_active,
            "curve_text": self._curve_text,
            "stress_override": self._stress_override,
            "pstate_active": hw["pstate_active"],
            "turbo_value": hw["turbo_value"],
            "cpu_clock_cap": self._cpu_cap,
            "cpu_clock_min": (core.cpu_freq_range_mhz() or (None, None))[0],
            "cpu_clock_max": (core.cpu_freq_range_mhz() or (None, None))[1],
            "gpu_clock_cap": self._gpu_cap,
            "gpu_clock_min": core.GPU_CLOCK_MIN_MHZ,
            "gpu_clock_max": core.GPU_CLOCK_MAX_MHZ,
            "min_perf_pct": hw["min_perf_pct"],
            "power_mode": hw["power_mode"],
            "power_modes": list(core.POWER_MODES),
            "sleep_blocked": hw["sleep_blocked"],
            "auto_lock_enabled": hw["auto_lock_enabled"],
            "brightness": hw["brightness"],
            "min_brightness": core.MIN_BRIGHTNESS_PCT,
            "night_mode_active": self._night_mode_active,
            "has_night_profile": self._find_night_profile(self.profiles) is not None,
            "profiles": self.profiles,
            "selected_id": self.selected_id,
            "default_profile_id": self._default_profile_id,
            "last_error": self._last_error,
            **(self.extra_snapshot() if self.extra_snapshot else {}),
        }
