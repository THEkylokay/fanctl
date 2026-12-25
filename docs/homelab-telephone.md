# Homelab — mode d'emploi côté téléphone (Android, Wi-Fi de la maison)

Le PC (`192.168.1.20`) fait tourner le **DNS du homelab** (CoreDNS, port 53), le **proxy HTTPS** (Caddy, ports 80/443) et les
applis, toutes pilotées depuis fanctl → onglet **🧩 Applications** (`http://192.168.1.20:7778`). Tout est lié à l'adresse
LAN du PC, **jamais à Internet** : rien n'est exposé dehors.

## Les adresses (par nom, et le secours par IP:port qui ne dépend d'aucun DNS)

| Appli | Par nom (HTTPS, après réglage DNS + CA) | Secours sans DNS | SSO |
|---|---|---|---|
| fanctl | `https://fanctl.aceesh` | `http://192.168.1.20:7778` | non (son mot de passe) |
| Mots de passe (Vaultwarden) | `https://vault.aceesh` | `https://192.168.1.20:8222` (CA requise) | non (a son propre compte) |
| Connexion (Authelia) | `https://auth.aceesh` | — (un cookie de SSO ne marche que par nom) | — |
| Fichiers (filebrowser) | `https://files.aceesh` | `http://192.168.1.20:6767` | oui, une fois activé |
| Design Board | `https://board.aceesh` | `http://192.168.1.20:8189` | oui, une fois activé |
| ComfyUI | `https://comfyui.aceesh` | `http://192.168.1.20:8188` | oui, une fois activé |
| Proxy & DNS, VPN WireGuard | pas d'interface web — interrupteur dans fanctl | | |

> ⚠ **Tape toujours `https://` devant** (`https://vault.aceesh`) : sur Android, Chrome prend un mot sans `https://` pour une
> recherche, et `.aceesh` n'est pas un suffixe qu'il connaît. Enregistre les adresses en favori / écran d'accueil.
>
> **Pourquoi `auth` est « .lab.aceesh »** : pour le SSO, un cookie doit être posé sur un domaine à deux niveaux — Chrome **rejette**
> un cookie `Domain=aceesh` (un seul mot = un suffixe ; vérifié). Les cookies d'Authelia sont donc sur `lab.aceesh`. Concrètement :
> quand le SSO est actif, `https://files.aceesh` (ou `board…`, `comfyui…`) te **redirige** tout seul vers `https://files.lab.aceesh`,
> puis vers la page de connexion `https://auth.lab.aceesh` (`https://auth.aceesh` y redirige aussi). Tu tapes toujours le nom court.
>
> Ce que fait le « secours IP:port » : il passe **par le proxy** (donc la page « 💤 appli arrêtée » s'affiche si l'appli est
> éteinte) mais **sans SSO** : un cookie de SSO est lié à un nom (`lab.aceesh`), pas à une IP. Sur ton Wi-Fi de confiance
> c'est comme avant ; le SSO protège les **noms**.

## À faire une fois sur le téléphone (≈ 3 minutes)

### 1. Le DNS du téléphone → le PC
Réglages › Wi-Fi › (ton réseau) › ✏️ Modifier › Options avancées › **Paramètres IP : Statique** :
- Adresse IP : laisse celle que le téléphone propose (c'est l'actuelle) ; Passerelle : `192.168.1.1` ; Longueur du préfixe : `24`.
- **DNS 1 : `192.168.1.20`** (le PC) — **DNS 2 : `1.1.1.1`** (public).

Le PC relaie tout ce qui n'est pas `*.aceesh` vers la box puis des DNS publics : **Internet marche normalement**.
Contrôle : dans Chrome, `https://fanctl.aceesh` doit s'ouvrir (après l'étape 2 sans avertissement).

⚠ Si Chrome ne trouve pas le nom : Chrome › ⋮ › Paramètres › Confidentialité › **Utiliser un DNS sécurisé = désactivé**
(ce réglage contourne le DNS du Wi-Fi). Et si le PC est éteint, le DNS 1 ne répond pas : la **première** requête de chaque
page est alors lente (le DNS 2 prend le relais) — remets « Paramètres IP : DHCP » si ça te gêne ; les noms `.aceesh`
ne marchent de toute façon que PC allumé. Les adresses de secours (IP:port) fonctionnent dans tous les cas.

