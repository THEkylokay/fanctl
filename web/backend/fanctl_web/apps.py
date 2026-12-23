"""Applications « à la demande » : fanctl ne parle JAMAIS à Docker lui-même.

Il passe par le petit service hôte `fanctl-apps` (web/apps-helper/), à travers une socket unix que le conteneur
voit déjà (le dossier /run/user/<uid> est monté pour D-Bus). Ce service ne connaît qu'une liste blanche fixe
(le catalogue de l'hôte) et seulement trois gestes : démarrer, arrêter, lire l'état/le journal. Ici on se
contente de relayer, après avoir vérifié la forme de l'identifiant ; aucune commande n'est construite côté
conteneur, et `docker.sock` n'est monté nulle part.
"""

from __future__ import annotations

import asyncio
import json
import os
import re

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")


class AppsError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _socket_path() -> str:
    explicit = os.environ.get("FANCTL_APPS_SOCKET")
    if explicit:
        return explicit
    return "/run/user/%s/fanctl-apps.sock" % os.environ.get("FANCTL_SESSION_UID", "1000")


class AppsClient:
    def __init__(self) -> None:
        self.socket = _socket_path()

    @staticmethod
    def check_id(app_id: str) -> str:
        if not _ID_RE.match(app_id or ""):
            raise AppsError("identifiant d'appli invalide")
        return app_id

    async def request(self, method: str, path: str, timeout: float = 30) -> dict:
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(self.socket), 5)
        except (OSError, asyncio.TimeoutError):
            raise AppsError("Service hôte fanctl-apps injoignable (voir web/apps-helper/README.md)", 503)
        try:
            writer.write(("%s %s HTTP/1.1\r\nHost: fanctl-apps\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
                          % (method, path)).encode())
            await writer.drain()
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
            lines = raw.decode("latin-1").split("\r\n")
            status = int(lines[0].split()[1])
            length = 0
            for line in lines[1:]:
                k, _, v = line.partition(":")
                if k.strip().lower() == "content-length":
                    length = int(v.strip() or 0)
            data = await asyncio.wait_for(reader.readexactly(length), timeout) if length else b""
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ValueError, OSError):
            raise AppsError("réponse invalide du service fanctl-apps", 502)
        finally:
            writer.close()
        try:
            obj = json.loads(data) if data else {}
        except ValueError:
            obj = {}
        if status >= 400:
            raise AppsError(obj.get("error") or "erreur du service hôte (%d)" % status, 502 if status >= 500 else status)
        return obj

    async def list(self) -> dict:
        return await self.request("GET", "/apps")

    async def act(self, app_id: str, op: str) -> dict:
        if op not in ("start", "stop"):
            raise AppsError("opération inconnue")
        return await self.request("POST", "/apps/%s/%s" % (self.check_id(app_id), op), timeout=45)

    async def logs(self, app_id: str, lines: int = 80) -> dict:
        return await self.request("GET", "/apps/%s/logs?lines=%d" % (self.check_id(app_id), max(1, min(int(lines), 400))))
