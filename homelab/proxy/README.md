# Proxy HTTPS + DNS du homelab (Caddy + CoreDNS) — en service

Un seul projet compose (`homelab-proxy`), piloté depuis fanctl (appli **« Proxy & DNS »** du catalogue), configuré **par le catalogue
des applis** (`~/.config/fanctl-apps/catalogue.json`, voir `web/apps-helper/`) : une source de vérité, `apply.sh` génère les deux fichiers.

| | |
|---|---|
| Caddy | `192.168.1.20:80/443` + le port « secours » de chaque appli (`http://192.168.1.20:8189`…), CA privée (`tls internal`), redirection HTTP→HTTPS, page « 💤 appli arrêtée » (503) |
| CoreDNS | `192.168.1.20:53` **et** `127.0.0.1:53` (jamais `0.0.0.0` : systemd-resolved tient 127.0.0.53/54, libvirt 192.168.122.1). `*.aceesh` (donc aussi `*.lab.aceesh`) → `192.168.1.20` (joker : une nouvelle appli n'a pas besoin de ligne DNS) ; tout le reste est relayé à la box (`192.168.1.1`) puis `1.1.1.1`, `9.9.9.9`, avec cache |
| Droits | `cap_drop: ALL` + `NET_BIND_SERVICE` (ports < 1024 : **aucun sudo**, aucun sysctl), `read_only`, `no-new-privileges`, utilisateur 1000, 128 Mo / 64 Mo ; pas de `docker.sock` ; seuls volumes : sa config et sa CA |
| Données | `/media/SSD4TB/ACEESH/common/6_apps/homelab/proxy/` : `Caddyfile`, `Corefile` (générés) et `data/` = **la CA privée, clé racine incluse — jamais dans git** |

```bash
homelab/proxy/apply.sh            # régénère Caddyfile + Corefile depuis le catalogue ; recharge (restart) le proxy s'il tourne
homelab/proxy/apply.sh --sso off  # ou --sso on ; par défaut « auto » : actif dès qu'un utilisateur Authelia existe
docker compose up -d              # (ou l'interrupteur de fanctl)
python3 -I homelab/proxy/test_gen_config.py
```

Champs du catalogue lus par `gen_config.py` : `host` (nom DNS, défaut = `id`), `upstream` (sinon déduit de `health.url`), `port` (secours
IP:port), `ip_scheme` (`http`/`https`), `ip_fallback` (`false` = pas de secours), `auth: "sso"` (derrière Authelia quand le SSO est actif).
Pas d'`upstream` loopback (`127.0.0.1:<port>`) = pas de site (ex. WireGuard) ; un `upstream` hors loopback est ignoré.

## SSO (Authelia)
Domaine du cookie : `lab.aceesh` (Chrome rejette `Domain=aceesh`, un TLD seul — vérifié). Quand le SSO est actif, `x.aceesh` d'une appli `auth: "sso"` redirige vers `x.lab.aceesh` (forward_auth) ; le portail est `auth.lab.aceesh` (`auth.aceesh` y redirige, champ `auth: "portal"`) ; `fanctl.lab.aceesh` redirige vers `fanctl.aceesh` (exigé par Authelia pour `default_redirection_url`). Option `--sso-domain`.
Pour les noms d'une appli `auth: "sso"` : `forward_auth 127.0.0.1:9091` avant le `reverse_proxy`. Le **secours IP:port** ne passe pas par le SSO
(un cookie est lié à `lab.aceesh`). Fanctl, Vaultwarden et le portail Authelia n'ont jamais de SSO devant. Si Authelia est arrêtée,
les noms protégés répondent « appli arrêtée » (échec fermé) : on la démarre dans fanctl.

## Téléphone
`http://192.168.1.20/ca.crt` sert le certificat **racine** public (un seul fichier exposé, la clé n'est pas atteignable). Mode d'emploi complet :
[`docs/homelab-telephone.md`](../../docs/homelab-telephone.md).

## Vérifié (2026-12-25, sur cette machine)
- `dig @192.168.1.20` et `@127.0.0.1` : `vault.aceesh → 192.168.1.20`, `example.com` relayé ; AAAA d'un nom du homelab : vide (pas d'erreur).
- `ss -ltn` : 53/80/443 et les ports « secours » liés à `192.168.1.20` seulement.
- `curl --cacert <racine> --resolve …` : tous les noms en HTTPS valide ; appli arrêtée → 503 + page ; secours IP:port ; `Host`/cookie SSO testés avec un
  utilisateur jetable (redirection vers `auth.lab.aceesh` sans cookie, 200 avec le cookie, 401 si mauvais mot de passe).
- Pas vu à l'écran : le téléphone réel (réglage DNS/CA) ; le navigateur de l'assistant refuse une CA privée.

## Limites
- L'adresse LAN est écrite dans la config (`--lan-ip`, défaut `192.168.1.20`) : si la box la change, relancer `apply.sh` avec la nouvelle (ou la réserver au PC dans la box).
- Si un port « secours » est déjà pris par un autre processus (ex. une appli encore publiée sur `0.0.0.0:<port>`), Caddy ne démarre pas : repli de l'appli sur `127.0.0.1` d'abord.
- Les noms ne se résolvent que pour un appareil dont le DNS est `192.168.1.20` (étape 1 de `docs/homelab-telephone.md`). Le PC lui-même passe par systemd-resolved : y utiliser les adresses de secours.
