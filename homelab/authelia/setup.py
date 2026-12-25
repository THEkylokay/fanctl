#!/usr/bin/python3 -I
"""Prépare la configuration d'Authelia (SSO + MFA) dans /media/SSD4TB/ACEESH/common/6_apps/homelab/authelia/config.

Idempotent : ne régénère JAMAIS un secret existant. Génère localement trois secrets aléatoires (jwt, session, chiffrement de la base) —
ce sont des secrets de service, pas un mot de passe d'utilisateur — dans config/secrets/ (mode 600, hors de git). N'écrit AUCUN
utilisateur : le compte (mot de passe + MFA) est créé par toi avec ./add-user.sh.
"""
import os
import secrets
import sys
from pathlib import Path

HL = Path(os.environ.get("HOMELAB_DIR", "/media/SSD4TB/ACEESH/common/6_apps/homelab")) / "authelia"
DOMAIN = os.environ.get("HOMELAB_SSO_DOMAIN", "lab.aceesh")   # domaine du COOKIE : doit contenir un point (« aceesh » seul = TLD, rejeté par Chrome)
PLACEHOLDER_HASH = "$argon2id$v=19$m=65536,t=3,p=4$wIE8NkPHccVxF1TuqpkpLQ$N/xwbvSeolhBUuqGg4uAKyh9YAUiv5Y/FRU+36CZdes"
CONF, DATA, SECRETS = HL / "config", HL / "data", HL / "config" / "secrets"


def secret(name: str) -> None:
    f = SECRETS / name
    if not f.exists():
        f.write_text(secrets.token_urlsafe(48))
        f.chmod(0o600)


def main() -> int:
    for d in (CONF, DATA, SECRETS):
        d.mkdir(parents=True, exist_ok=True)
    SECRETS.chmod(0o700)
    for n in ("jwt", "session", "storage"):
        secret(n)
    cfg = CONF / "configuration.yml"
    cfg.write_text(f"""# GÉNÉRÉ par homelab/authelia/setup.py — les secrets sont lus depuis des fichiers (config/secrets/, jamais dans ce fichier).
theme: dark
server:
  address: tcp://0.0.0.0:9091/
log:
  level: info
identity_validation:
  reset_password:
    jwt_secret: {{{{ secret "/config/secrets/jwt" }}}}
authentication_backend:
  file:
    path: /config/users_database.yml
    password:
      algorithm: argon2
access_control:
  default_policy: two_factor          # tout ce qui est derrière le SSO exige mot de passe + 2e facteur (TOTP ou clé d'accès)
session:
  secret: {{{{ secret "/config/secrets/session" }}}}
  cookies:
    - domain: {DOMAIN}
      authelia_url: https://auth.{DOMAIN}
      default_redirection_url: https://fanctl.{DOMAIN}
      expiration: 12h
      inactivity: 2h
storage:
  encryption_key: {{{{ secret "/config/secrets/storage" }}}}
  local:
    path: /data/db.sqlite3
notifier:
  disable_startup_check: true
  filesystem:
    filename: /data/notification.txt  # codes à usage unique (inscription du TOTP) : lus dans ce fichier, pas d'e-mail
ntp:
  disable_startup_check: true         # pas de requête NTP au démarrage (le PC est synchronisé par systemd-timesyncd)
webauthn:
  display_name: Homelab
regulation:
  max_retries: 4
  find_time: 5m
  ban_time: 15m
""")
    cfg.chmod(0o600)
    users = CONF / "users_database.yml"
    if not users.exists():
        # Authelia refuse de démarrer sans aucun utilisateur : on met un compte DÉSACTIVÉ (mot de passe aléatoire jeté) qui ne
        # permet aucune connexion ; add-user.sh le remplace par TON compte.
        users.write_text("# Utilisateurs Authelia — créés par add-user.sh (jamais à la main, jamais dans git).\nusers:\n  _placeholder:\n"
                         "    disabled: true\n    displayname: inactif\n    password: \"%s\"\n    email: none@lab.aceesh\n" % PLACEHOLDER_HASH)
        users.chmod(0o600)
    print("Authelia prêt :", cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
