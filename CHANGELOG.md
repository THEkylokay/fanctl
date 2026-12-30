# Changelog

All notable changes to fanctl, in reverse-chronological order (newest first).

## Unreleased

- **Windows: moving or resizing a new window is no longer undone.** The settling period added on 2026-12-29 (to undo apps
  that maximize themselves) also put back windows the user had moved, for up to 12 s after opening them. Now it ends the
  moment the user touches the window (grabs it with the mouse or keyboard, clicks or types in it): from then on the window
  is theirs and where they leave it is learned as usual. The period itself is shorter (8 s right after the login, 4 s
  otherwise, was 12 / 4.5) and a window is placed as soon as it is mapped, not 120 ms later. Nested-shell tests:
  `tests/nested-shell/user-move.sh` (a fake user moves the window with Alt+F7 through Mutter's RemoteDesktop; the old
  extension fails it) and `late-maximize.sh` still pass. Needs one log out / log in.
- **Applications: a container stopped from outside is no longer reported as a crash.** After a start from fanctl,
  a `docker stop` done elsewhere left the exit code 143 (SIGTERM) and the panel showed "design-board s'est arrêté
  (code 143)" with an error log. 143 now reads as a normal stop; 137 (SIGKILL / out of memory) is still an error.
  Test added in `web/apps-helper/test_fanctl_apps.py`. Takes effect when the helper next wakes up (it exits when idle).
- **Boot default profile, really fixed: the screens' brightness was never applied after a boot without login.**
  The previous fix was right but never ran: with nobody logged in, the screens code raised a plain `RuntimeError`,
  `select_profile` only tolerated `ControlError`, so the fire-and-forget boot task died silently before it
  even started waiting for the session (log: "boot: applying default profile" and nothing after). Now every optional
  part of a profile is tolerated (`_soft` logs and goes on) and the boot task logs any failure. Regression test
  `tests/test_boot_profile.py` (fails without the fix).
