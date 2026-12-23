# fanctl-web

Interface web de fanctl, pour piloter les ventilateurs/turbo/mode d'énergie à
distance (homelab). Même matériel, même logique (`../app/core.py`,
`curves.py`, `settings.py`, `sensors.py`) que l'app de bureau — ce n'est pas
une réimplémentation, juste une deuxième façade dessus.

## ⚠️ Un seul pilote à la fois

L'app de bureau et ce conteneur ont chacun leur propre boucle qui réaffirme
en continu le duty cycle du ventilateur tant que le mode Manuel/Courbe est
actif. Si les deux tournent en même temps avec Manuel engagé, elles se
battent pour la même ressource matérielle — exactement le genre de situation
qui a fini par coincer l'EC sur cette machine (voir l'historique du projet).
**Ne lance jamais les deux en même temps avec Manuel actif.** Ferme l'app de
bureau avant de piloter depuis le web, ou inversement.

## Démarrage

```bash
cd web
cp .env.example .env   # si pas déjà fait — un .env avec un mot de passe
                       # aléatoire a été généré au premier déploiement
# éditer .env : FANCTL_CONFIG_DIR (chemin absolu vers ~/.config/fanctl),
# AUTH_USERNAME/AUTH_PASSWORD si tu veux les changer
docker compose up -d --build
```

Interface sur `http://<cette-machine>:7778` (port par défaut, modifiable
dans `.env` — c'est temporaire en attendant le DNS). Identifiant/mot de passe
dans `.env` (`AUTH_USERNAME`/`AUTH_PASSWORD`).

Pour changer le mot de passe : éditer `AUTH_PASSWORD` dans `.env`, puis
`docker compose up -d --build`. Pour en générer un nouveau au hasard :

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(18))"
```

## Pourquoi `privileged: true`

Docker masque `/sys/firmware` par défaut (sécurité) — c'est justement là que
vit le mode d'énergie ACPI (`platform_profile`). Sans `privileged`, la
lecture/écriture du ventilateur et du turbo fonctionnerait, mais le mode
d'énergie échouerait silencieusement. Mêmes privilèges que le `pkexec` root
que l'app de bureau utilise déjà sur l'hôte — rien de plus large que ça.

## Mode performance

Volontairement absent de toute l'API et de l'interface — `core.POWER_MODES`
ne contient que `low-power` et `balanced`. Une tentative d'écrire
`performance` est rejetée côté serveur, peu importe par où elle arrive.

## Profils partagés

`FANCTL_CONFIG_DIR` doit pointer vers le **même** dossier que l'app de
bureau (`~/.config/fanctl`) : les profils et réglages sont partagés, pas
dupliqués. Un profil créé/modifié dans l'un est visible dans l'autre au
prochain chargement.

## Arrêt propre

Carte « ⏻ Arrêt propre » (onglet Système) : stoppe OBS proprement (enregistrements via obs-websocket, 10 min max),
ferme Chrome et Brave, puis éteint le PC. Une extinction unique peut être programmée jusqu'à 5 jours à l'avance.
Prérequis : serveur WebSocket d'OBS activé + `OBS_WS_PASSWORD` dans `.env`, `pid: host` dans le compose (déjà fait).
Détails dans le README principal (« Clean shutdown »). Pour tester sans éteindre : `FANCTL_SHUTDOWN_DRY_RUN=1`.

## Bureau à distance (vue + contrôle des écrans)

Onglet « 🖱️ À distance » : les écrans du PC en direct, à leur place physique, avec au besoin souris tactile
(le doigt = la souris sur l'écran touché) et clavier AZERTY complet à l'écran, à la demande (sous l'écran en portrait ; en plein écran paysage, coupé en deux de part et d'autre, touches translucides sur l'image, opaques sur le noir). Les écrans ne sont jamais déformés (barres noires si besoin). Ctrl / ⊞ / Alt sont de vraies touches maintenues 3 s après la dernière touche tapée ; panneau souris (gauche, molette, droit, double-clic, joystick de défilement) ; taille des touches réglable ; image tirée à la demande (faible latence). **Désactivé par défaut**, en trois verrous
(connexion → interrupteur « bureau à distance » → contrôles armés avec le mot de passe fanctl). Nécessite le
service hôte `screen-helper/` — voir son [README](screen-helper/README.md) (`screen-helper/install.sh`).

## Applications à la demande

Onglet « 🧩 Applications » : une carte par appli du catalogue (ComfyUI, Design Board, …) avec son icône (cliquable
seulement quand l'appli est démarrée et saine) et un interrupteur démarrage/arrêt. fanctl ne parle jamais à Docker :
il passe par le service hôte à liste blanche `apps-helper/` (`apps-helper/install.sh`, voir son
[README](apps-helper/README.md)) — pas de `docker.sock` dans le conteneur. Plan d'ensemble (proxy HTTPS, SSO, VPN,
Vaultwarden, applications à la volée) : [`../docs/homelab-plan.md`](../docs/homelab-plan.md).
