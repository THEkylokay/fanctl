# Homelab « à la demande » — plan

Décidé avec l'utilisateur. Document vivant : les cases cochées sont faites **et vérifiées** (voir la fin de chaque phase).

## Philosophie

- Pas de suites d'applications toutes faites (pas de Nextcloud) : on définit les besoins, on construit ce qui manque.
- **Briques éprouvées pour la sécurité** (proxy, DNS, SSO/MFA, mots de passe, VPN) : on ne code jamais de crypto,
  d'authentification ni de VPN nous-mêmes.
- Rien d'exposé sur Internet, sauf **un seul port UDP WireGuard** (phase 2, après accord).
- Les applications écoutent sur `127.0.0.1` uniquement ; le proxy est la seule porte. (Docker contourne ufw pour les
  ports publiés : on lie explicitement `127.0.0.1:port:port`.)
- Légèreté : 30 Go de RAM et 8 Go de VRAM sont partagés avec les jeux et l'IA. La base toujours allumée doit coûter
  quelques dizaines de Mo par conteneur.
- Pas de Swarm, pas de cluster, pas de contrôle récurrent supplémentaire.

## Règles de montage (contrainte dure)

Un NOUVEAU conteneur ne peut monter que `/media/SSD4TB/ACEESH/common` et `/media/HDD/common` (état de chaque
appli dans un dossier bind, ex. `/media/SSD4TB/ACEESH/common/6_apps/<app>/config`). Jamais `$HOME`, jamais `/media`
en entier, jamais `docker.sock`. Exemptés : fanctl et to720p (to720p n'est **pas touché**). Le helper hôte refuse
de piloter un projet compose qui n'est pas sous l'une de ces deux racines.

Constat de l'audit (lecture seule) : `filebrowser` monte tout `/media` et tout `ACEESH` en écriture —
**décision de l'utilisateur : on laisse tel quel** (« c'est normal »). fanctl monte `/sys`, `/run/dbus`,
`/run/user/1000` et tourne `privileged` + `pid: host` : c'est le conteneur le plus puissant, donc le plus protégé
(mot de passe + SSO devant, jamais de `docker.sock` dedans).

## Architecture

```
téléphone ──WireGuard (UDP, seul port ouvert)──▶ PC
                                                  │
                  Caddy (HTTPS, noms internes, CA privée, page « app arrêtée »)
                    ├─ forward-auth ─▶ Authelia (passkey / TOTP)
                    ├─ fanctl, filebrowser, … (toujours allumés, 127.0.0.1)
                    ├─ vaultwarden (hors SSO : il a sa propre auth, l'appli Bitwarden ne sait pas passer un SSO web)
                    └─ apps à la demande (ComfyUI, Design Board, imgswipe, LibreOffice, GIMP, Krita, Blender…)
                              ▲
        fanctl ──socket unix──┘ helper hôte à liste blanche (start / stop / status), jamais docker.sock
```