- **Windows no longer come back maximized after a login.** Many apps (Electron, Chromium, Qt, GTK4) maximize themselves
  or restore their own size a few seconds after their first frame, after fanctl-windows had already placed them (it only
  tried at 0.1 s and 0.9 s). A new window now has a grace period (12 s after a login, 4.5 s for windows opened later):
  it is re-checked at 0.1/0.9/2.2/4.5/8/12 s, a self-maximize is undone within 0.2 s, and nothing is learned from the window
  meanwhile (so an app's own maximize can no longer overwrite a saved rule). Verified in a nested headless GNOME Shell
  (`tests/nested-shell/late-maximize.sh`: old extension stays maximized, new one goes back to the saved 500x400).
  Needs one log out / log in to be loaded.
- **Web: can be shown inside the 3D Hub (`http://<host>:1111`).** New env `FANCTL_FRAME_ANCESTORS` (space-separated
  http(s) origins; default `http://localhost:1111 http://127.0.0.1:1111`, the LAN one goes in the untracked `web/.env`):
  the CSP gets `frame-ancestors 'self' <origins>` and `X-Frame-Options: DENY` is only sent when the list is empty.
  Nobody else can frame the UI.
- **Web: the startup default profile now also applies its screens and brightness.** The profile is
  selected ~5 s after the container starts, which is BEFORE anyone logs in, so the screens, the laptop
  backlight and the per-screen levels of the profile could not be reached; after the login the screens
  watcher then restored the LAST remembered levels (after a night-movie evening: 0 % on every monitor).
  When the desktop session was not up yet, the boot code now waits for it (up to 15 min), applies the
  profile's screens, laptop brightness and per-screen levels, and retries the levels for ~80 s so the
  DisplayLink veil extension, which loads a few seconds after the login, gets them too.
- **Homelab « à la demande » — phase 1: start/stop apps from fanctl ("🧩 Applications" tab).** One card per app of
  a host-side catalogue (`~/.config/fanctl-apps/catalogue.json`): the icon opens the app only when it is started AND
  healthy (greyed otherwise), the toggle below goes stopped → starting (spinner until the healthcheck passes) →
  running → stopping, or error (message + log excerpt). Docker is never reachable from the fanctl container: a new
  host service `web/apps-helper/` (systemd user socket-activated, same pattern as the screen helper) only knows the
  catalogue (a fixed whitelist: `compose up -d`, `stop`, status, logs; project dirs only under the two `common`
  roots) and refuses to start two apps of the same GPU group. API: `GET /api/apps`, `POST /api/apps/{id}/start|stop`,
  `GET /api/apps/{id}/logs`. Design Board is now on-demand (`restart: "no"`, `init: true`). Plan and open
  decisions: `docs/homelab-plan.md`; proxy proof of concept: `homelab/proxy/`; Docker-on-SSD procedure (not run):
  `docs/homelab-docker-sur-ssd.md`.
- **Remote desktop: much lower latency, held modifiers, mouse panel, resizable keys.**
  Video now runs in "pull" mode (`GET /api/remote/frame`): one request = the latest frame, asked again as soon as
  it has arrived, so nothing piles up in network buffers (the old endless MJPEG stream drifted behind on Wi-Fi);
  presets use smaller/lighter frames (a desktop JPEG weighs 100–300 KB) and the helper no longer sleeps between
  frames. Ctrl (left and right), ⊞, Alt are now real held keys on the PC: they stay down 3 s after the last key
  you tap (each tap on any on-screen key resets the delay of all of them, so Alt → Ctrl accumulate, Alt+Tab+Tab
  works, a lone ⊞ opens the overview when it is released); touching a held key releases it at once. AltGr is a
  3 s layer (consumed by a key that has an AltGr character), Shift stays one-shot. The host helper releases any
  key or mouse button still held 10 s after its last refresh (phone gone). New mouse panel (right of the keyboard,
  or in the right half in landscape fullscreen): left / wheel-click / right buttons (really pressed while held),
  double click, drag toggle and a scroll joystick (all four directions, speed follows how far you push).
  Fullscreen bar: ◨ shows/hides the right half of the keyboard, 🖱️ swaps it for the mouse, A− / A+ resize the keys
  (also a slider in the toolbar, remembered); keys are 15 % lower.
- **Remote desktop: on-screen full AZERTY keyboard instead of the phone keyboard.** All keys (Échap, F1–F12, arrows,
  Début/Fin/Pg, Ctrl/Alt/AltGr/⊞, sticky modifiers, Verr. Maj, key repeat). Portrait (fullscreen or not): whole
  keyboard under the screens. Landscape fullscreen: split in two halves left and right; keys over the picture are
  translucent, keys on the black margin (or the page) are opaque. The screens keep their real aspect ratio
  everywhere (letterboxed in fullscreen, never stretched); fullscreen now covers screens + keyboard, with a small
  floating bar (keyboard, drag, exit). CSS fullscreen fallback where the Fullscreen API is missing (iOS).
- **Brightness equalizer (Écrans tab).** Enter each screen's lux at 100 % (lux meter, same distance, white
  screen); a "Niveau" slider picks a common light output (100 % = as bright as the weakest screen can get) and
  fanctl computes each screen's setting (real backlight/DDC: linear; software veil: gamma 2.2, or fitted from an
  optional 2nd measure). Nothing changes until "Appliquer"; "Dans le profil" stores the levels in the selected
  profile (e.g. a "night perf" profile that keeps performance but dims every screen equally).
  `GET/PUT /api/screens/equalizer`, `POST /api/screens/equalize {pct, apply}`; measures in `~/.config/fanctl/lux.json`.
- **"Voile partout" + calibration, master slider (Écrans › Luminosité).** One switch puts every screen under the
  software veil only (laptop backlight / DDC parked at 100 %), so all screens obey the same law; a per-screen
  calibration ceiling (30–100 %) brings each panel's 100 % down to the dimmest one's (veil applied = level ×
  ceiling), so the same % looks alike. Switching off restores the real levels. New "Tous" slider sets every
  screen at once. `POST /api/screens/veil-all`, `POST /api/screens/ceiling`; config in `~/.config/fanctl/veil.json`.
  Also fixes a veil left on a screen that is driven by DDC/backlight (invisible to the sliders, darkened it
  for good): it is lifted.
- **Remote desktop in the web UI ("🖱️ À distance" tab).** Live view of every monitor, laid out like the real desk
  (overview) or one at a time at higher quality (Éco / Normal / Fluide), usable from a phone. Optional controls:
  finger = mouse on the touched monitor (tap = click, long press or two-finger tap = right click, drag = move
  the pointer, two fingers = scroll, "✋ Glisser" = drag-and-drop), on-demand on-screen keyboard (native phone
  keyboard through a hidden field) plus a special-keys bar with sticky Ctrl/Alt/Maj/Super. Off by default, three
  locks: fanctl login → "bureau à distance" switch → controls armed by re-typing the fanctl password (per browser
  session, disarmed after 15 min idle). Capture and input go through a small host-side service
  (`web/screen-helper/`, systemd socket-activated, unix socket only — no network port) using GNOME's Mutter
  ScreenCast/RemoteDesktop D-Bus APIs (no permission dialog, no root, no uinput). API: `GET|PUT /api/remote`,
  `POST /api/remote/controls`, `GET /api/remote/monitors|stream`, `POST /api/remote/input`.
