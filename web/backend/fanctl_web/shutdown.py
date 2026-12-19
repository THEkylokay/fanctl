"""Arrêt propre du PC, immédiat ou programmé une fois (jusqu'à 5 jours à l'avance).

Séquence :
  1. vérification préalable : OBS tourne-t-il ? Son WebSocket répond-il ? (sinon on s'arrête là,
     SANS rien fermer, sauf si l'utilisateur force) ;
  2. en parallèle : OBS (arrêt des enregistrements / du stream, attente que les fichiers soient
     finalisés — 10 min maximum —, puis fermeture normale) et toutes les autres applis (SIGTERM,
     puis SIGKILL si elles traînent) ;
  3. compte à rebours de 10 s (annulable), puis extinction par logind.

Pourquoi le WebSocket d'OBS : un OBS qui enregistre ignore SIGTERM (il attend une confirmation de
fermeture à l'écran), et un SIGKILL le laisse en état « arrêt anormal ». Seule l'API WebSocket permet
de stopper un enregistrement proprement ET de savoir quand le fichier est terminé.

Les processus de l'hôte sont vus grâce à `pid: host` dans docker-compose.yml.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import signal
import time

from . import fanctl_core  # noqa: F401  (sets up sys.path, see that module)
import core
import settings

log = logging.getLogger("fanctl.shutdown")

MAX_DAYS_AHEAD = 5
MIN_SECONDS_AHEAD = 30
MISSED_GRACE_S = 300          # un événement manqué de plus de 5 min (conteneur arrêté) est abandonné
OBS_STOP_TIMEOUT_S = 600      # 10 min pour finaliser un enregistrement, ensuite « tant pis »
OBS_QUIT_TIMEOUT_S = 60       # temps laissé à OBS pour se fermer une fois plus rien ne tourne
TERM_GRACE_S = 10             # SIGTERM -> SIGKILL pour les applis « brutales »
FINAL_COUNTDOWN_S = 10
SCHEDULER_TICK_S = 2
SCAN_TTL_S = 4

SCHEDULE_PATH = os.path.join(settings.CONFIG_DIR, "shutdown.json")

# Applis à fermer. `exe_prefix` : chemin de l'exécutable (préfixe), tel que /proc/<pid>/exe le donne.
# mode "obs" = arrêt doux via WebSocket ; "kill" = SIGTERM puis SIGKILL.
DEFAULT_APPS = [
    {"id": "obs", "label": "OBS", "mode": "obs", "exe_prefix": ["/usr/local/bin/obs", "/usr/bin/obs"]},
    {"id": "chrome", "label": "Chrome", "mode": "kill", "exe_prefix": ["/opt/google/chrome/"]},
    {"id": "brave", "label": "Brave", "mode": "kill", "exe_prefix": ["/opt/brave.com/brave/"]},
]


class ShutdownError(Exception):
    """Message sûr à montrer à l'utilisateur."""


class Blocked(Exception):
    """La séquence ne peut pas démarrer sans risque (message affiché, bouton « forcer » proposé)."""


# --------------------------------------------------------------------------------------------
# Processus de l'hôte
# --------------------------------------------------------------------------------------------
def _proc_state(pid: int) -> str | None:
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return None


def scan_processes(apps: list[dict], uid: int) -> dict[str, list[int]]:
    """{app id: [pid, ...]} des processus vivants de l'utilisateur `uid` correspondant à chaque appli."""
    found: dict[str, list[int]] = {a["id"]: [] for a in apps}
    me = os.getpid()
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == me:
            continue
        try:
            if os.stat("/proc/%d" % pid).st_uid != uid:
                continue
            exe = os.readlink("/proc/%d/exe" % pid)
        except OSError:
            continue
        if exe.endswith(" (deleted)"):
            exe = exe[:-10]
        for a in apps:
            if any(exe == p or (p.endswith("/") and exe.startswith(p)) for p in a["exe_prefix"]):
                if _proc_state(pid) not in (None, "Z", "X"):
                    found[a["id"]].append(pid)
                break
    return found


