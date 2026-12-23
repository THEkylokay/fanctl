#!/bin/sh
# Installe (ou retire avec --uninstall) le service hôte « fanctl-apps » pour l'utilisateur courant.
# Aucun droit root : unités systemd --user + un script dans ~/.local/share. Rien ne tourne tant que
# fanctl-web n'a pas demandé la liste des applications (activation par socket).
# Si le service a planté : systemctl --user reset-failed fanctl-apps.service
# Mise à jour : l'arrêter d'abord (systemctl --user stop fanctl-apps.service), puis relancer ce script.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
units="$HOME/.config/systemd/user"
dest="$HOME/.local/share/fanctl-apps"
conf="$HOME/.config/fanctl-apps"

if [ "${1:-}" = "--uninstall" ]; then
    systemctl --user disable --now fanctl-apps.socket fanctl-apps.service 2>/dev/null || true
    rm -f "$units/fanctl-apps.socket" "$units/fanctl-apps.service"
    rm -rf "$dest"
    systemctl --user daemon-reload
    echo "fanctl-apps retiré (le catalogue $conf est conservé)."
    exit 0
fi

command -v docker >/dev/null 2>&1 || { echo "docker introuvable." >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "le plugin « docker compose » est requis." >&2; exit 1; }
id -nG | tr ' ' '\n' | grep -qx docker || { echo "l'utilisateur doit être dans le groupe docker." >&2; exit 1; }

mkdir -p "$units" "$dest" "$conf"
install -m 0755 "$here/fanctl_apps.py" "$dest/fanctl_apps.py"
install -m 0644 "$here/fanctl-apps.socket" "$here/fanctl-apps.service" "$units/"
# Le catalogue est la LISTE BLANCHE : on ne l'écrase jamais ; au premier coup on pose l'exemple.
[ -e "$conf/catalogue.json" ] || install -m 0644 "$here/catalogue.example.json" "$conf/catalogue.json"
systemctl --user daemon-reload
systemctl --user enable --now fanctl-apps.socket
echo "fanctl-apps installé : socket $XDG_RUNTIME_DIR/fanctl-apps.sock, catalogue $conf/catalogue.json."
