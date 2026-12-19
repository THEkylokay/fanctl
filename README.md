# fanctl

A **GUI app** (with a CLI fallback) to control fan mode, run custom fan curves,
and cap or disable CPU turbo on HP Victus 16 (1000 series) laptops, via the
Linux `hp` hwmon and `intel_pstate` interfaces.

Start the app, authenticate once, then use:

- **Live sensors** — a column of temperatures (CPU package & hottest core, NVIDIA
  dGPU, NVMe, board) and fan RPMs, colour-coded (amber ≥60 °C, red ≥80 °C). Read
  straight from the kernel `hwmon` interface (the same source `psensor` uses), so
  psensor does **not** need to be installed or open. The dGPU is only queried when
  it's already awake, never waking a suspended GPU.
- **Fan mode** — three real hardware modes:
  - `0` **Maximum Effort** — fixed override, fans locked at full blast
  - `1` **Manual** — the Fan Curve panel takes over (see below)
  - `2` **Auto** — firmware-controlled (default; has a known bug on this
    hardware — see "Why a custom curve" below)
- **Fan Curve** — a fully custom temperature → fan-speed curve, editable by
  clicking/dragging points on a graph (40–90 °C), with up to **8 saved
  profiles**. It only drives the fan while **Manual** is selected (an ON/OFF
  badge on the panel shows this) — switching to Maximum Effort or Auto
  disengages it instantly, and every edit (drag, delete, switch profile)
  applies live, no extra button to click. Driven by whichever sensor is
  hottest right now (CPU, GPU, NVMe, board) — see "How it works" for why
  there's one curve rather than one per component.
- **Profiles are full presets, not just curves** — each one also remembers
  the CPU turbo % that goes with it, so e.g. "50% turbo + this curve" is one
  saved combo. Selecting a profile re-applies both its curve and its turbo %
  live; the turbo % applies regardless of fan mode (turbo isn't gated by
  Manual the way the curve is). A brand new profile has no turbo % attached
  until you hit Save.
- **CPU turbo** — a vertical slider from **100 % (top)** down to **0 (bottom)**,
  where **0 fully disables Intel Turbo Boost** (not just a low cap)
- **Fan mode and turbo are remembered** — whatever you last set is saved
  automatically (no button to click) and re-applied the next time fanctl
  starts, including after a reboot: the kernel driver settings fanctl
  controls are volatile and reset to their own defaults (Auto, full turbo)
  on every boot, so without this every reboot would quietly undo your choice.

---

## Install (the .deb)

```bash
./build-deb.sh                       # produces dist/fanctl_<version>_all.deb
sudo apt install ./dist/fanctl_*_all.deb
```

Then launch **fanctl** from your application menu, or run `fanctl` in a terminal.
`apt` pulls in the dependencies (`python3-tk`, `pkexec`) automatically.

### Or install from source (no package)

```bash
sudo bash install.sh
sudo apt install python3-tk        # if not already present
```

---

## How authentication works

Changing fan/CPU settings needs root. When the GUI starts it launches a small
privileged helper through **`pkexec`**, so you get **one** system password
prompt at launch. After that, every click is applied instantly for the rest of
the session — the app never sees or stores your password. The helper can only
write a fixed set of sysfs files (fan mode, the fan's PWM duty value,
`max_perf_pct`, `no_turbo`); nothing else.

**Safety net**: a fan curve only keeps being enforced as long as the GUI window
is open and its tick loop keeps re-evaluating temperature → duty. If the app
closes (or crashes) while Manual mode is engaged, the root helper hands control
back to Auto on its own, as its last act before exiting — the fan is never left
pinned at a stale duty cycle with nothing watching it.