def _alive(pids: list[int]) -> list[int]:
    return [p for p in pids if _proc_state(p) not in (None, "Z", "X")]


def _signal_all(pids: list[int], sig: int) -> None:
    for p in pids:
        try:
            os.kill(p, sig)
        except ProcessLookupError:
            pass
        except PermissionError:
            log.warning("pas le droit de signaler le pid %d", p)


# --------------------------------------------------------------------------------------------
# Client minimal obs-websocket v5
# --------------------------------------------------------------------------------------------
class ObsWs:
    def __init__(self, ws) -> None:
        self._ws = ws
        self._n = 0

    @classmethod
    async def connect(cls, host: str, port: int, password: str) -> "ObsWs":
        try:
            from websockets.asyncio.client import connect
        except ImportError as exc:
            raise ShutdownError("bibliothèque websockets absente du serveur") from exc
        try:
            ws = await connect("ws://%s:%d" % (host, port), subprotocols=["obswebsocket.json"],
                               open_timeout=5, close_timeout=3, max_size=2 ** 22)
        except Exception as exc:  # noqa: BLE001
            raise ShutdownError("WebSocket d'OBS injoignable (%s:%d) : %s" % (host, port, exc)) from exc
        obs = cls(ws)
        try:
            hello = json.loads(await asyncio.wait_for(ws.recv(), 5))
            ident: dict = {"rpcVersion": 1, "eventSubscriptions": 0}
            auth = hello["d"].get("authentication")
            if auth:
                if not password:
                    raise ShutdownError("OBS demande un mot de passe WebSocket : renseigne OBS_WS_PASSWORD dans web/.env")
                secret = base64.b64encode(hashlib.sha256((password + auth["salt"]).encode()).digest()).decode()
                ident["authentication"] = base64.b64encode(
                    hashlib.sha256((secret + auth["challenge"]).encode()).digest()).decode()
            await ws.send(json.dumps({"op": 1, "d": ident}))
            reply = json.loads(await asyncio.wait_for(ws.recv(), 5))
            if reply.get("op") != 2:
                raise ShutdownError("OBS a refusé la connexion WebSocket")
        except ShutdownError:
            await obs.close()
            raise
        except Exception as exc:  # noqa: BLE001  (mauvais mot de passe => fermeture 4009, etc.)
            await obs.close()
            raise ShutdownError("connexion WebSocket à OBS refusée (mot de passe ?) : %s" % exc) from exc
        return obs

    async def request(self, rtype: str, data: dict | None = None, timeout: float = 15) -> dict:
        self._n += 1
        rid = "fanctl-%d" % self._n
        msg = {"requestType": rtype, "requestId": rid}
        if data:
            msg["requestData"] = data
        await self._ws.send(json.dumps({"op": 6, "d": msg}))
        deadline = time.monotonic() + timeout
        while True:
            raw = await asyncio.wait_for(self._ws.recv(), max(0.1, deadline - time.monotonic()))
            m = json.loads(raw)
            if m.get("op") == 7 and m["d"].get("requestId") == rid:
                st = m["d"].get("requestStatus", {})
                if not st.get("result"):
                    raise ShutdownError("OBS %s : %s" % (rtype, st.get("comment") or st.get("code")))
                return m["d"].get("responseData") or {}

    async def active_outputs(self) -> dict[str, bool]:
        """{record, stream, replay, vcam} : ce qui tourne actuellement."""
        out = {}
        for key, rtype in (("record", "GetRecordStatus"), ("stream", "GetStreamStatus"),
                           ("replay", "GetReplayBufferStatus"), ("vcam", "GetVirtualCamStatus")):
            try:
                out[key] = bool((await self.request(rtype))["outputActive"])
            except (ShutdownError, KeyError, asyncio.TimeoutError):
                out[key] = False  # pas de tampon de relecture configuré, etc.
        return out

    async def close(self) -> None:
        try:
            await self._ws.close()
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------------------------
# Gestionnaire
# --------------------------------------------------------------------------------------------
class ShutdownManager:
    def __init__(self, apps: list[dict] | None = None, *, uid: int | None = None,
                 obs_host: str | None = None, obs_port: int | None = None,
                 obs_password: str | None = None, dry_run: bool | None = None,
                 path: str = SCHEDULE_PATH, clock=time.time) -> None:
        self.apps = apps or DEFAULT_APPS
        self.uid = int(os.environ.get("FANCTL_SESSION_UID", "1000")) if uid is None else uid
        self.obs_host = obs_host or os.environ.get("OBS_WS_HOST", "host.docker.internal")
        self.obs_port = obs_port or int(os.environ.get("OBS_WS_PORT", "4455"))
        self.obs_password = os.environ.get("OBS_WS_PASSWORD", "") if obs_password is None else obs_password
        self.dry_run = (os.environ.get("FANCTL_SHUTDOWN_DRY_RUN", "") not in ("", "0", "false")) \
            if dry_run is None else dry_run
        self.obs_stop_timeout = OBS_STOP_TIMEOUT_S
        self.final_countdown = FINAL_COUNTDOWN_S
        self._path = path
        self._now = clock
        self._schedule: dict | None = None
        self._last_event: str | None = None
        self._run: dict = {"phase": "idle", "steps": [], "message": None, "can_force": False,
                           "source": None, "countdown_until": None, "started": None}
        self._task: asyncio.Task | None = None
        self._sched_task: asyncio.Task | None = None
        self._scan_cache: tuple[float, dict] | None = None
        self._load()

    # -- persistance du rendez-vous -----------------------------------------------------------
    def _load(self) -> None:
        try:
            with open(self._path) as f:
                data = json.load(f)
            at = float(data["schedule"]["at"])
            if self._now() - at > MISSED_GRACE_S:
                self._last_event = "Arrêt programmé manqué (le serveur ne tournait pas à l'heure prévue)"
            else:
                self._schedule = {"at": at, "created": float(data["schedule"].get("created", at))}
        except (OSError, ValueError, KeyError, TypeError):
            self._schedule = None

    def _save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            tmp = self._path + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"schedule": self._schedule}, f)
            os.replace(tmp, self._path)
        except OSError as exc:
            log.warning("shutdown schedule not saved: %s", exc)

    # -- cycle de vie ------------------------------------------------------------------------
    def start(self) -> None:
        self._sched_task = asyncio.create_task(self._scheduler())

    async def stop(self) -> None:
        for t in (self._sched_task, self._task):
            if t is not None:
                t.cancel()

    async def _scheduler(self) -> None:
        try:
            while True:
                await asyncio.sleep(SCHEDULER_TICK_S)
                sch = self._schedule
                if sch and self._now() >= sch["at"] and not self.running:
                    self._schedule = None
                    self._save()
                    log.info("arrêt programmé : démarrage de la séquence")
                    self._launch("scheduled", force=False)
        except asyncio.CancelledError:
            return

    # -- API publique ------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def schedule(self, at: float) -> dict:
        now = self._now()
        if not isinstance(at, (int, float)) or isinstance(at, bool):
            raise ShutdownError("heure invalide")
        if at < now + MIN_SECONDS_AHEAD:
            raise ShutdownError("l'heure choisie est déjà passée (ou dans moins de 30 s)")
        if at > now + MAX_DAYS_AHEAD * 86400:
            raise ShutdownError("au plus %d jours à l'avance" % MAX_DAYS_AHEAD)
        self._schedule = {"at": float(at), "created": now}
        self._last_event = None
        self._save()
        return self._schedule

    def unschedule(self) -> None:
        self._schedule = None
        self._save()

    def begin(self, force: bool = False) -> None:
        if self.running:
            raise ShutdownError("un arrêt est déjà en cours")
        self._last_event = None
        self._launch("manual", force)

    def cancel(self) -> None:
        if not self.running:
            raise ShutdownError("aucun arrêt en cours")
        if self._run["phase"] == "poweroff":
            raise ShutdownError("trop tard : l'extinction est lancée")
        self._task.cancel()

    def dismiss(self) -> None:
        """Efface un résultat terminé (erreur / annulé) de l'écran."""
        if not self.running:
            self._reset_run()

    def scan(self, fresh: bool = False) -> dict:
        now = time.monotonic()
        if fresh or self._scan_cache is None or now - self._scan_cache[0] > SCAN_TTL_S:
            try:
                self._scan_cache = (now, scan_processes(self.apps, self.uid))
            except OSError:
                self._scan_cache = (now, {a["id"]: [] for a in self.apps})
        return self._scan_cache[1]

    def snapshot(self) -> dict:
        found = self.scan()
        run = dict(self._run)
        if run["countdown_until"]:
            run["countdown"] = max(0, int(round(run["countdown_until"] - self._now())))
        run.pop("countdown_until", None)
        sch = self._schedule
        return {
            "apps": [{"id": a["id"], "label": a["label"], "running": len(found[a["id"]])} for a in self.apps],
            "schedule": ({"at": sch["at"]} if sch else None),
            "max_days": MAX_DAYS_AHEAD,
            "run": run,
            "last_event": self._last_event,
            "dry_run": self.dry_run,
            "obs_configured": bool(self.obs_password),
        }

    # -- séquence ----------------------------------------------------------------------------
    def _reset_run(self) -> None:
        self._run = {"phase": "idle", "steps": [], "message": None, "can_force": False,
                     "source": None, "countdown_until": None, "started": None}

    def _launch(self, source: str, force: bool) -> None:
        self._reset_run()
        self._run.update(phase="running", source=source, started=self._now())
        self._task = asyncio.create_task(self._sequence(force))

    def _step(self, sid: str, label: str, status: str = "pending", detail: str = "") -> dict:
        step = {"id": sid, "label": label, "status": status, "detail": detail}
        self._run["steps"].append(step)
        return step

    @staticmethod
    def _set(step: dict, status: str, detail: str | None = None) -> None:
        step["status"] = status
        if detail is not None:
            step["detail"] = detail

    async def _sequence(self, force: bool) -> None:
        try:
            self._scan_cache = None
            found = self.scan(fresh=True)
            obs_app = next((a for a in self.apps if a["mode"] == "obs"), None)
            kill_apps = [a for a in self.apps if a["mode"] == "kill"]

            obs_ws: ObsWs | None = None
            obs_degraded = False
            if obs_app and found[obs_app["id"]]:
                try:
                    obs_ws = await ObsWs.connect(self.obs_host, self.obs_port, self.obs_password)
                except ShutdownError as exc:
                    if not force:
                        self._run.update(phase="error", can_force=True, message=(
                            "OBS tourne mais je ne peux pas lui parler (%s). Rien n'a été fermé : "
                            "je ne peux pas savoir s'il enregistre. Tu peux forcer : OBS sera alors "
                            "coupé sans précaution." % exc))
                        return
                    obs_degraded = True
                    log.warning("OBS sans WebSocket, arrêt forcé : %s", exc)

            steps: list[asyncio.Future] = []
            if obs_app and found[obs_app["id"]]:
                st = self._step("obs", obs_app["label"], "running", "vérification…")
                steps.append(self._obs_branch(obs_app, obs_ws, st, obs_degraded))
            for a in kill_apps:
                if found[a["id"]]:
                    st = self._step(a["id"], a["label"], "running", "fermeture…")
                    steps.append(self._kill_branch(a, st))
                else:
                    self._step(a["id"], a["label"], "skipped", "ne tourne pas")
            if obs_app and not found[obs_app["id"]]:
                self._step("obs", obs_app["label"], "skipped", "ne tourne pas")
            await asyncio.gather(*steps)

            # Dernière vérification : plus rien de la liste ne doit tourner.
            rescan = self.scan(fresh=True)
            left = {a["label"]: len(rescan[a["id"]]) for a in self.apps if rescan[a["id"]]}
            if left:
                log.warning("encore actifs au moment d'éteindre : %s", left)

            self._run.update(phase="countdown", countdown_until=self._now() + self.final_countdown)
            await asyncio.sleep(self.final_countdown)
            self._run.update(phase="poweroff", countdown_until=None)
            if self.dry_run:
                self._run.update(phase="done", message="Simulation : tout est fermé, le PC n'a PAS été éteint (mode test).")
                return
            await asyncio.to_thread(
                core._dbus_call, "org.freedesktop.login1", "/org/freedesktop/login1",
                "org.freedesktop.login1.Manager.PowerOff", "boolean:false", timeout=15)
            self._run["message"] = "Extinction en cours…"
        except asyncio.CancelledError:
            self._run.update(phase="cancelled", countdown_until=None,
                             message="Arrêt annulé. Les applis déjà fermées le restent.")
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("séquence d'arrêt en échec")
            self._run.update(phase="error", countdown_until=None, can_force=False,
                             message="Extinction impossible : %s" % exc)
        finally:
            if obs_ws is not None:
                await obs_ws.close()

    async def _obs_branch(self, app: dict, ws: ObsWs | None, step: dict, degraded: bool) -> None:
        t0 = time.monotonic()
        try:
            if ws is not None:
                active = await ws.active_outputs()
                labels = {"record": "enregistrement", "stream": "stream", "replay": "tampon de relecture",
                          "vcam": "caméra virtuelle"}
                todo = [k for k, v in active.items() if v]
                if todo:
                    self._set(step, "running", "arrêt : " + ", ".join(labels[k] for k in todo))
                    requests = {"record": "StopRecord", "stream": "StopStream",
                                "replay": "StopReplayBuffer", "vcam": "StopVirtualCam"}
                    for k in todo:
                        try:
                            await ws.request(requests[k])
                        except ShutdownError as exc:
                            log.warning("OBS %s: %s", requests[k], exc)
                    # Attente que tout soit réellement arrêté (fichiers finalisés).
                    while True:
                        now_active = await ws.active_outputs()
                        pending = [k for k in todo if now_active.get(k)]
                        if not pending:
                            break
                        waited = time.monotonic() - t0
                        if waited > self.obs_stop_timeout:
                            self._set(step, "running", "délai de %d min dépassé, tant pis : fermeture quand même"
                                      % (self.obs_stop_timeout // 60))
                            break
                        self._set(step, "running", "finalisation de %s… %d s"
                                  % (", ".join(labels[k] for k in pending), waited))
                        await asyncio.sleep(1.5)
                await ws.close()
            self._set(step, "running", "fermeture d'OBS…")
            await self._terminate(app, grace=OBS_QUIT_TIMEOUT_S, label="OBS")
            self._set(step, "done", "arrêté proprement" if not degraded else "fermé (sans précaution, forcé)")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._set(step, "error", str(exc))

    async def _kill_branch(self, app: dict, step: dict) -> None:
        try:
            await self._terminate(app, grace=TERM_GRACE_S, label=app["label"])
            self._set(step, "done", "fermé")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._set(step, "error", str(exc))

    async def _terminate(self, app: dict, grace: float, label: str) -> None:
        """SIGTERM à tous les processus de l'appli, SIGKILL pour ceux qui restent après `grace` s."""
        pids = self.scan(fresh=True)[app["id"]]
        if not pids:
            return
        _signal_all(pids, signal.SIGTERM)
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            if not _alive(pids):
                return
        left = _alive(pids)
        if left:
            log.warning("%s : %d processus ignorent SIGTERM, SIGKILL", label, len(left))
            _signal_all(left, signal.SIGKILL)
            for _ in range(20):
                await asyncio.sleep(0.25)
                if not _alive(left):
                    return
            raise ShutdownError("%s refuse de s'arrêter" % label)
