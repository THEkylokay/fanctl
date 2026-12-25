#!/bin/bash
# Ferme les inscriptions de Vaultwarden (à lancer UNE fois, après avoir créé ton compte), puis recrée le conteneur s'il tourne.
set -euo pipefail
cd "$(dirname "$0")"
printf 'VW_SIGNUPS_ALLOWED=false\n' > .env
echo "inscriptions fermées (.env)"
if docker ps --format '{{.Names}}' | grep -qx homelab-vaultwarden; then docker compose up -d && echo "Vaultwarden recréé avec les inscriptions fermées"; fi