**Stress override**: independent of the curve, if any sensor hits 90 °C while
a fan reads 0 RPM (Auto mode's own bug — see below), fanctl forces Manual mode
at 100 % right then, regardless of what mode or curve you had set. This is the
one case where the app overrides your own settings without asking.

---

## Web interface

Two tabs: **Système** (sensors, fans, sliders, power, profiles) and **Écrans** (screens, brightness, windows).

- **Fan mode**: *Max* = fans at full speed; *Manuel* = follow the selected profile's curve; *Auto* =
  firmware control (known bug: it can stay at 0 RPM for a while). *Débloquer* is for the known EC bug where the
  fans freeze and ignore every command (the same detection also runs in the background).
- **Turbo CPU**: 0 disables Turbo Boost; the driver never goes below the minimum performance %. **Fréq. CPU**
  caps the max frequency of all cores (E-cores never exceed their own maximum anyway); full right = no cap; the
  lowest of Turbo and CPU cap applies. **Fréq. GPU** caps the GPU clock (less heat, fewer FPS); the GPU power
  limit itself is locked by this laptop's firmware.
- **Energy mode**: *Performance* is never offered. Switching profile applies the mode saved with it.
- **System**: *Veille bloquée* prevents any sleep until re-allowed; *Verrou auto off* means no Ubuntu password
  after 15 min idle (re-enable it when you leave); *Déverrouiller* asks the **fanctl** password.
- **Profiles**: *Enregistrer* attaches to the profile the curve AND the current state of everything else (turbo,
  CPU/GPU caps, energy, sleep, auto-lock, brightness of each screen, enabled screens, night mode); selecting the
  profile re-applies them. ✕ detaches one setting. The dotted line is the safety floor: with Turbo on it is strict,
  with Turbo off it is lowered; 85-89°C ramp up progressively, only 90°C = 100 %.
- **Screens**: click a screen to switch it on/off (at least one stays on), then *Appliquer*; an orange outline =
  pending change. After a reboot everything returns to your usual layout. Brightness is applied when the slider
  is released; settings are remembered per screen (even unplugged then plugged on another port). *Voile* = the
  screen has no reachable hardware control (DisplayLink, no DDC/CI), so the picture is dimmed by the desktop (min 10 %).
  *Mode nuit* turns off external screens, keeps the laptop one at minimum brightness and switches to a profile
  named "night mode"; *Mode jour* restores the previous screens, brightness and profile.
- **Windows**: one rule per application, with the target screen chosen by its EDID identity (not Mutter's monitor
  number, which changes every boot). X/Y are relative to that screen. *Suivi* updates the rule when you move the
  window; 📥 takes the window's current position; ▶ applies it now. A rule whose screen is unplugged is left alone.
  Requires the `fanctl-windows` GNOME Shell extension (log out / in once after installing; it replaces Deja Window).
- **Clean shutdown** (*⏻ Arrêt propre*): meant for the phone. It stops OBS gracefully (every recording, stream,
  replay buffer and virtual camera is stopped through obs-websocket and OBS waits for the file to be finalized,
  up to 10 min), closes Chrome and Brave (SIGTERM, SIGKILL after 10 s) at the same time, shows a 10 s cancellable
  countdown, then powers the PC off (logind). *Éteindre le…* schedules ONE shutdown, at most 5 days ahead (no
  recurrence); an event missed by more than 5 min (server down) is dropped. If OBS runs but its websocket cannot
  be reached nothing is closed and a *Éteindre quand même* button offers to force it. Setup: in OBS enable
  *Outils → Réglages du serveur WebSocket* (port 4455, with a password), put `OBS_WS_PASSWORD=…` in `web/.env`,
  then `docker compose up -d`. The container needs `pid: host` (already in the compose file) to see and signal host
  processes; if a firewall blocks docker → host, allow it with `sudo ufw allow from 172.16.0.0/12 to any port 4455`.
  `FANCTL_SHUTDOWN_DRY_RUN=1` closes the apps but never powers off (for testing). Apps are listed in
  `web/backend/fanctl_web/shutdown.py` (`DEFAULT_APPS`: `obs` = graceful, the others = kill).

## Fan Curve profiles

Up to 20 profiles (shown as a dropdown when the tabs no longer fit), saved to `~/.config/fanctl/profiles.json`. There is no
default profile — create the first one yourself with the **+** button in the
**Profiles** panel; select a profile and use the **Rename** button to rename
it. Editing a
curve (drag a point, double-click to remove one) always works, in any fan
mode; it only *applies to the fan* while **Manual** is selected. A separate
**Save** button persists your edits to disk for next time — editing and
saving are independent, so you can tweak and preview live without
committing yet.

Each profile is a full preset, not just a curve — **Save** also captures
whatever CPU turbo % is currently on the slider into that profile. Selecting
a profile later re-applies both together: its curve (once Manual is
selected) and its turbo % (applied immediately, regardless of fan mode). A
profile with no turbo % attached yet (new, never saved) leaves turbo alone
when selected.

**90 °C always means 100 %.** That anchor point is fixed and cannot be edited
or removed — it's a hard ceiling, not a suggestion. The coldest point on the
curve is likewise pinned to exactly 40 °C (it can be dragged up/down but never
sideways, and can't be deleted), so the curve always reaches the left edge of
the graph — no gap, no undefined region below your first point.

**There's also a minimum curve you can't drag below** — you can always raise
points higher, never lower. It is a *smooth* curve (monotone cubic through the
anchors below, no straight segments, no cliff) and it depends on the CPU boost:

| Temp (°C) | 40 | 62 | 70 | 80 | 83 | 84 | 85 | 86 | 87 | 88 | 89 | 90 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Min %, boost ON | 0 | 0 | 14 | 20 | 32 | 40 | 50 | 58 | 67 | 77 | 88 | 100 |
| Min %, boost OFF | 0 | 0 | 10 | 16 | 20 | 22 | 25 | 30 | 37 | 48 | 70 | 100 |

(Anchors: ON = 40/0 62/0 70/14 80/20 83/32 85/50 87/67 89/88 90/100;
OFF = 40/0 62/0 70/10 80/16 84/22 86/30 88/48 89/70 90/100. Only 90 °C is
100 % in both. The user's curve between its own points is smooth too, and the
same maths runs in the desktop app, the web server and the browser editor.)

A curve has **at most 30 points** (the pinned 90 °C one included). In the web
app the points are also listed in an editable table (#, temperature, fan %)
under the profiles, in sync with the graph.

A brand new profile starts exactly on the strict (boost ON) floor. It's
enforced both in the editor (a point can't be dragged below it) and in the
evaluation logic itself, so even a hand-edited `profiles.json` can't bypass it.

**Stored resiliently**: profiles (and the remembered fan mode/turbo settings)
are kept in `~/.config/fanctl/` — untouched by installing or upgrading the
`.deb`, since packages never touch your home directory. Every save also keeps
one rolling backup, and a fanctl update that ever changes how this data is
stored will migrate old files forward rather than silently discarding them.

### Smoothing

The curve doesn't react to a single instantaneous temperature reading — it
would otherwise blast the fan for a split second on every brief spike and
then snap straight back down the instant it passed. Instead:

- the input temperature is a **3-second rolling average**, so a spike that
  doesn't stick around fades out gradually instead of vanishing instantly
- the output percentage **rises immediately** but **only drops over up to
  5 seconds**, so a cooling trend eases the fan down instead of cutting it
- a flat **+2 %** margin is added on top of whatever the curve computes, as a
  small extra cushion (capped at 100 %)

The emergency stress override (90 °C + a stalled fan) deliberately bypasses
all of this — it reacts to the raw instantaneous reading with no delay and no
margin, straight to 100 %.

### Why a custom curve

On this hardware, Auto mode (`2`) has a real, reproducible bug: after
(re)gaining control — at boot, or right after switching back from another fan
mode — the firmware can leave both fans at 0 RPM for a minute or more even
while the CPU climbs into the 70–90 °C range, before it "wakes up" on its own.
A custom curve run by fanctl itself avoids this entirely, since it's the one
deciding fan speed continuously rather than waiting on the firmware's own
(buggy) judgment.

---

## CLI

The GUI is the main interface, but these commands still work for scripting:

```
fanctl                 launch the GUI (default)
fanctl status          show current fan mode and turbo state
fanctl 0 | 2           set fan mode (0 = Maximum Effort, 2 = Auto)
fanctl -s              toggle fan mode (0 <-> 2)
fanctl turbo <0-100>   cap CPU max performance (0 = disable turbo)
fanctl turbo on|off    turbo fully on (100%) / disabled
fanctl debug           dump raw intel_pstate values
```

Fan curves are GUI-only — Manual mode needs the live tick loop to mean
anything, so there's no `fanctl curve` one-shot command.

---

## How it works

**Fan mode** — writes to `pwm*_enable` in the `hp` hwmon interface:
- `0` = fixed override (Maximum Effort) — firmware stops adjusting the fan, it
  runs at a constant high speed
- `1` = manual duty cycle — the sibling `pwm*` file (0–255) becomes a real,
  continuous speed knob; confirmed by direct hardware testing (writing ~50%
  holds a real, proportional RPM, not just on/off)
- `2` = firmware-controlled (default)

This hardware exposes exactly **one** PWM channel (`pwm1`) — confirmed
directly: there is no `pwm2`, no per-fan control file of any kind, even
though there are two physical fans (`fan1_input`/`fan2_input`, both read-only
tachometers). Both fans are always driven by the same duty cycle. This is why
there's a single fan curve rather than one per component — two curves could
never actually behave independently on this machine, since there's only one
output for them to share.

**CPU turbo** — two `intel_pstate` files:
- `max_perf_pct` caps the maximum performance (1–100). The driver won't go
  **below `min_perf_pct`** — that's the ~16 % floor you can't cross by lowering
  the percentage; it's a driver limit, not an app one.
- `no_turbo` is the real on/off switch (`0` = on, `1` = off). Setting the slider
  to **0** writes `no_turbo=1` to turn turbo off completely; moving it back up
  re-enables turbo and applies the cap.

Requires the `intel_pstate` driver in `active` mode.

---

## Supported hardware

- HP Victus 16 (1000 series)
- Linux kernels exposing the `hp` hwmon interface (`pwm*_enable`, `pwm*`)
- Intel CPUs with the `intel_pstate` driver for turbo control

> Behavior may vary depending on BIOS / EC firmware.
