#!/bin/sh
# Installe (ou retire avec --uninstall) le service hôte « fanctl-screen » pour l'utilisateur courant.
# Aucun droit root : unités systemd --user + un script dans ~/.local/share. Rien ne tourne tant que
# fanctl-web n'a pas demandé la vue des écrans (activation par socket).
set -eu
here=$(cd "$(dirname "$0")" && pwd)
units="$HOME/.config/systemd/user"
dest="$HOME/.local/share/fanctl-screen"

if [ "${1:-}" = "--uninstall" ]; then
    systemctl --user disable --now fanctl-screen.socket fanctl-screen.service 2>/dev/null || true
    rm -f "$units/fanctl-screen.socket" "$units/fanctl-screen.service"
    rm -rf "$dest"
    systemctl --user daemon-reload
    echo "fanctl-screen retiré."
    exit 0
fi

python3 -c 'import gi; gi.require_version("Gst", "1.0"); from gi.repository import Gst' 2>/dev/null ||
    { echo "Il faut python3-gi et gir1.2-gstreamer-1.0 (+ gstreamer1.0-pipewire, gstreamer1.0-plugins-good)." >&2; exit 1; }
gst-inspect-1.0 pipewiresrc >/dev/null 2>&1 || { echo "Plugin GStreamer pipewiresrc absent (paquet gstreamer1.0-pipewire)." >&2; exit 1; }

mkdir -p "$units" "$dest"
install -m 0755 "$here/fanctl_screen.py" "$dest/fanctl_screen.py"
install -m 0644 "$here/fanctl-screen.socket" "$here/fanctl-screen.service" "$units/"
systemctl --user daemon-reload
systemctl --user enable --now fanctl-screen.socket
echo "fanctl-screen installé : socket $XDG_RUNTIME_DIR/fanctl-screen.sock (le service démarre à la première utilisation)."
