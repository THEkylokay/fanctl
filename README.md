# fanctl

Simple CLI tool to control fan mode and CPU performance on HP Victus 16 (1000 series) via the Linux hwmon and intel_pstate interfaces.

---

## Installation

```bash
git clone https://github.com/THEkylokay/fanctl
cd fanctl
sudo bash install.sh
```

> Do not run with `source` or `. install.sh` — that would execute the script in your current shell and kill your terminal on any error. Always use `bash install.sh`.

---

## Usage

```
fanctl status          show current fan mode and CPU performance limit
fanctl -s              toggle fan mode (0 <-> 2)
fanctl 0|2             set fan mode directly: 0 = manual, 2 = firmware-controlled
fanctl turbo <1-100>   cap CPU max performance via intel_pstate (100 = no cap)
fanctl debug           dump raw intel_pstate values and CPU governor
```

### Examples

```bash
fanctl status       # check current state
fanctl -s           # quick toggle between manual and firmware mode
fanctl 0            # force manual fan control (fan stops responding to firmware)
fanctl 2            # hand fan control back to firmware

fanctl turbo 100    # full performance, no cap
fanctl turbo 75     # limit CPU to 75% max — reduces heat and power draw
fanctl turbo 50     # half power, good for silent work sessions

fanctl debug        # check intel_pstate status and governor
```

---

## How it works

**Fan control** — writes to `pwm*_enable` in the `hp` hwmon interface:
- `0` = manual mode (firmware stops adjusting the fan)
- `2` = firmware-controlled (default, fan responds to temperature)

**CPU turbo / performance cap** — writes to `intel_pstate/max_perf_pct`:
- limits the maximum frequency the CPU can reach
- useful for reducing heat on sustained workloads without touching the fan directly
- requires `intel_pstate` driver in `active` mode

---

## Why this exists

No simple Linux utility provided direct manual toggling of fan control mode on HP Victus 16 laptops. Most existing solutions rely on full `fancontrol` daemons or don't expose this low-level switch.

`fanctl` is a minimal workaround to directly control this missing functionality.

---

## Supported hardware

- HP Victus 16 (1000 series)
- Linux kernels exposing the `hp` hwmon interface (`pwm*_enable`)
- Intel CPUs with `intel_pstate` driver for turbo control

> Requires `sudo`. Behavior may vary depending on BIOS / EC firmware.
