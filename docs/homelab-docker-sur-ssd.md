# Docker sur le SSD externe — procédure (non exécutée)

> **Rien de ceci n'a été exécuté.** C'est une procédure à lancer par l'utilisateur, avec `sudo`, quand il le décide.
> Elle n'a pas été testée sur cette machine : relire chaque étape, et ne la faire que si Docker peut être arrêté
> un moment (tous les conteneurs s'arrêtent : fanctl, filebrowser, Design Board, la base de to720p).

## ⚠️ Constat important : on ne peut PAS simplement pointer `data-root` vers `/media/SSD4TB`

`/media/SSD4TB` (et `/media/HDD`) sont en **NTFS** (monté par `ntfs-3g`, partagé avec Windows). Docker/overlayfs
exige un vrai système de fichiers POSIX (droits, propriétaires, liens physiques, xattr) : sur NTFS les conteneurs
ne démarrent pas, ou pire, marchent mal. Il faut donc une couche ext4 par-dessus :

| Option | Principe | Avis |
|---|---|---|
| **A. Image ext4 sur le SSD** (loopback) | un gros fichier `docker-data.img` sur le SSD, formaté ext4, monté en boucle sur `/mnt/docker-ssd`, Docker y range tout | **Recommandé** : réversible, rien à repartitionner. Un peu plus lent que du natif (NTFS-3G est un système FUSE) mais largement suffisant pour des images de bureau/Blender. |
| B. Partition ext4 dédiée | réduire la partition NTFS du SSD (2,7 To utilisés / 3,6 To) et créer une partition ext4 | Plus rapide, mais repartitionne un disque partagé avec Windows : sauvegarde d'abord. |
| C. Nettoyer le nvme | `docker system prune` : 10,9 Go d'images + 1,4 Go de cache de build récupérables ; beaucoup d'anciennes versions `to720p:*` | Gain modeste, et supprimer des images n'est pas à faire sans regarder (to720p ne doit pas être touché). |

Autres points à connaître :
- Docker 29 utilise le **snapshotter containerd** : les images vivent dans `/var/lib/containerd` autant que dans
  `/var/lib/docker`. Il faut déplacer **les deux** (étapes 5 et 6).
- Le SSD doit être monté **avant** Docker au démarrage (il est en `nofail` dans `/etc/fstab`) ; sinon Docker démarre
  sur un dossier vide. Windows en démarrage rapide/hibernation peut laisser le NTFS « sale » (refus de montage en
  écriture) : désactiver le démarrage rapide de Windows.
- Taille conseillée : 250 Go (le SSD a ~1 To libre). Les images actuelles pèsent ~75 Go.

## Procédure — option A (image ext4 sur le SSD)

Remplacer `/media/SSD4TB/ACEESH/common/docker-ssd` par un dossier de ton choix **sous `common`**.

```bash
# 0. État de départ et sauvegarde du réglage actuel
docker ps --format '{{.Names}}'                         # note ce qui tourne (pour le relancer après)
sudo cp /etc/docker/daemon.json /etc/docker/daemon.json.avant-ssd
sudo cp /etc/containerd/config.toml /etc/containerd/config.toml.avant-ssd 2>/dev/null || true

# 1. Créer l'image (250 Go, réservés d'un coup ; peut prendre un moment sur NTFS) et la formater
mkdir -p /media/SSD4TB/ACEESH/common/docker-ssd
fallocate -l 250G /media/SSD4TB/ACEESH/common/docker-ssd/docker-data.img   # si « opération non supportée » : truncate -s 250G (fichier creux)
sudo mkfs.ext4 -F -L dockerdata -m 0 /media/SSD4TB/ACEESH/common/docker-ssd/docker-data.img

# 2. Arrêter Docker
sudo systemctl stop docker docker.socket containerd

# 3. Monter l'image en boucle (test à la main)
sudo mkdir -p /mnt/docker-ssd
sudo mount -o loop /media/SSD4TB/ACEESH/common/docker-ssd/docker-data.img /mnt/docker-ssd

# 4. Copier les données (long : ~75 Go ; rsync garde droits/liens/xattr)
sudo rsync -aHAX --info=progress2 /var/lib/docker/     /mnt/docker-ssd/docker/
sudo rsync -aHAX --info=progress2 /var/lib/containerd/ /mnt/docker-ssd/containerd/

# 5. Dire à Docker où est son data-root (ajouter la ligne, garder « runtimes »)
sudo nano /etc/docker/daemon.json
#   {
#     "data-root": "/mnt/docker-ssd/docker",
#     "runtimes": { "nvidia": { "args": [], "path": "nvidia-container-runtime" } }
#   }

# 6. Dire à containerd où est son root (ligne « root = » en tête du fichier ; créer le fichier s'il n'existe pas)
sudo nano /etc/containerd/config.toml
#   root = "/mnt/docker-ssd/containerd"

# 7. Monter l'image automatiquement AVANT Docker au boot
echo '/media/SSD4TB/ACEESH/common/docker-ssd/docker-data.img /mnt/docker-ssd ext4 loop,nofail,x-systemd.requires-mounts-for=/media/SSD4TB 0 0' | sudo tee -a /etc/fstab
sudo mkdir -p /etc/systemd/system/docker.service.d
printf '[Unit]\nRequiresMountsFor=/mnt/docker-ssd\n' | sudo tee /etc/systemd/system/docker.service.d/ssd.conf
sudo systemctl daemon-reload

# 8. Redémarrer et vérifier
sudo systemctl start containerd docker
docker info | grep 'Docker Root Dir'          # doit afficher /mnt/docker-ssd/docker
docker images | wc -l                           # les images sont toujours là
docker ps -a --format '{{.Names}}' | head
```

Ensuite relancer ce qui tournait (fanctl, filebrowser, to720p-db…), vérifier que tout est sain, **puis seulement**,
après quelques jours, libérer l'ancien emplacement :

```bash
sudo mv /var/lib/docker /var/lib/docker.ancien && sudo mv /var/lib/containerd /var/lib/containerd.ancien   # garde-fou
# …quelques jours plus tard, si tout va bien : sudo rm -rf /var/lib/docker.ancien /var/lib/containerd.ancien
```

## Retour arrière

```bash
sudo systemctl stop docker docker.socket containerd
sudo cp /etc/docker/daemon.json.avant-ssd /etc/docker/daemon.json
sudo cp /etc/containerd/config.toml.avant-ssd /etc/containerd/config.toml 2>/dev/null || sudo sed -i '/^root = /d' /etc/containerd/config.toml
sudo sed -i '/docker-data.img/d' /etc/fstab && sudo rm -f /etc/systemd/system/docker.service.d/ssd.conf
sudo systemctl daemon-reload && sudo systemctl start containerd docker
```
(Tant que `/var/lib/docker` n'a pas été renommé/supprimé, l'ancien état est intact.)

## Et sans migration ?

Les images légères (LibreOffice, Krita, Caddy, Authelia, Vaultwarden : < 1 Go chacune) tiennent sur le nvme. Seuls
Blender/Unity (plusieurs Go) justifient la migration : on peut donc **décider plus tard**, avant la phase Blender.
