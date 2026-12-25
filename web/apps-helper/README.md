# fanctl-apps — service hôte des applications « à la demande »

Petit service Python **sur l'hôte** qui permet à fanctl-web (onglet « 🧩 Applications ») de **démarrer, arrêter
et surveiller** des conteneurs Docker, **sans jamais monter `docker.sock` dans le conteneur fanctl** (fanctl est
exposé au web : `docker.sock` dedans = équivalent root pour quiconque franchit sa porte). Même schéma que
[`../screen-helper/`](../screen-helper/README.md) : service utilisateur systemd activé par socket
(`$XDG_RUNTIME_DIR/fanctl-apps.sock`, mode 0600), le conteneur y accède parce qu'il monte `/run/user/<uid>`.

## Installer

```bash
web/apps-helper/install.sh              # retirer : web/apps-helper/install.sh --uninstall
```

Pose les unités dans `~/.config/systemd/user`, le script dans `~/.local/share/fanctl-apps/` et — **seulement s'il
n'existe pas** — un catalogue d'exemple dans `~/.config/fanctl-apps/catalogue.json`. Le service n'est lancé que
par la première connexion et s'arrête seul après 3 min d'inactivité. Mise à jour : `systemctl --user stop
fanctl-apps.service`, relancer `install.sh` (et `systemctl --user reset-failed fanctl-apps.service` s'il avait planté).
Prérequis : `docker` + plugin `compose`, utilisateur dans le groupe `docker`.

## Le catalogue = la liste blanche

`~/.config/fanctl-apps/catalogue.json` (modèle : [`catalogue.example.json`](catalogue.example.json)). Il est volontairement
**hors** des dossiers que le conteneur fanctl peut écrire : fanctl ne peut pas ajouter une appli de lui-même.
Pour ajouter une appli, **tu** ajoutes une entrée :

| champ | rôle |
|---|---|
| `id` | `[a-z0-9-]`, ≤ 31 caractères |
| `name`, `icon`, `group`, `description` | affichage (carte, regroupement) |
| `url` | adresse à ouvrir ; `{host}` = le nom par lequel on a ouvert fanctl (jusqu'au proxy : `http://{host}:8189/`) |
| `url_name` | adresse par nom (`https://<host>.lab.internal/`, via le proxy) ; fanctl l'utilise quand il est lui-même ouvert par un nom `*.lab.internal`, sinon `url` (secours IP:port) |
| `host`, `port`, `ip_scheme`, `ip_fallback`, `auth` | lus par le générateur du proxy (`homelab/proxy/gen_config.py`) : nom DNS, port de secours IP:port, `http`/`https`, `false` = pas de secours, `"sso"` = derrière Authelia |
| `compose.dir` / `files` / `project` | projet compose (nom de projet **existant** pour reprendre un conteneur déjà créé). `dir` doit être sous `/media/SSD4TB/ACEESH/common` ou `/media/HDD/common` (après résolution des liens symboliques), sinon l'entrée est refusée |
| `health.url` | sonde HTTP facultative (127.0.0.1 uniquement) en plus du `healthcheck` du conteneur |
| `upstream` | `127.0.0.1:port` utilisé par le proxy (`homelab/proxy/gen_config.py`) ; par défaut déduit de `health.url` |
| `gpu_group` | deux applis du même groupe ne démarrent pas ensemble (VRAM 8 Go) |
| `start_timeout_s` | au-delà, « pas prêt » passe en erreur (300 par défaut) |
| `control` | `false` = affichée mais sans interrupteur |

Les entrées invalides ne font pas planter le service : elles sont listées en bandeau dans l'interface.

### Règles pour une appli « à la demande » (compose)
`restart: "no"` (seule la base toujours allumée redémarre au boot), un `healthcheck`, `init: true` si le processus 1
ne gère pas SIGTERM (sinon l'arrêt attend 40 s puis tue), ports publiés en `127.0.0.1:` quand le proxy sera en place,
volumes uniquement sous les deux racines `common`.

## Sécurité

- Aucune commande n'est construite à partir de ce que fanctl envoie : seul un identifiant, comparé au catalogue ;
  les commandes sont des listes d'arguments (pas de shell) : `docker compose -p <projet> -f <fichier> up -d | stop -t 40 | logs --tail N`
  et `docker ps` pour l'état. Pas de `down`, pas de `rm`, pas de `exec`, pas de `build` forcé.
- Aucune authentification propre : c'est fanctl-web (connexion) qui garde la porte.
- Limite honnête : le conteneur fanctl est lui-même `privileged` ; cette liste blanche est une couche de défense
  de plus, pas une cellule étanche (d'où le SSO prévu devant).
- L'état « dernière opération » est dans `~/.local/state/fanctl-apps/last.json` (sert à distinguer un arrêt demandé
  d'un plantage : arrêt propre ou SIGKILL après un `stop` = « arrêtée » ; sortie ≠ 0 après un `start` = « erreur »).

## API (HTTP sur la socket)

| | |
|---|---|
| `GET /apps` | catalogue + état de chaque appli (`stopped` / `starting` / `running` / `stopping` / `error`, `error`, `log`) |
| `GET /apps/<id>` · `GET /apps/<id>/logs?lines=40` | une appli · son journal |
| `POST /apps/<id>/start` · `POST /apps/<id>/stop` | asynchrone (202) ; 409 si une appli du même `gpu_group` tourne |

Test rapide : `curl --unix-socket $XDG_RUNTIME_DIR/fanctl-apps.sock http://x/apps`.
Tests unitaires (sans Docker) : `python3 -I web/apps-helper/test_fanctl_apps.py`.
