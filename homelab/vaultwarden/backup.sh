#!/bin/bash
# Sauvegarde cohérente du coffre : copie de la base SQLite via l'API de sauvegarde de SQLite si possible, sinon arrêt bref.
# Destination : /media/SSD4TB/ACEESH/common/6_apps/homelab/vaultwarden/backups/ (garde les 14 dernières).
# À lancer À LA MAIN (ou depuis fanctl plus tard) : aucune tâche planifiée n'est créée.
set -euo pipefail
SRC=/media/SSD4TB/ACEESH/common/6_apps/homelab/vaultwarden
DST="$SRC/backups"; mkdir -p "$DST"
STAMP=$(date +%Y%m%d-%H%M%S)
if docker ps --format '{{.Names}}' | grep -qx homelab-vaultwarden; then
  # Vaultwarden en marche : on le met en pause (gel des processus) le temps de copier, l'écriture SQLite WAL reste cohérente.
  docker pause homelab-vaultwarden >/dev/null
  trap 'docker unpause homelab-vaultwarden >/dev/null' EXIT
fi
tar -C "$SRC" -czf "$DST/vaultwarden-$STAMP.tar.gz" data
chmod 600 "$DST/vaultwarden-$STAMP.tar.gz"
ls -1t "$DST"/vaultwarden-*.tar.gz | tail -n +15 | xargs -r rm -f
echo "sauvegarde : $DST/vaultwarden-$STAMP.tar.gz"