### 1. Base toujours allumée (démarre au boot) — **abandonné le 2026-12-25 par décision de l'utilisateur** : tout est à la demande depuis fanctl
Prévu : fanctl, filebrowser, Caddy, DNS local, Authelia, Vaultwarden, WireGuard avec `restart: unless-stopped`. Réalité : seuls fanctl et filebrowser
(qui l'avaient déjà) redémarrent seuls ; le proxy/DNS, Authelia, Vaultwarden et WireGuard sont des applis comme les autres (`restart: "no"`).
WireGuard reste monté même au repos (sinon impossible de rentrer pour allumer quoi que ce soit) ; fanctl aura un
interrupteur **« mode coupé »** (kill-switch) pour l'éteindre.

### 2. Apps à la demande
Chaque appli = son projet compose, `restart: "no"`, un `healthcheck`, une entrée dans le **catalogue**.
fanctl affiche une carte par appli : icône cliquable **uniquement si l'appli est démarrée ET saine**, et dessous un
interrupteur : arrêtée → démarrage (roue jusqu'au healthcheck OK) → en marche → arrêt → erreur (extrait du journal).
Caddy affiche une page « app arrêtée » quand on appelle l'URL d'une appli éteinte (sans démarrage automatique :
démarrer = un geste volontaire dans fanctl).

**Comment fanctl pilote Docker** : jamais `docker.sock` dans le conteneur fanctl (exposé au web = équivalent root).
Un petit service hôte, `web/apps-helper/` (même schéma que `web/screen-helper/` : service utilisateur systemd
activé par socket, `$XDG_RUNTIME_DIR/fanctl-apps.sock`, mode 0600), connaît une **liste blanche fixe** : les
applis du catalogue, et pour chacune seulement `up -d`, `stop`, `état`, `journal`. Le catalogue vit **hors** des
dossiers que fanctl peut écrire (`~/.config/fanctl-apps/catalogue.json`), si bien que fanctl ne peut pas ajouter
une appli de son propre chef. Limite honnête : fanctl étant `privileged`, cette liste blanche est une couche de
défense en plus, pas une cellule étanche — d'où l'importance du SSO devant.

Gardes : groupe **GPU** (deux applis lourdes ne démarrent pas ensemble : ComfyUI a déjà été tué par manque de
VRAM, code 137) — fait en phase 1 ; arrêt automatique après N minutes d'inactivité — **pas fait** (il faudrait
une vérification récurrente, interdite sans accord).

### 3. « Applications à la volée » (bureau à distance, section de fanctl)
LibreOffice, GIMP, Krita, Blender, Unity, Zettlr ; un conteneur à la demande chacun (ou groupé), avec son propre
écran virtuel (Xvfb) diffusé vers le téléphone par un client web. Ils ne touchent jamais aux écrans physiques,
au focus clavier ni à la souris. Candidats à évaluer : **KasmVNC** (client web HTML5 complet, presse-papier,
redimensionnement à l'écran du téléphone, bon tactile, images prêtes `linuxserver/*` pour LibreOffice, GIMP, Krita,
Blender), **Selkies** (WebRTC, GPU/NVENC, très fluide mais plus lourd à régler), **Xpra** (HTML5 plus rustique).
Ordre : LibreOffice/Krita → Blender (GPU nvidia déjà installé) → Unity en dernier, risqué : si ce n'est pas
viable on le dira franchement. Les grosses applis sont peu utilisables sur un écran de téléphone : pas de promesse.

### 4. Plus tard
Sauvegardes (restic/borg, 3-2-1, coffre-fort inclus) ; supervision + notifications téléphone (Uptime Kuma + ntfy) ;
secrets hors des `.env` (sops/age ou secrets Docker) ; procédure de révocation d'un téléphone volé.

## Choix techniques

| Sujet | Choix | Pourquoi |
|---|---|---|
| Proxy | **Caddy** (image officielle, `network_mode: host`, `default_bind` explicite) | HTTPS automatique, config en 10 lignes, `handle_errors` pour la page « arrêtée ». Atteint les applis sur `127.0.0.1` sans `docker.sock`. |
| Noms | `*.aceesh` (TLD inventé, jamais délégué sur Internet ; remplace `aceesh`, choix de l'utilisateur le 2026-12-25). Cookie SSO : `lab.aceesh` (un TLD seul est rejeté par Chrome) ; les applis SSO redirigent `x.aceesh` → `x.lab.aceesh` | décision utilisateur : noms internes, pas de domaine. |
| HTTPS | Caddy `tls internal` : CA privée de Caddy | décision utilisateur : un avertissement sur le téléphone ne le dérange pas. ⚠ À vérifier sur le téléphone : Chrome Android bloque service workers / passkeys / WebAuthn derrière une erreur de certificat « passée outre » ; **installer la CA racine une fois** (Réglages › Sécurité › certificat CA) règlerait Authelia et Vaultwarden en 2 minutes. |
| DNS local | **CoreDNS** (image de 15 Mo, ≈ 20 Mo de RAM ; port 53 de l'hôte déjà pris par systemd-resolved et libvirt → lier à l'IP du VPN) ou Technitium (déjà en config dans l'ancien lab, 405 Mo d'image, plus lourd) | Une zone `aceesh` suffit. Un DNS « maison » n'est utile que si le téléphone le voit : via WireGuard (le client reçoit `DNS =` du PC). À la maison sans VPN le téléphone interroge la box → les noms ne se résolvent pas ; on prévoira deux profils WireGuard (« maison » / « dehors ») ou un `hosts` côté appli. |
| SSO / MFA | **Authelia** (forward-auth Caddy, passkey + TOTP, ≈ 30 Mo, config fichier) | Les apps n'ont pas à gérer de MFA. Authentik (Postgres + Redis, ~1 Go) trop lourd ; Pocket ID est OIDC pur, il faudrait que chaque app parle OIDC. fanctl garde son propre mot de passe en seconde couche. |
| Mots de passe | **Vaultwarden** (compatible Bitwarden) | Pas de gestionnaire maison. Hors SSO (l'appli Bitwarden de l'Android ne passe pas un portail web) mais joignable seulement via VPN, + 2FA propre. |
| VPN | **WireGuard** (noyau Linux) | Un seul port UDP. Nécessite une IPv4 publique (pas de CGNAT) — voir « Questions ouvertes ». |

## Phases

### Phase 1 — pilotage des apps à la demande + preuve de concept proxy (en cours)
- [x] Plan (ce document).
- [x] Helper hôte à liste blanche `web/apps-helper/` + catalogue.
- [x] API backend `/api/apps` + onglet « 🧩 Applications » dans fanctl (icône grisée tant que pas saine, interrupteur d'état).
- [x] Test de bout en bout : app de test inoffensive (`homelab/test-app`) ; Design Board passé à la demande (accord de l'utilisateur) et testé (démarrage ~6 s, arrêt 1 s) ; **ComfyUI non démarré** (c'est lui qui le relance). Le composant a été vérifié dans un vrai navigateur avec une page d'essai branchée sur le vrai helper ; l'onglet dans fanctl authentifié n'a pas été vu (mot de passe réel non utilisé).
- [x] Preuve de concept Caddy (HTTPS `tls internal`, page « app arrêtée », noms `*.lab.localhost`) + CoreDNS — `homelab/proxy/`, ports hauts de `127.0.0.1` (18443 / 15353) ; **aucun** bind sur 53/80/443. Vérifié avec `curl --cacert` et `dig` ; le navigateur de l'assistant refuse la CA privée, donc le rendu de la page « arrêtée » n'a pas été vu à l'écran.
- [x] Ports de Design Board / ComfyUI / filebrowser sur `127.0.0.1` (2026-12-25, en même temps que l'ouverture du proxy) : leur ancien port reste joignable par `http://192.168.1.20:<port>` **à travers Caddy** (« secours IP:port »). Design Board et filebrowser recréés et testés ; ComfyUI : fichier compose modifié, **non démarré** (GPU occupé par Genshin, c'est lui qui le lance).

### Phase 2 — la porte d'entrée (mise en service le 2026-12-25 ; décisions de l'utilisateur : on ignore la box et l'IP publique, le PC n'est pas allumé 24 h/24, tout se pilote à la demande depuis fanctl)
Détail et mode d'emploi côté téléphone : [homelab-telephone.md](homelab-telephone.md) ; proxy : [`homelab/proxy/README.md`](../homelab/proxy/README.md).
- [x] DNS réel : CoreDNS sur `192.168.1.20:53` + `127.0.0.1:53`, zone `aceesh` (joker → `192.168.1.20`), le reste relayé (box, 1.1.1.1, 9.9.9.9). Testé avec `dig`. **Pas testé depuis un vrai téléphone.**
- [x] Caddy réel sur `192.168.1.20:80/443` (CA privée, redirection HTTP→HTTPS, page « appli arrêtée », secours IP:port, `/ca.crt`), sans sudo (`NET_BIND_SERVICE`). Testé avec `curl --cacert`.
- [x] Vaultwarden à la demande (données sous `6_apps/homelab/vaultwarden`, sauvegarde `backup.sh`, inscriptions ouvertes **jusqu'à ce que l'utilisateur crée son compte**, puis `close-signups.sh`). Démarré, sain, joignable en HTTPS par nom et par IP. **Compte non créé (c'est à l'utilisateur).**
- [x] Authelia à la demande (+ `setup.py`, `add-user.sh`) : démarre sain ; le SSO a été testé de bout en bout avec un utilisateur jetable (redirection sans cookie, 200 avec, 401 si mauvais mot de passe), puis **retiré** : le SSO n'est actif sur les noms qu'à partir du moment où l'utilisateur crée son compte (`add-user.sh`), sinon il serait enfermé dehors. **MFA non enregistré (c'est à l'utilisateur).**
- [x] WireGuard à la demande (`NET_ADMIN` seulement, UDP `192.168.1.20:51820`, profil du téléphone + QR hors git) : testé en local avec un pair jetable : poignée de main, ping du serveur, DNS du homelab et Internet à travers le tunnel. **Inutilisable depuis Internet** : il faut une redirection UDP 51820 dans la box (non faite, aucun accès à la box) ; pas d'interrupteur « mode coupé » dédié (l'interrupteur de l'appli l'arrête).
- [x] Toutes les applis du homelab dans le catalogue / l'onglet 🧩 : proxy, authelia, vaultwarden, wireguard, filebrowser (sonde de santé corrigée : port 8080), design-board, comfyui, homelab-test. Non ajoutés : to720p (projet à part, non touché), imgswipe (introuvable sur les disques), anciens conteneurs du lab (`*-lab`, gitea, taskflow… : remplacés ou hors sujet, non démarrés).
- Écarts avec le plan d'origine : plus de « base toujours allumée » (restart `"no"` partout sauf fanctl et filebrowser, déjà `unless-stopped`) ; WireGuard à la demande donc inatteignable pour « rentrer et tout allumer » dehors — il faudra le laisser démarré si la box redirige un jour le port.

### Phase 2 (historique) — ce qui était prévu
1. Savoir si la box donne une IPv4 publique (CGNAT ?) et si un port UDP peut être redirigé.
2. Caddy sur 80/443 (**accord requis** : ports privilégiés), DNS local, Authelia (passkey/TOTP), Vaultwarden.
3. WireGuard + interrupteur « mode coupé » dans fanctl (**accord requis** : activer le VPN, règle de pare-feu et de box).
4. Bascule des ports publiés vers `127.0.0.1`.

### Phase 3 — applications à la volée
LibreOffice (prototype : KasmVNC vs Selkies vs Xpra, tactile / AZERTY / presse-papier / résolution), puis Krita/GIMP,
Blender (GPU), Unity (dernier, verdict franc). Nécessite de décider où vivent les images lourdes (voir ci-dessous).

### Phase 4 — sauvegardes, supervision, secrets, révocation.

## Stockage Docker

`/var/lib/docker` est sur le nvme interne (626 Go, 89 % plein, ~68 Go libres). Blender/Unity/LibreOffice
rempliraient ce disque. **Décision utilisateur : préparer la migration du data-root vers le SSD externe**
(`/media/SSD4TB/…/docker-data`). Changement système, difficile à annuler : la procédure complète, étape par
étape avec retour arrière, est dans [homelab-docker-sur-ssd.md](homelab-docker-sur-ssd.md). **Rien n'a été
exécuté** ; l'utilisateur lance les commandes sudo lui-même.

## Décisions prises / en attente

| | Décision |
|---|---|
| Design Board à la demande | ✅ oui (restart `no`, recréé une fois) |
| Noms internes + CA privée | ✅ pas de domaine, avertissement toléré |
| filebrowser | ✅ inchangé (« c'est normal ») |
| Data-root Docker sur SSD | ✅ procédure préparée, ⏳ exécution par l'utilisateur |
| IPv4 publique / CGNAT, redirection UDP | ⏳ à vérifier dans la box |
| Où est imgswipe (compose) ? Il n'est pas dans le catalogue faute de l'avoir trouvé (to720p n'est pas touché) | ⏳ |
| PC allumé 24/7 ? Ethernet ? BIOS « restore on AC power loss » ? | ⏳ (serveur en WiFi + Wake-on-LAN = peu fiable) |
| Ports 53/80/443, pare-feu, VPN, box | ⏳ accord explicite avant chaque ouverture |
