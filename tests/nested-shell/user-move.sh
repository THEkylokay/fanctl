#!/bin/bash
# Nested headless GNOME Shell: a fake USER (Mutter RemoteDesktop) moves the test window with the keyboard (Alt+F7, arrows) while the window is still in its grace period. The extension must leave it there and LEARN the new place
# (rule x,y become ~300,~270); the old behaviour put it back at (100,120) and kept that.
#   tests/nested-shell/user-move.sh [extension-dir]       PASS = the rule moved to the dragged position
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
EXT="${1:-$HERE/../../share/gnome-shell/extensions/fanctl-windows@kylokay.local}"
MODE="${MODE:-kbmove}"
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
(sleep 7; NOMAX=\${NOMAX-1} GDK_BACKEND=wayland python3 "$HERE/late-maximize-client.py" > "$T/client.log" 2>&1) &
(sleep 8.6; python3 "$HERE/inject.py" $MODE 0 > "$T/inject.log" 2>&1) &
timeout 24 gnome-shell --headless --wayland --no-x11 --virtual-monitor 1920x1080 > "$T/shell.log" 2>&1
EOS
chmod +x "$T/session.sh"
(cd "$T" && env -u WAYLAND_DISPLAY -u DISPLAY XDG_DATA_HOME="$T/data" XDG_CONFIG_HOME="$T/config" XDG_CACHE_HOME="$T/cache" \
   XDG_RUNTIME_DIR="$T/run" dbus-run-session -- "$T/session.sh" >/dev/null 2>&1) || true
cat "$T/inject.log"; grep -v -e Vulkan -e '^$' "$T/client.log" || true
R=$(python3 -c "import json;r=json.load(open('$T/config/fanctl/windows.json'))['rules']['late.max.test'];print(r['x'],r['y'],r['w'],r['h'],r['maximized'])")
echo "rule now: x y w h maximized = $R"
set -- $R
if [ "$MODE" = drag ] || [ "$MODE" = kbmove ]; then [ "$1" -gt 200 ] && echo PASS || { echo FAIL; exit 1; }; fi
rm -rf "$T"
