#!/usr/bin/python3
"""fanctl-apps : petit service HÔTE qui démarre / arrête les applications « à la demande » du homelab.

Pourquoi un service sur l'hôte : fanctl-web est exposé au web (et tourne privilégié). Lui monter
`docker.sock` reviendrait à donner les droits root à quiconque franchit sa porte. À la place, ce service
(même schéma que `web/screen-helper/`) connaît une LISTE BLANCHE FIXE :

- les applications du catalogue (`~/.config/fanctl-apps/catalogue.json`, hors de tout dossier que fanctl peut
  écrire : fanctl ne peut donc pas ajouter une appli) ;
- pour chacune, uniquement : `docker compose up -d`, `docker compose stop`, état, journal ;
- chaque projet compose doit se trouver sous une racine autorisée (`/media/SSD4TB/ACEESH/common`,
  `/media/HDD/common`) ; l'identifiant de l'appli ne sert jamais à fabriquer une ligne de commande par
  concaténation (liste d'arguments, pas de shell).

Il n'écoute QUE sur une socket unix (`$XDG_RUNTIME_DIR/fanctl-apps.sock`, mode 0600), sans authentification
propre : c'est fanctl-web (connexion) qui garde la porte. Activation par socket (systemd) : il ne tourne que
lorsqu'on s'en sert et s'arrête seul après un moment d'inactivité (jamais pendant un démarrage/arrêt).

API (HTTP/1.1 sur la socket) :
  GET  /apps                  catalogue + état de chaque appli
  GET  /apps/<id>             une appli
  GET  /apps/<id>/logs?lines=40
  POST /apps/<id>/start       démarre (asynchrone : l'état passe par « starting » jusqu'au healthcheck)
  POST /apps/<id>/stop        arrête (asynchrone)

États : stopped | starting | running | stopping | error (+ `error` et `log` : extrait du journal).
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

log = logging.getLogger("fanctl_apps")

IDLE_EXIT_S = int(os.environ.get("FANCTL_APPS_IDLE_S", "180"))
DEFAULT_START_TIMEOUT_S = 300
STOP_TIMEOUT_S = 40            # `docker stop -t` : au-delà, SIGKILL
ALLOWED_ROOTS = [r for r in os.environ.get(
    "FANCTL_APPS_ROOTS", "/media/SSD4TB/ACEESH/common:/media/HDD/common").split(":") if r]
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")      # nom de fichier compose, dans le dossier du projet
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
LOG_CHARS = 4000


def _config_dir() -> Path:
    return Path(os.environ.get("FANCTL_APPS_CONFIG") or Path.home() / ".config" / "fanctl-apps")


def _state_file() -> Path:
    base = os.environ.get("FANCTL_APPS_STATE") or Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "fanctl-apps"
    return Path(base) / "last.json"


# --- catalogue ---------------------------------------------------------------------------------------
class App:
    def __init__(self, raw: dict) -> None:
        def s(key, default="", maxlen=120):
            v = raw.get(key, default)
            if not isinstance(v, str) or len(v) > maxlen:
                raise ValueError("%s invalide" % key)
            return v

        self.id = s("id")
        if not ID_RE.match(self.id):
            raise ValueError("id invalide : %r" % self.id)
        self.name = s("name") or self.id
        self.icon = s("icon", "📦", 16)
        self.group = s("group", "autres", 40)
        self.url = s("url", "", 300)
        if self.url and not re.match(r"^https?://", self.url):
            raise ValueError("url invalide")
        self.url_name = s("url_name", "", 300)       # adresse par nom (proxy) : https://<host>.aceesh/
        if self.url_name and not re.match(r"^https://[a-z0-9.-]+(:\d+)?/", self.url_name):
            raise ValueError("url_name invalide")
        self.description = s("description", "", 300)
        self.gpu_group = raw.get("gpu_group") or None
        if self.gpu_group is not None and not (isinstance(self.gpu_group, str) and ID_RE.match(self.gpu_group)):
            raise ValueError("gpu_group invalide")
        self.start_timeout_s = int(raw.get("start_timeout_s", DEFAULT_START_TIMEOUT_S))
        self.control = bool(raw.get("control", True))
        health = raw.get("health") or {}
        self.health_url = health.get("url") if isinstance(health, dict) else None
        if self.health_url is not None:
            u = urlparse(self.health_url)
            if u.scheme not in ("http", "https") or ("[%s]" % u.hostname if ":" in (u.hostname or "") else u.hostname) not in LOOPBACK_HOSTS:
                raise ValueError("health.url doit viser 127.0.0.1")
        comp = raw.get("compose")
        if not isinstance(comp, dict):
            raise ValueError("compose manquant")
        self.project = comp.get("project")
        if not isinstance(self.project, str) or not PROJECT_RE.match(self.project):
            raise ValueError("compose.project invalide")
        directory = os.path.realpath(str(comp.get("dir", "")))
        if not any(directory == r or directory.startswith(os.path.realpath(r) + os.sep) for r in ALLOWED_ROOTS):
            raise ValueError("dossier hors des racines autorisées : %s" % directory)
        self.dir = directory
        files = comp.get("files") or ["compose.yaml"]
        if not isinstance(files, list) or not files or not all(isinstance(f, str) and FILE_RE.match(f) for f in files):
            raise ValueError("compose.files invalide")
        for f in files:
            if not os.path.isfile(os.path.join(directory, f)):
                raise ValueError("fichier compose introuvable : %s" % f)
        self.files = files

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "icon": self.icon, "group": self.group, "url": self.url, "url_name": self.url_name,
                "description": self.description, "gpu": bool(self.gpu_group), "control": self.control}

    def compose_cmd(self, *args: str) -> list[str]:
        cmd = ["docker", "compose", "-p", self.project, "--project-directory", self.dir]
        for f in self.files:
            cmd += ["-f", os.path.join(self.dir, f)]
        return cmd + list(args)


def load_catalogue() -> tuple[dict[str, App], list[dict]]:
    path = _config_dir() / "catalogue.json"
    apps: dict[str, App] = {}
    invalid: list[dict] = []
    try:
        raw = json.loads(path.read_text())
        entries = raw["apps"]
        if not isinstance(entries, list):
            raise ValueError("« apps » doit être une liste")
    except FileNotFoundError:
        return apps, [{"id": "?", "error": "catalogue introuvable : %s" % path}]
    except (OSError, ValueError, KeyError) as exc:
        return apps, [{"id": "?", "error": "catalogue illisible : %s" % exc}]
    for e in entries:
        try:
            app = App(e)
            if app.id in apps:
                raise ValueError("id en double")
            if any(a.project == app.project for a in apps.values()):
                raise ValueError("projet compose en double")
            apps[app.id] = app
        except (ValueError, TypeError) as exc:
            invalid.append({"id": str(e.get("id", "?")) if isinstance(e, dict) else "?", "error": str(exc)})
    return apps, invalid


# --- état (fonction pure : testée sans Docker) -----------------------------------------------------------
_HEALTH_RE = re.compile(r"\((healthy|unhealthy|health: starting)\)")
_EXIT_RE = re.compile(r"^Exited \((-?\d+)\)")


def parse_container(name: str, state: str, status: str) -> dict:
    h = _HEALTH_RE.search(status)
    m = _EXIT_RE.match(status)
    return {"name": name, "state": state, "status": status,
            "health": {"healthy": "healthy", "unhealthy": "unhealthy", "health: starting": "starting"}[h.group(1)] if h else None,
            "exit": int(m.group(1)) if m else None}


def compute_state(containers: list[dict], op: dict | None, last: dict | None, probe_ok: bool | None,
                  now: float, start_timeout: int) -> tuple[str, str | None]:
    """(état, message d'erreur). `op` : opération en cours ; `last` : dernière opération terminée
    ({op, ok, ts, msg}) ; `probe_ok` : réponse de la sonde HTTP (None = pas de sonde ou pas encore utile)."""
    if op:
        return ("starting" if op["op"] == "start" else "stopping"), None
    if last and not last.get("ok"):
        return "error", last.get("msg") or ("échec de l'opération « %s »" % last.get("op"))
    running = [c for c in containers if c["state"] == "running"]
    restarting = [c for c in containers if c["state"] == "restarting"]
    started_by_us = bool(last and last.get("op") == "start")
    # 143 = SIGTERM : arrêt voulu (docker stop / compose stop lancé hors de fanctl), pas un plantage. 137 (SIGKILL, OOM) reste une erreur.
    crashed = [c for c in containers if c["state"] == "exited" and c["exit"] not in (None, 0, 143)]
    if restarting:
        return "error", "%s redémarre en boucle" % restarting[0]["name"]
    if not running:
        if started_by_us and crashed:
            return "error", "%s s'est arrêté (code %s)" % (crashed[0]["name"], crashed[0]["exit"])
        return "stopped", None
    if started_by_us and crashed:
        return "error", "%s s'est arrêté (code %s)" % (crashed[0]["name"], crashed[0]["exit"])
    for c in running:
        if c["health"] == "unhealthy":
            return "error", "%s ne répond plus (healthcheck en échec)" % c["name"]
    waiting = any(c["health"] == "starting" for c in running) or probe_ok is False
    if waiting:
        if started_by_us and now - last["ts"] > start_timeout:
            return "error", "pas prêt après %d s" % start_timeout
        return "starting", None
    return "running", None


# --- pilotage Docker -----------------------------------------------------------------------------------
def _run(cmd: list[str], cwd: str | None = None, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


class Manager:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.ops: dict[str, dict] = {}
        self.last: dict[str, dict] = {}
        try:
            self.last = json.loads(_state_file().read_text())
        except (OSError, ValueError):
            pass

    def busy(self) -> bool:
        with self.lock:
            return bool(self.ops)

    def _save(self) -> None:
        try:
            f = _state_file()
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.last))
            os.replace(tmp, f)
        except OSError as exc:
            log.warning("état non enregistré : %s", exc)

    @staticmethod
    def containers_by_project() -> dict[str, list[dict]]:
        r = _run(["docker", "ps", "-a", "--filter", "label=com.docker.compose.project", "--format",
                  '{{.Label "com.docker.compose.project"}}\t{{.Names}}\t{{.State}}\t{{.Status}}'])
        if r.returncode != 0:
            raise RuntimeError("docker : %s" % (r.stderr.strip() or "échec"))
        out: dict[str, list[dict]] = {}
        for line in r.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) == 4:
                out.setdefault(parts[0], []).append(parse_container(parts[1], parts[2], parts[3]))
        return out

    @staticmethod
    def probe(url: str) -> bool:
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                return resp.status < 500
        except urllib.error.HTTPError as exc:
            return exc.code < 500
        except Exception:
            return False

    def logs(self, app: App, lines: int = 40) -> str:
        r = _run(app.compose_cmd("logs", "--no-color", "--tail", str(max(1, min(lines, 400)))), cwd=app.dir, timeout=20)
        text = (r.stdout + r.stderr).strip()
        return text[-LOG_CHARS:]

    def status(self, app: App, by_project: dict[str, list[dict]] | None = None) -> dict:
        by_project = by_project if by_project is not None else self.containers_by_project()
        cs = by_project.get(app.project, [])
        with self.lock:
            op, last = self.ops.get(app.id), self.last.get(app.id)
        probe_ok = None
        running = [c for c in cs if c["state"] == "running"]
        if app.health_url and not op and running and all(c["health"] in (None, "healthy") for c in running):
            probe_ok = self.probe(app.health_url)
        state, err = compute_state(cs, op, last, probe_ok, time.time(), app.start_timeout_s)
        out = {**app.public(), "state": state, "error": err,
               "containers": [{"name": c["name"], "state": c["state"], "health": c["health"]} for c in cs]}
        if state == "error":
            try:
                out["log"] = self.logs(app)
            except Exception as exc:                 # le journal est un bonus
                out["log"] = "(journal indisponible : %s)" % exc
        return out

    def list(self) -> dict:
        apps, invalid = load_catalogue()
        by_project = self.containers_by_project()
        return {"apps": [self.status(a, by_project) for a in apps.values()], "invalid": invalid}

    # --- start / stop -----------------------------------------------------------------------------
    def _gpu_conflict(self, app: App, apps: dict[str, App]) -> str | None:
        if not app.gpu_group:
            return None
        by_project = self.containers_by_project()
        for other in apps.values():
            if other.id != app.id and other.gpu_group == app.gpu_group:
                st = self.status(other, by_project)["state"]
                if st in ("starting", "running", "stopping"):
                    return "%s utilise déjà le GPU (groupe « %s ») : arrête-le d'abord" % (other.name, app.gpu_group)
        return None

    def request(self, app: App, op: str, apps: dict[str, App]) -> tuple[int, dict]:
        with self.lock:
            if app.id in self.ops:
                if self.ops[app.id]["op"] == op:
                    return 202, self.status(app)
                return 409, {"error": "une opération « %s » est déjà en cours" % self.ops[app.id]["op"]}
            if not app.control:
                return 403, {"error": "cette appli n'est pas pilotable"}
            current = self.status(app)["state"]
            if op == "start":
                if current == "running" or current == "starting":
                    return 202, self.status(app)
                conflict = self._gpu_conflict(app, apps)
                if conflict:
                    return 409, {"error": conflict}
            elif op == "stop" and current == "stopped":
                return 202, self.status(app)
            self.ops[app.id] = {"op": op, "t0": time.time()}
        threading.Thread(target=self._do, args=(app, op), daemon=True, name="op-%s" % app.id).start()
        return 202, self.status(app)

    def _do(self, app: App, op: str) -> None:
        ok, msg = True, None
        try:
            if op == "start":
                r = _run(app.compose_cmd("up", "-d"), cwd=app.dir, timeout=1800)
            else:
                r = _run(app.compose_cmd("stop", "-t", str(STOP_TIMEOUT_S)), cwd=app.dir, timeout=STOP_TIMEOUT_S * 4 + 30)
            if r.returncode != 0:
                ok, msg = False, ((r.stderr or r.stdout).strip()[-600:] or "code %d" % r.returncode)
        except Exception as exc:
            ok, msg = False, "%s" % exc
        log.info("%s %s : %s", op, app.id, "ok" if ok else msg)
        with self.lock:
            self.ops.pop(app.id, None)
            self.last[app.id] = {"op": op, "ok": ok, "ts": time.time(), "msg": msg}
            self._save()


manager = Manager()
last_activity = time.time()


# --- HTTP sur la socket unix ------------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "fanctl-apps"

    def log_message(self, fmt, *args):
        pass

    def address_string(self):
        return "unix"

    def _json(self, data, status=200):
        body = json.dumps(data, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _route(self, method: str):
        global last_activity
        last_activity = time.time()
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        parts = [p for p in u.path.split("/") if p]
        try:
            if method == "POST":
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(min(length, 10_000))     # pas de corps utile : on le jette
            if parts == ["apps"] and method == "GET":
                return self._json(manager.list())
            if len(parts) >= 2 and parts[0] == "apps":
                apps, _invalid = load_catalogue()
                app = apps.get(parts[1])
                if app is None:
                    return self._json({"error": "appli inconnue"}, 404)
                if len(parts) == 2 and method == "GET":
                    return self._json(manager.status(app))
                if len(parts) == 3 and parts[2] == "logs" and method == "GET":
                    try:
                        lines = int(q.get("lines", "40"))
                    except ValueError:
                        lines = 40
                    return self._json({"log": manager.logs(app, lines)})
                if len(parts) == 3 and parts[2] in ("start", "stop") and method == "POST":
                    status, body = manager.request(app, parts[2], apps)
                    return self._json(body, status)
            self._json({"error": "not found"}, 404)
        except (BrokenPipeError, ConnectionResetError):
            raise
        except subprocess.TimeoutExpired:
            self._json({"error": "docker ne répond pas"}, 504)
        except RuntimeError as exc:
            self._json({"error": str(exc)}, 503)
        except Exception as exc:
            log.exception("%s %s", method, self.path)
            self._json({"error": str(exc)}, 500)

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")


class UnixServer(socketserver.ThreadingMixIn, HTTPServer):
    address_family = socket.AF_UNIX
    daemon_threads = True

    def __init__(self, sock: socket.socket):
        socketserver.BaseServer.__init__(self, sock.getsockname(), Handler)
        self.socket = sock

    def server_bind(self):
        pass

    def server_activate(self):
        pass

    def get_request(self):
        conn, _ = self.socket.accept()
        return conn, ("unix", 0)

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if not isinstance(exc, (BrokenPipeError, ConnectionResetError)):
            log.exception("erreur de connexion")


def listening_socket() -> socket.socket:
    """Socket fournie par systemd (LISTEN_FDS) ou, à défaut, créée ici (lancement à la main, pour les tests)."""
    if os.environ.get("LISTEN_PID") == str(os.getpid()) and int(os.environ.get("LISTEN_FDS", "0")) >= 1:
        return socket.socket(fileno=3)
    path = os.environ.get("FANCTL_APPS_SOCKET") or os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "fanctl-apps.sock")
    if os.path.exists(path):
        os.unlink(path)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        s.bind(path)
    finally:
        os.umask(old)
    s.listen(16)
    log.info("à l'écoute sur %s", path)
    return s


def main() -> None:
    logging.basicConfig(level=os.environ.get("FANCTL_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    server = UnixServer(listening_socket())
    threading.Thread(target=server.serve_forever, daemon=True, name="http").start()
    while True:
        time.sleep(1)
        if not manager.busy() and time.time() - last_activity > IDLE_EXIT_S:
            log.info("inactif depuis %ds : arrêt", IDLE_EXIT_S)
            break


if __name__ == "__main__":
    main()
