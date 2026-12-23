# Proxy HTTPS + DNS — preuve de concept (ports hauts, loopback)

Caddy (HTTPS, CA privée `tls internal`, page « app arrêtée ») + CoreDNS (zone des noms internes), **générés depuis le
catalogue des applis** (`~/.config/fanctl-apps/catalogue.json`, voir `web/apps-helper/`). Ici sur
`127.0.0.1:18443` (HTTPS) et `127.0.0.1:15353` (DNS) avec le domaine `lab.localhost` ; **rien n'est lié aux ports
53/80/443**. En production : domaine `lab.internal`, ports 80/443/53 et adresse du PC sur le VPN (phase 2, après accord).

```bash
export HOMELAB_PROXY_DIR=/media/SSD4TB/ACEESH/common/6_apps/homelab/proxy      # Caddyfile, Corefile et data/ (CA privée : jamais dans git)
mkdir -p "$HOMELAB_PROXY_DIR/data"
python3 -I gen_config.py --domain lab.localhost --out "$HOMELAB_PROXY_DIR" --http-port 18080 --https-port 18443 --dns-port 15353
docker compose up -d            # arrêter : docker compose down
```

Vérifier (la racine de la CA est dans `$HOMELAB_PROXY_DIR/data/caddy/pki/authorities/local/root.crt`) :

```bash
dig +short @127.0.0.1 -p 15353 design-board.lab.localhost                              # 127.0.0.1
curl --cacert "$HOMELAB_PROXY_DIR/data/caddy/pki/authorities/local/root.crt" https://fanctl.lab.localhost:18443/api/health
curl --cacert …/root.crt -i https://homelab-test.lab.localhost:18443/                    # appli arrêtée → 503 + page « app arrêtée »
```

## Ce que ça démontre (testé)
- Un nom par appli (`<id>.<domaine>`), un certificat émis par la CA privée de Caddy, vérifié par `curl --cacert`.
- Appli arrêtée → page « 💤 est arrêtée » (HTTP 503) avec un lien vers fanctl ; dès que fanctl la démarre et qu'elle est
  saine, la même URL répond 200 (testé avec l'appli de test : 503 ×6 puis 200).
- Caddy en `network_mode: host`, lié à `127.0.0.1` seulement, atteint les applis sur leur port loopback : **pas de
  `docker.sock`, aucun volume sur l'hôte hors `$HOMELAB_PROXY_DIR`**, `cap_drop: ALL`, `read_only`, 128 Mo max.

## Limites / à décider avant la phase 2
- Un navigateur qui ne connaît pas la CA affiche l'avertissement (c'est ce que l'utilisateur a accepté sur son
  téléphone) ; le navigateur de l'assistant, lui, refuse de continuer — la vérification a donc été faite avec `curl`.
  Installer la CA racine une fois sur le téléphone évite les surprises (service workers, passkeys, appli Bitwarden).
- Le port 53 de l'hôte est déjà pris par `systemd-resolved` (127.0.0.53, 127.0.0.54) et libvirt (192.168.122.1) :
  en production, CoreDNS doit se lier à **l'adresse du PC sur le VPN/LAN**, pas à `0.0.0.0`.
- Les noms inconnus de la zone répondent SERVFAIL (CoreDNS `hosts` sans redirection) : sans conséquence ici ; en
  production la zone `lab.internal` sera ajoutée à un résolveur qui renvoie le reste du trafic à l'extérieur.
- Pas de SSO encore (Authelia, phase 2) : aujourd'hui seul le mot de passe de fanctl protège fanctl.