- **Clean shutdown from the web UI ("⏻ Arrêt propre").** Stops OBS gracefully (recordings, stream, replay buffer
  and virtual camera are stopped over obs-websocket and awaited, 10 min max, then OBS gets SIGTERM — a plain kill
  corrupts OBS's state), closes Chrome and Brave in parallel (SIGTERM → SIGKILL after 10 s), 10 s cancellable
  countdown, then `PowerOff` through logind. One-off scheduled shutdown (`PUT/DELETE /api/shutdown/schedule`),
  at most 5 days ahead, persisted in `~/.config/fanctl/shutdown.json`. Aborts before closing anything if OBS runs
  but its websocket is unreachable (button to force). New env: `OBS_WS_PASSWORD`, `OBS_WS_HOST`, `OBS_WS_PORT`,
  `FANCTL_SHUTDOWN_DRY_RUN`; the compose file now uses `pid: host` and `host.docker.internal`.
- **Up to 20 profiles, shown as a dropdown when they stop fitting.** `MAX_PROFILES` 8 → 20. The web
  UI keeps the tab row while all tabs fit on one row and there are at most 8 profiles, and switches
  to a dropdown (with a `n / 20` counter) otherwise; the desktop app does the same beyond 8. When the
  limit is reached, the "+ Nouveau" button is replaced by "Maximum atteint" instead of vanishing.
- **Duplicate a profile** (web "⧉ Dupliquer", desktop "Duplicate"): copies the curve (as shown, unsaved
  edits included) and every attached setting under "<name> (copie)", appended at the end and selected.
  `POST /api/profiles/{id}/duplicate`.
- **Windows back on the right screen: new GNOME extension `fanctl-windows`.** "Deja Window"
  remembers a window's screen as Mutter's monitor NUMBER, which changes at every boot (DisplayLink
  screens enumerate late), and keeps re-learning wrong positions. The new extension identifies a
  screen by its EDID key (`vendor|product|serial`, same as the brightness code), stores x/y
  relative to that screen, and never touches a window whose screen is unplugged. One rule per
  application (WM_CLASS): screen, x, y, width, height, maximized, workspace, follow, enabled, kept
  in `~/.config/fanctl/windows.json`. It imports Deja Window's saved states once (the screen is
  the one containing the saved point, its stale monitor number is ignored). Logic is covered by
  `tests/windows-logic.test.mjs` and was run in a nested headless GNOME Shell. D-Bus
  `org.fanctl.Windows`; web API `GET /api/windows`, `PUT /api/windows/rule|options`,
  `POST /api/windows/delete|capture|apply`. Needs one log out / log in to be discovered.
- **Web UI redesign: two tabs, no wasted space.** "Système" (default): sensors, fans, sliders,
  power and system on the left, the profile editor (curve, points table, attached settings) on
  the right, all on one 16:9 screen. "Écrans": layout map, per-screen brightness, night mode and
  the new window-placement table (screen dropdown per application, X/Y/size, maximized,
  workspace, follow, capture / apply / delete). Responsive: wide, tall and phone (the table
  turns into small cards). All the inline help paragraphs were removed; they are documented in
  the README ("Web interface") instead.

- **Web: brightness is sent when the slider is RELEASED.** The first version sent a request at
  every % while dragging (slow DDC / veil writes piling up, the slider fighting the refresh); now
  the value stays a local draft during the drag and one request goes out on release, one at a time
  per screen. "Appliquer" is only for switching screens on/off.
- **Web: sliders no longer jump back while being set.** Turbo, CPU and GPU sliders ignore
  snapshots still in flight for 4 s after release (and also react to keyboard/touch input).
- **Web: per-screen brightness saved in each profile.** "Enregistrer" now attaches the
  brightness of EVERY screen (by EDID identity, `screen_levels`) to the profile; selecting the
  profile puts each known screen back to its level (unknown / unplugged screens are left alone;
  a second pass 3 s later covers screens still settling after a layout change). Not captured
  while night mode is on, so night mode cannot leak into a day profile.
