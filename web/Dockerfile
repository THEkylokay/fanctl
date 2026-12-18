# syntax=docker/dockerfile:1
# Image unique : l'interface Vue est compilée dans une première étape (Node), puis servie
# par le serveur Python (FastAPI/uvicorn). Aucune ressource chargée depuis un CDN.
# La logique matérielle (core.py/curves.py/settings.py/sensors.py) n'est PAS dupliquée ici :
# elle est copiée depuis ../app, la même source que l'app de bureau utilise.

# Contexte de build attendu : la RACINE du dépôt fanctl (voir ../docker-compose.yml,
# "build: {context: .., dockerfile: web/Dockerfile}") — pas web/ — pour pouvoir copier
# ../app sans en sortir.

# --- 1. Interface web ------------------------------------------------------------------
FROM node:22-alpine AS frontend
WORKDIR /build
COPY web/frontend/package.json web/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/frontend/ ./
RUN npm run build

# --- 2. Serveur -------------------------------------------------------------------------
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# dbus-send: the only way this image talks to the host's power-profiles-daemon
# / logind / systemd1 (power mode, lock/unlock, sleep-block — see core.py) —
# a tiny client binary, not the dbus daemon itself and not systemd.
# dconf-cli: same idea for the desktop session's own dconf (auto-lock-after-
# idle toggle), reached over a DIFFERENT bus than the other three (see
# core.py's _session_dconf). setpriv (util-linux) is what drops this
# container's root to the session's own uid for that one call — confirmed
# directly that the session bus just never replies to a root peer otherwise.
RUN apt-get update -qq \
 && apt-get install -y --no-install-recommends dbus-bin dconf-cli util-linux ddcutil libglib2.0-bin \
 && rm -rf /var/lib/apt/lists/*

COPY web/backend/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt && rm /tmp/requirements.txt

COPY web/backend/fanctl_web /app/fanctl_web
# La logique partagée avec l'app de bureau (jamais dupliquée, voir fanctl_core.py) :
COPY app/core.py app/curves.py app/settings.py app/sensors.py app/display.py app/windows.py /app/fanctl_core/
COPY --from=frontend /build/dist /app/static

# Tourne en root : c'est ce qui permet d'écrire dans /sys sans ré-implémenter la
# dance pkexec/helper de l'app de bureau (voir control.py et ../docker-compose.yml
# pour le détail des montages qui donnent accès au matériel réel).
WORKDIR /app
ENV PYTHONPATH=/app \
    FANCTL_STATIC_DIR=/app/static \
    FANCTL_CORE_DIR=/app/fanctl_core \
    XDG_CONFIG_HOME=/config
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)" || exit 1
CMD ["python3", "-m", "fanctl_web"]
