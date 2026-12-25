#!/bin/bash
# Régénère le Caddyfile + le Corefile depuis le catalogue (~/.config/fanctl-apps/catalogue.json) et recharge le proxy s'il tourne.
# À relancer après tout changement du catalogue (nouvelle appli, SSO activé…). N'écrit que dans $HOMELAB_PROXY_DIR.
set -euo pipefail
cd "$(dirname "$0")"
DIR="${HOMELAB_PROXY_DIR:-/media/SSD4TB/ACEESH/common/6_apps/homelab/proxy}"
HL="$(dirname "$DIR")"
mkdir -p "$DIR/data"
python3 -I gen_config.py --out "$DIR" --lan-ip "${HOMELAB_LAN_IP:-192.168.1.20}" --users-file "$HL/authelia/config/users_database.yml" "$@"
if docker ps --format '{{.Names}}' | grep -qx homelab-caddy; then
  docker restart homelab-caddy homelab-dns >/dev/null && echo "proxy rechargé"
fi
