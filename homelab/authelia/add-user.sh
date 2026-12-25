#!/bin/bash
# Crée (ou remplace) TON utilisateur Authelia. À lancer TOI-MÊME dans un terminal : le mot de passe est demandé ici,
# il n'est ni affiché, ni stocké en clair, ni passé en argument (seul son empreinte argon2 va dans users_database.yml).
#   ./add-user.sh [identifiant]        (par défaut : arthur)
# Ensuite : active le SSO sur les noms (régénère le proxy), puis enregistre ton 2e facteur sur https://auth.lab.internal.
set -euo pipefail
cd "$(dirname "$0")"
USER_ID="${1:-arthur}"
[[ "$USER_ID" =~ ^[a-z0-9_.-]{2,32}$ ]] || { echo "identifiant invalide"; exit 1; }
CONF=/media/SSD4TB/ACEESH/common/6_apps/homelab/authelia/config
python3 -I setup.py >/dev/null
read -r -s -p "Mot de passe pour $USER_ID : " P1; echo
read -r -s -p "Confirme le mot de passe     : " P2; echo
[ "$P1" = "$P2" ] && [ ${#P1} -ge 12 ] || { echo "les deux saisies diffèrent, ou moins de 12 caractères"; exit 1; }
HASH=$(printf '%s' "$P1" | docker run --rm -i authelia/authelia:latest sh -c 'read -r pw; authelia crypto hash generate argon2 --password "$pw"' | sed -n 's/^Digest: //p')
unset P1 P2
[ -n "$HASH" ] || { echo "échec du calcul de l'empreinte"; exit 1; }
cat > "$CONF/users_database.yml" <<YAML
users:
  $USER_ID:
    disabled: false
    displayname: "$USER_ID"
    password: "$HASH"
    email: $USER_ID@lab.internal
    groups: [admins]
YAML
chmod 600 "$CONF/users_database.yml"
echo "utilisateur $USER_ID créé."
../proxy/apply.sh --sso on
echo
echo "Suite : démarre « Authelia » dans fanctl, ouvre https://auth.lab.internal, connecte-toi, puis « Ajouter une méthode » (TOTP ou clé d'accès)."
echo "Le code de confirmation d'enregistrement s'affiche dans : /media/SSD4TB/ACEESH/common/6_apps/homelab/authelia/data/notification.txt"
