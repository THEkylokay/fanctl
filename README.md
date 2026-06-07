# fanctl

Simple CLI tool to control fan mode on HP Victus 16 (1000 series) via the Linux hwmon interface.

It toggles `pwm*_enable` between mode `0` (manual) and `2` (firmware-controlled).

---

## Installation

```bash
git clone https://github.com/THEkylokay/fanctl
cd fanctl
sudo bash install.sh
```

---

## Usage

```bash
fanctl status   # show current mode (0 or 2)
fanctl -s       # toggle mode (0 ↔ 2)
fanctl 0        # force mode 0
fanctl 2        # force mode 2

fanctl turbo 100     # max CPU performance (turbo fully enabled)
fanctl turbo 75      # limit CPU performance to 75%, can put any value between 1-100
```

---

## Why this exists

No simple Linux utility provided direct manual toggling of fan control mode on HP Victus 16 laptops. Most existing solutions rely on full `fancontrol` daemons or don't expose this low-level switch.

`fanctl` is a minimal workaround to directly control this missing functionality.

---

## Supported hardware

- HP Victus 16 (1000 series)
- Linux kernels exposing the `hp` hwmon interface (`pwm*_enable`)

> ⚠️ Requires `sudo`. Behavior may vary depending on BIOS / EC firmware.
