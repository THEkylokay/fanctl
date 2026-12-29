#!/bin/bash
# Nested headless GNOME Shell test of the fanctl-windows extension (isolated config: your real windows.json is
# never touched). A GTK4 client opens at 900x700 and maximizes ITSELF 2.5 s later, like Electron / Chromium /
# Qt apps restoring their own state after the first frame. The rule says 500x400, not maximized.
#   tests/nested-shell/late-maximize.sh [extension-dir]     (default: the repo copy)
# PASS = the client log ends with "size 500x400 maximized=False"; with the pre-2026-12-29 extension it stays maximized.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
EXT="${1:-$HERE/../../share/gnome-shell/extensions/fanctl-windows@kylokay.local}"
T="$(mktemp -d)"; chmod 700 "$T"
mkdir -p "$T/data/gnome-shell/extensions" "$T/config/fanctl" "$T/run"
cp -r "$EXT" "$T/data/gnome-shell/extensions/fanctl-windows@kylokay.local"
cat > "$T/config/fanctl/windows.json" <<'JSON'
{"version":1,"options":{"enabled":true,"auto_create":false,"reapply_on_layout":true,"deja_imported":true},
 "rules":{"late.max.test":{"id":"late.max.test","enabled":true,"auto":true,"screen":"MetaVendor|MetaVirtualMonitor|0x00","x":100,"y":120,"w":500,"h":400,"maximized":false,"workspace":0}}}
JSON
cat > "$T/session.sh" <<EOS
#!/bin/bash
export GSETTINGS_BACKEND=keyfile
gsettings set org.gnome.shell enabled-extensions "['fanctl-windows@kylokay.local']"
gsettings set org.gnome.shell disable-user-extensions false
(sleep 7; GDK_BACKEND=wayland python3 "$HERE/late-maximize-client.py" > "$T/client.log" 2>&1) &
timeout 22 gnome-shell --headless --wayland --no-x11 --virtual-monitor 1920x1080 > "$T/shell.log" 2>&1
EOS
chmod +x "$T/session.sh"
(cd "$T" && env -u WAYLAND_DISPLAY -u DISPLAY XDG_DATA_HOME="$T/data" XDG_CONFIG_HOME="$T/config" XDG_CACHE_HOME="$T/cache" \
   XDG_RUNTIME_DIR="$T/run" dbus-run-session -- "$T/session.sh" >/dev/null 2>&1) || true
grep -v -e Vulkan -e '^$' "$T/client.log"
tail -1 "$T/client.log" | grep -q "500x400 maximized=False" && echo PASS || { echo FAIL; exit 1; }
rm -rf "$T"
