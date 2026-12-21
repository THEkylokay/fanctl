# fanctl-screen — service hôte du « bureau à distance »

Petit service Python **sur l'hôte** (pas dans le conteneur) qui donne à fanctl-web :

- la **vue en direct** de chaque écran (flux MJPEG), via l'API D-Bus de GNOME
  (`org.gnome.Mutter.ScreenCast`) + PipeWire + GStreamer ;
- le **contrôle** souris/clavier, via `org.gnome.Mutter.RemoteDesktop` (position absolue par écran, boutons,
  molette, touches par keysym) — aucune fenêtre de permission, pas de `uinput`, pas de root.

Pourquoi sur l'hôte : GStreamer/PipeWire/D-Bus de session y sont déjà ; les mettre dans l'image Docker
l'alourdirait de plusieurs centaines de Mo.

## Installer

```bash
web/screen-helper/install.sh            # retirer : web/screen-helper/install.sh --uninstall
```

Ça pose `fanctl-screen.socket` (écoute sur `$XDG_RUNTIME_DIR/fanctl-screen.sock`, mode 0600) et
`fanctl-screen.service`. Le service n'est lancé que par la **première connexion** et s'arrête seul après
2 minutes sans usage ; la capture n'existe que pendant qu'un navigateur regarde.

Dépendances : `python3-gi`, `gir1.2-gstreamer-1.0`, `gstreamer1.0-pipewire`, `gstreamer1.0-plugins-good`
(+ `-base`), GNOME sous Wayland.

## Sécurité

- Aucun port réseau : seulement la socket unix ci-dessus (l'utilisateur et root y accèdent ; le conteneur
  fanctl-web y accède parce qu'il monte `/run/user/<uid>`).
- Le service ne fait **aucune** authentification : c'est fanctl-web qui garde la porte (mot de passe, cookie
  de session, interrupteur « bureau à distance » désactivé par défaut, contrôles armés par mot de passe —
  voir `web/backend/fanctl_web/remote.py`).
- GNOME affiche son indicateur « partage d'écran » pendant qu'une vue est ouverte.

## API (HTTP sur la socket)

| | |
|---|---|
| `GET /monitors` | écrans : id (connecteur), taille **logique**, position, rotation |
| `GET /stream?mon=HDMI-1&w=1280&q=60&fps=12` | flux `multipart/x-mixed-replace` (images JPEG) |
| `GET /snapshot?mon=HDMI-1&w=640&q=60` | une image JPEG |
| `POST /input` `{"events":[…]}` | `move` (x,y ∈ [0,1] sur l'écran `mon`), `btn` (left/right/middle, s), `scroll` (dx,dy), `key` (sym, s), `tap` (sym, mods), `text` |
| `GET /status` | session ouverte ? spectateurs ? |

Essai à la main : `curl --unix-socket "$XDG_RUNTIME_DIR/fanctl-screen.sock" http://x/monitors`.

## Notes techniques

- **Un seul lecteur PipeWire par écran**, chaque réglage demandé (largeur/qualité/fps) est une branche d'un
  `tee` : deux `pipewiresrc` sur le même nœud se gênent à la négociation.
- `capsfilter video/x-raw` juste après la source : sans lui PipeWire propose du DMA-BUF et la négociation échoue
  (« target not found »).
- La source ne produit des images que quand l'écran change ; `keepalive-time` ré-émet la dernière après 300 ms,
  et la boucle HTTP renvoie l'image courante toutes les 2 s pour garder la connexion vivante.
