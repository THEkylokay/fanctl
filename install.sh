#!/bin/bash
# Install fanctl straight from this source tree (no .deb).
# For a real package instead, run ./build-deb.sh and install the .deb.
#
#   sudo bash install.sh
#
# Do NOT run with 'source' — an 'exit' would kill your shell.

if [[ "${BASH_SOURCE[0]}" != "${0}" ]]; then
    echo "Error: do not source this script. Run: sudo bash install.sh"
    return 1
fi

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "$EUID" -ne 0 ]; then
    echo "Run with sudo: sudo bash install.sh"
    exit 1
fi

echo "Installing fanctl..."

install -d /usr/lib/fanctl
install -m 0644 "$SCRIPT_DIR/app/core.py"    /usr/lib/fanctl/core.py
install -m 0644 "$SCRIPT_DIR/app/curves.py"   /usr/lib/fanctl/curves.py
install -m 0644 "$SCRIPT_DIR/app/sensors.py"  /usr/lib/fanctl/sensors.py
install -m 0644 "$SCRIPT_DIR/app/settings.py" /usr/lib/fanctl/settings.py
install -m 0644 "$SCRIPT_DIR/app/helper.py"  /usr/lib/fanctl/helper.py
install -m 0644 "$SCRIPT_DIR/app/gui.py"    /usr/lib/fanctl/gui.py
install -m 0644 "$SCRIPT_DIR/app/cli.py"    /usr/lib/fanctl/cli.py
install -m 0644 "$SCRIPT_DIR/app/display.py"        /usr/lib/fanctl/display.py
install -m 0644 "$SCRIPT_DIR/app/screens_window.py" /usr/lib/fanctl/screens_window.py
install -m 0644 "$SCRIPT_DIR/app/windows.py"        /usr/lib/fanctl/windows.py
# GNOME Shell extension for the per-screen software veil (screens behind DisplayLink have no DDC/CI).
# GNOME on Wayland only discovers new extensions at login: log out and in once, then fanctl enables it.
install -d /usr/share/gnome-shell/extensions/fanctl-dim@kylokay.local
install -m 0644 "$SCRIPT_DIR"/share/gnome-shell/extensions/fanctl-dim@kylokay.local/*.js* /usr/share/gnome-shell/extensions/fanctl-dim@kylokay.local/
# GNOME Shell extension that puts windows back on the right screen (identified by EDID, not by Mutter's
# per-boot monitor number). Replaces "Deja Window"; rules are edited from fanctl (Screens tab).
install -d /usr/share/gnome-shell/extensions/fanctl-windows@kylokay.local
install -m 0644 "$SCRIPT_DIR"/share/gnome-shell/extensions/fanctl-windows@kylokay.local/*.js* /usr/share/gnome-shell/extensions/fanctl-windows@kylokay.local/

# /usr/bin, not /usr/local/bin: the .deb installs here too, and /usr/local/bin
# comes first on PATH — an old copy left there once shadowed a newer install
# for real (see project memory), so both install paths now agree.
install -m 0755 "$SCRIPT_DIR/bin/fanctl" /usr/bin/fanctl

install -d /usr/share/applications /usr/share/icons/hicolor/scalable/apps
install -m 0644 "$SCRIPT_DIR/share/fanctl.desktop" /usr/share/applications/fanctl.desktop
install -m 0644 "$SCRIPT_DIR/share/fanctl.svg"     /usr/share/icons/hicolor/scalable/apps/fanctl.svg

command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q /usr/share/applications || true

echo "Installed ✔️  — launch 'fanctl' or find it in your app menu."
echo "Note: needs python3-tk and pkexec (sudo apt install python3-tk)."