- **Web: CPU frequency cap (MHz), per profile.** New "Fréquence CPU" slider (800 MHz to the top
  of the range, "AUTO" = no cap) next to the GPU one. It writes `scaling_max_freq` of every
  cpufreq policy (hybrid CPUs: P-cores and E-cores each stay under their own maximum), is
  remembered across reboots/container restarts, re-asserted every 30 s if something moves it,
  and attached to profiles (`cpu_max_mhz`). Combines with the Turbo % (the lowest limit wins).
  API: `POST /api/cpu-clock {mhz}`.
- **Web: live brightness for every screen.** The "Écrans & luminosité" panel now has one
  slider per connected screen (laptop backlight, DDC/CI screens, software-veil screens), applied
  in real time while dragging (one request in flight per screen, newest position wins). Only
  switching screens on/off still needs the "Appliquer" button. Works for any screens: they are
  found through Mutter, take the best back-end they support, and are identified by EDID
  (vendor|product|serial) instead of connector/position. Levels are remembered in
  `settings.json` (`screen_levels`) and put back by a background watcher after a login, a
  hot-plug, a layout change or when the veil extension comes up. API: `GET /api/screens[?refresh=1]`,
  `POST /api/screens/brightness {key, pct}`. The container now ships `ddcutil` and `gdbus`
  (`libglib2.0-bin`); `app/display.py` no longer needs PyGObject for brightness (it talks D-Bus
  through `gdbus`, as the session user via `setpriv` when run as root).
- **Desktop app: per-screen brightness ("Screens" button + `fanctl screens`).** One slider
  per connected screen, picked per screen by `app/display.py`: laptop panel through Mutter's
  `SetBacklight`; external screens that answer DDC/CI through `ddcutil` (VCP 0x10, real
  backlight); everything else through a software veil. Screens behind a DisplayLink dock
  (USB-C -> HDMI) cannot be reached by ddcutil (DisplayLink forwards no DDC/CI, its I2C bus only
  serves the EDID) and their virtual CRTCs have no gamma ramp, so the veil is a GNOME Shell
  extension (`share/gnome-shell/extensions/fanctl-dim@kylokay.local`, D-Bus `org.fanctl.Dim`)
  that darkens the picture; the backlight stays at full power. The extension is only discovered
  at the next login on Wayland. CLI: `fanctl screens`, `fanctl screens set <connector|name> <0-100>`.
- **Web: default profile at PC startup.** A "☆ Définir par défaut" button in the
  Profiles panel marks one profile (shown with a ★ on its tab) that is selected
  once per PC boot, ~5 s after the container starts. The kernel boot id decides:
  a container restart or rebuild never re-applies it, and the first run after
  enabling the feature only records the boot id. Stored in `settings.json`
  (`default_profile_id`, `last_boot_id`), cleared automatically if the profile is deleted.
- **Web: screens are now switched off one at a time.** Selecting a profile that
  drops several monitors at once (perf -> night mode: 4 screens -> 1) used to send
  a single `ApplyMonitorsConfig`, which crashed GNOME Shell (SIGSEGV in libmutter,
  `meta_monitor_mode_foreach_crtc`) and killed the whole session. External screens
  now go first, the laptop panel last, with a 2.5 s pause and a "does the desktop
  still answer?" check between each; on no answer it stops with the rest still on.
- **Web: no screen switch-off while a screen capture is active.** The one-at-a-time
  drop was not enough: with OBS capturing a monitor, switching it off tore the stream
  down inside GNOME Shell, which segfaulted again (2026-12-14 23:14, session lost).
  fanctl now refuses to drop any monitor while a ScreenCast/RemoteDesktop session
  exists (re-checked before every step), with an explicit message; the profile's other
  settings still apply. DisplayLink screens go first, the primary one last.

## 3.1.0

- **Smooth fan curves**: the profile curve and the safety floor are now monotone
  cubics (no more polygons / cliff at 84→85 °C). Same maths in the desktop app,
  the web server and the browser editor.
- **Boost-dependent floor**: strict floor with CPU boost on (50 % at 85 °C),
  lower floor with boost off (about 25 % at 85 °C, 30 % at 86 °C). 85–89 °C is
  a progressive ramp; only 90 °C = 100 %.
- Web: editable **points table** under the profiles, **30-point cap**
  (UI, API and normalisation).
- Web: **GPU clock cap** slider (`nvidia-smi -lgc`, re-asserted every 30 s while
  the GPU is awake). The GPU power limit is locked by this laptop's firmware.

## 3.0.3

- **Profiles are now full presets, not just curves**: each profile also
  carries a CPU turbo %, saved and re-applied together with its curve.
  Selecting a profile re-applies its turbo % live regardless of fan mode;
  Save captures whatever's currently on the turbo slider into the selected
  profile.
