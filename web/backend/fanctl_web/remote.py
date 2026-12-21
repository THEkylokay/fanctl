"""Bureau à distance : vue en direct des écrans + contrôle souris/clavier depuis le navigateur.

Ce module ne capture rien lui-même : il parle au petit service HÔTE `fanctl-screen`
(web/screen-helper/, activé par socket systemd) à travers une socket unix que le conteneur voit
déjà (le dossier /run/user/<uid> est monté pour D-Bus). Aucun port réseau supplémentaire.

Trois verrous, du plus large au plus étroit :
1. connexion fanctl (cookie de session, comme tout le reste) ;
2. interrupteur « Bureau à distance » : DÉSACTIVÉ par défaut, mémorisé dans remote.json ;
   tant qu'il est coupé, aucune route ne répond et le service hôte n'est même pas réveillé ;
3. « contrôles » (souris/clavier) : à armer explicitement depuis l'interface en retapant le mot de
   passe fanctl, valable pour CETTE session de navigateur seulement, et désarmé après
   ARM_IDLE_S secondes sans entrée. La vue seule ne donne aucun pouvoir sur le PC.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path

log = logging.getLogger("fanctl_web.remote")

ARM_IDLE_S = 15 * 60
_MON_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")


class RemoteError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _socket_path() -> str:
    explicit = os.environ.get("FANCTL_SCREEN_SOCKET")
    if explicit:
        return explicit
    return "/run/user/%s/fanctl-screen.sock" % os.environ.get("FANCTL_SESSION_UID", "1000")


def _state_file() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", "/config")) / "fanctl" / "remote.json"


class RemoteScreen:
    def __init__(self) -> None:
        self.socket = _socket_path()
        self._armed: dict[str, float] = {}      # identifiant de session -> échéance d'inactivité
        try:
            self.enabled = bool(json.loads(_state_file().read_text()).get("enabled"))
        except (OSError, ValueError):
            self.enabled = False

    # --- interrupteurs ------------------------------------------------------------------------
    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if not enabled:
            self._armed.clear()
        try:
            f = _state_file()
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps({"enabled": enabled}))
            os.replace(tmp, f)
        except OSError as exc:
            log.warning("remote.json non enregistré : %s", exc)

    def arm(self, session_id: str) -> None:
        self._armed[session_id] = time.time() + ARM_IDLE_S

    def disarm(self, session_id: str) -> None:
        self._armed.pop(session_id, None)

    def is_armed(self, session_id: str) -> bool:
        exp = self._armed.get(session_id)
        if exp is None:
            return False
        if exp < time.time():
            self._armed.pop(session_id, None)
            return False
        return True

    def touch(self, session_id: str) -> None:
        if session_id in self._armed:
            self._armed[session_id] = time.time() + ARM_IDLE_S

    def snapshot(self, session_id: str) -> dict:
        return {"enabled": self.enabled, "armed": self.enabled and self.is_armed(session_id),
                "arm_idle_s": ARM_IDLE_S}

    def require_enabled(self) -> None:
        if not self.enabled:
            raise RemoteError("Bureau à distance désactivé", 403)

    @staticmethod
    def check_monitor(mon: str) -> str:
        if not _MON_RE.match(mon or ""):
            raise RemoteError("écran invalide")
        return mon

    # --- dialogue avec le service hôte --------------------------------------------------------
    async def _open(self, method: str, path: str, body: bytes | None = None):
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(self.socket), 5)
        except (OSError, asyncio.TimeoutError):
            raise RemoteError("Service hôte fanctl-screen injoignable (voir web/screen-helper/README.md)", 503)
        head = "%s %s HTTP/1.1\r\nHost: fanctl-screen\r\nConnection: close\r\n" % (method, path)
        if body is not None:
            head += "Content-Type: application/json\r\nContent-Length: %d\r\n" % len(body)
        writer.write(head.encode() + b"\r\n" + (body or b""))
        await writer.drain()
        raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 20)
        lines = raw.decode("latin-1").split("\r\n")
        status = int(lines[0].split()[1])
        headers = {}
        for line in lines[1:]:
            k, _, v = line.partition(":")
            if k:
                headers[k.strip().lower()] = v.strip()
        return reader, writer, status, headers

    async def request(self, method: str, path: str, payload: dict | None = None):
        body = json.dumps(payload).encode() if payload is not None else None
        reader, writer, status, headers = await self._open(method, path, body)
        try:
            length = int(headers.get("content-length", "0"))
            data = await asyncio.wait_for(reader.readexactly(length), 20) if length else b""
        finally:
            writer.close()
        try:
            obj = json.loads(data) if data else {}
        except ValueError:
            obj = {}
        if status >= 400:
            raise RemoteError(obj.get("error") or "erreur du service hôte (%d)" % status, 502 if status >= 500 else status)
        return obj

    async def frame(self, path: str):
        """Une image JPEG (mode « tirer ») : renvoie (statut, numéro de séquence, octets ou None)."""
        reader, writer, status, headers = await self._open("GET", path)
        try:
            length = int(headers.get("content-length", "0"))
            data = await asyncio.wait_for(reader.readexactly(length), 20) if length else b""
        finally:
            writer.close()
        if status >= 400:
            try:
                msg = json.loads(data).get("error") if data else None
            except ValueError:
                msg = None
            raise RemoteError(msg or "flux indisponible", 502 if status >= 500 else status)
        return status, headers.get("x-seq", "0"), data or None

    async def stream(self, path: str):
        """Ouvre un flux vidéo ; renvoie (content_type, générateur d'octets). Les erreurs HTTP arrivent AVANT le flux."""
        reader, writer, status, headers = await self._open("GET", path)
        if status >= 400:
            try:
                length = int(headers.get("content-length", "0"))
                data = await reader.readexactly(length) if length else b""
                msg = json.loads(data).get("error") if data else None
            except Exception:
                msg = None
            writer.close()
            raise RemoteError(msg or "flux indisponible", 502 if status >= 500 else status)

        async def gen():
            try:
                while self.enabled:
                    chunk = await reader.read(65536)
                    if not chunk:
                        break
                    yield chunk
            finally:
                writer.close()

        return headers.get("content-type", "application/octet-stream"), gen()