### 2. Installer le certificat racine du homelab (une seule fois)
1. Dans Chrome ouvre `http://192.168.1.20/ca.crt` → le fichier `lab-internal-ca.crt` se télécharge (c'est le certificat
   **public** de la CA privée du homelab ; la clé ne sort jamais du PC).
2. Réglages › Sécurité et confidentialité › Plus de paramètres de sécurité › Chiffrement et identifiants ›
   **Installer un certificat › Certificat CA** › « Installer quand même » › choisis le fichier.
Sans cette étape les pages marchent mais avec un avertissement, et Vaultwarden (appli Bitwarden), les passkeys et les
service workers refusent de fonctionner. (L'emplacement exact du menu varie un peu selon la marque du téléphone.)

### 3. Créer TON compte Vaultwarden (je ne tape aucun mot de passe à ta place)
1. fanctl › Applications › démarre **Mots de passe** (une dizaine de secondes) ; ouvre `https://vault.aceesh`.
2. **Créer un compte** : e-mail + mot de passe maître (long, que tu retiens ; il n'est récupérable par personne).
3. Quand c'est fait, sur le PC, ferme les inscriptions : `homelab/vaultwarden/close-signups.sh` (une seule fois).
4. L'appli Bitwarden : « Se connecter » › serveur auto-hébergé › `https://vault.aceesh`.
Sauvegarde du coffre : `homelab/vaultwarden/backup.sh` (copie datée dans `…/6_apps/homelab/vaultwarden/backups/`, garde 14).

### 4. Activer le SSO + MFA (Authelia) — à faire quand tu veux
Sur le PC, dans un terminal : `homelab/authelia/add-user.sh arthur` → tu tapes TON mot de passe (≥ 12 caractères, jamais
affiché ni enregistré en clair) ; le script active le SSO sur les noms et recharge le proxy. Puis : fanctl › démarre
**Connexion (SSO)** › ouvre `https://auth.aceesh` › connecte-toi › **Ajouter une méthode** (TOTP ou clé d'accès). Le code
de vérification de l'inscription est écrit dans `…/6_apps/homelab/authelia/data/notification.txt` (pas d'e-mail).
Ensuite, ouvrir `board.aceesh`, `comfyui…` ou `files…` demande le mot de passe + le 2e facteur ; **Authelia doit
être démarré** (sinon ces noms affichent « appli arrêtée » : démarre-le dans fanctl, ou passe par le secours IP:port).

## Le VPN (WireGuard)
Appli « VPN WireGuard » dans fanctl : démarre-la, le profil du téléphone (code QR) est dans
`/media/SSD4TB/ACEESH/common/6_apps/homelab/wireguard/config/peer_phone/peer_phone.png` (+ `peer_phone.conf`) — **hors git**,
ne le partage pas. Application WireGuard › + › Scanner un code QR. Le VPN ne fait passer que le trafic du homelab
(`10.13.13.0/24` et `192.168.1.20`) et le DNS du homelab.
**Il n'est joignable depuis Internet que si la box redirige le port UDP 51820 vers 192.168.1.20** — c'est une règle à créer dans
la box, que je n'ai pas faite (pas de mot de passe de la box). Tant qu'elle n'existe pas : le VPN ne marche pas dehors. Chez
toi, **ne l'active pas** (l'adresse du serveur est dans les routes du tunnel : il ne s'établirait pas) ; il se teste depuis un autre réseau.

## Si ça ne marche pas
- Le nom ne se résout pas → utilise le secours IP:port ; vérifie le DNS du téléphone (étape 1) et que « Proxy & DNS » est **En marche** dans fanctl.
- « 💤 est arrêtée » → démarre l'appli dans fanctl › Applications.
- Après un changement du catalogue (nouvelle appli) : `homelab/proxy/apply.sh` régénère Caddy/CoreDNS et les recharge.
- L'adresse du PC change (box) → `HOMELAB_LAN_IP=<nouvelle> homelab/proxy/apply.sh` et le même en variable d'environnement de `docker compose` (voir `homelab/proxy/README.md`) ; idéalement, réserve `192.168.1.20` au PC dans la box (bail DHCP statique).