- Raised the profile limit from 3 to **8**.
- New dedicated **Profiles** panel (tabs, +, Save, Delete) split out of the
  Fan Curve panel, which now holds only the graph. Layout is a 2x2 grid:
  Temperatures | Fan mode on top, Fan Curve | Profiles below.
- Profiles can be renamed: select one, then use the **Rename** button.

## 3.0.2

Patch: persistence, so the app remembers what you set instead of quietly
reverting to kernel defaults on every reboot.

- Fan mode and CPU turbo % are auto-saved on every change (no button to
  click) and re-applied automatically the next time fanctl starts, including
  after a reboot — the `hp` hwmon / `intel_pstate` settings fanctl controls
  are volatile and reset to their own defaults (Auto, full turbo boost) on
  every boot otherwise. Stored in `~/.config/fanctl/settings.json`.
- Fan curve profiles are similarly stored resiliently in
  `~/.config/fanctl/profiles.json`: every save keeps one rolling `.bak`
  backup, and the loader recognizes and migrates older on-disk shapes
  (including the short-lived two-curve CPU/GPU format from mid-development)
  instead of ever silently discarding a saved profile.
- Both `settings.json` and `profiles.json` live under `~/.config`, untouched
  by installing or upgrading the `.deb`, since packages never touch a user's
  home directory.
- Curve output smoothing, so the fan doesn't twitch on brief temperature
  spikes: the input temperature is a 3-second rolling average, the output
  percentage rises immediately but only drops over up to 5 seconds, and a
  flat +2% margin is added on top of whatever the curve computes (capped at
  100%). The emergency 90 °C stress override deliberately bypasses all of
  this and reacts instantly.

## 3.0.1

Patch: layout fixes.

- Fixed the window/section minimum-size handling so every fan-mode button,
  the curve graph, and the sensor list all stay visible instead of clipping
  when the window is resized down.
- Made the whole window genuinely responsive to resizing rather than
  assuming a single fixed size.

## 3.0 (V3)

- Added the **Fan Curve** section at the bottom of the window: a fully
  custom temperature → fan-speed curve, editable by dragging points on a
  graph (40–90 °C), driven live by whichever sensor reads hottest (CPU
  package, CPU max core, GPU, NVMe, board).
- Up to 3 saved curve profiles (tabs + a **+** button to add one), each
  editable independently; switching profiles or dragging a point applies
  live whenever Manual mode is selected — no separate Apply button.
- A hard floor curve the editor and evaluation logic both enforce — you can
  always raise a point, never drag it below the floor — and a fixed,
  non-editable anchor pinning 90 °C to 100%, so the curve is always a real
  safety ceiling rather than a suggestion.
- The coldest point on any curve is pinned to exactly 40 °C (vertical-drag
  only, non-deletable), so the curve always reaches the left edge of the
  graph with no undefined gap below it.
- Added the emergency **stress override**: if any sensor hits 90 °C while a
  fan reads 0 RPM (a real firmware EC bug in Auto mode that can leave the
  fans stalled for a minute or more after regaining control), fanctl forces
  Manual mode at 100% immediately, overriding whatever mode or curve was
  selected — the one case where the app overrides the user's own settings
  without asking.
- Confirmed by direct hardware testing that this laptop exposes exactly one
  PWM channel (`pwm1`) — no `pwm2`, no independent per-fan control — so
  there's a single shared curve rather than one per component.

## 2.0 (V2)

- Added **Manual** as a real entry in the Fan mode section, alongside the
  existing Maximum Effort / Auto toggle (this is what the Fan Curve section
  added in V3 actually drives).
- Added a new **Temperatures** section to the left of Fan mode, showing live
  CPU package/core, GPU, NVMe, and board temperatures plus both fan RPMs —
  read straight from the kernel `hwmon` interface, the same source `psensor`
  uses, so psensor doesn't need to be installed or running.

## 1.0 (V1)

- First GUI release, replacing the old CLI-only bash script. A single Fan
  mode control that could only toggle between `0` (Maximum Effort, fans
  locked at full blast) and `2` (Auto, firmware-controlled).
- Authenticate once via `pkexec` to a long-lived privileged helper process;
  every click after that applies instantly for the rest of the session with
  no further password prompts.
- CPU turbo control via a vertical slider (100% down to 0), where 0 fully
  disables Intel Turbo Boost (`no_turbo`) rather than just capping
  `max_perf_pct` to a low value.
- Packaged as an installable `.deb` (`build-deb.sh`) in addition to the
  source-install fallback (`install.sh`).
