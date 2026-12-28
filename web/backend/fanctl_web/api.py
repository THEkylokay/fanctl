"""API HTTP (FastAPI) + service de l'interface web compilée.

Toutes les routes métier sont sous /api. L'interface (Vue, compilée) est
servie depuis FANCTL_STATIC_DIR. Pas de page de documentation interactive
(elle chargerait des ressources, et personne d'autre que l'opérateur n'a
besoin de cette API).

Sécurité :
- tout est derrière AuthMiddleware (voir auth.py) sauf /login et /api/health ;
- en-têtes de sécurité stricts (CSP limitée à l'origine du site, pas d'iframe) ;
- le mode d'énergie "performance" n'est accepté nulle part (voir core.POWER_MODES) ;
- toutes les écritures matérielles passent par core.plan_writes, la même
  liste blanche que l'app de bureau — cette API ne choisit jamais elle-même
  un chemin sysfs à écrire.
"""

from __future__ import annotations

import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .apps import AppsClient, AppsError
from .auth import COOKIE, SESSION_DAYS, Auth, AuthMiddleware, client_ip, parse_form, session_cookie
from . import fanctl_core  # noqa: F401
import windows
from .control import ControlError, FanController
from .events import EventBus
from .remote import RemoteError, RemoteScreen
from .shutdown import ShutdownError, ShutdownManager

log = logging.getLogger("fanctl_web.api")

STATIC_DIR = Path(os.environ.get("FANCTL_STATIC_DIR", "/app/static"))
# Pages allowed to embed fanctl in a frame (the 3D hub, http://<host>:1111). Empty = nobody (default).
_FRAME_ANCESTORS = [o for o in os.environ.get("FANCTL_FRAME_ANCESTORS", "").split() if o.startswith(("http://", "https://"))]
_FRAME_CSP = ("'self' " + " ".join(_FRAME_ANCESTORS)) if _FRAME_ANCESTORS else "'none'"
_CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; connect-src 'self'; font-src 'self'; frame-ancestors " + _FRAME_CSP + "; "
        "base-uri 'self'; form-action 'self'; object-src 'none'")

bus = EventBus()
control = FanController()
shutdown_mgr = ShutdownManager()
remote = RemoteScreen()
apps_client = AppsClient()
control.extra_snapshot = lambda: {"shutdown": shutdown_mgr.snapshot()}
auth: Auth | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global auth
    auth = Auth()  # refuses to start without AUTH_USERNAME/AUTH_PASSWORD
    control.start(on_tick=bus.send_state)
    shutdown_mgr.start()
    try:
        yield
    finally:
        await shutdown_mgr.stop()
        await control.stop()


app = FastAPI(title="fanctl", version=__version__, lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)


class SecurityHeaders:
    """Middleware ASGI pur (compatible avec le flux SSE, contrairement à BaseHTTPMiddleware)."""

    def __init__(self, application) -> None:
        self.app = application

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                fixed = [(b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"),
                         (b"content-security-policy", _CSP.encode())]
                if not _FRAME_ANCESTORS:          # X-Frame-Options cannot list several origins: CSP frame-ancestors does it
                    fixed.append((b"x-frame-options", b"DENY"))
                for name, value in fixed:
                    if name not in present:
                        headers.append((name, value))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


app.add_middleware(AuthMiddleware, auth_getter=lambda: auth)  # intérieur : barrière d'authentification
app.add_middleware(SecurityHeaders)                            # extérieur : en-têtes sur TOUTES les réponses


@app.exception_handler(RemoteError)
async def _remote_error(_request: Request, exc: RemoteError):
    return JSONResponse({"error": str(exc)}, status_code=exc.status)


@app.exception_handler(AppsError)
async def _apps_error(_request: Request, exc: AppsError):
    return JSONResponse({"error": str(exc)}, status_code=exc.status)


@app.exception_handler(ControlError)
async def _control_error(_request: Request, exc: ControlError):
    return JSONResponse({"error": str(exc)}, status_code=400)


# --- applications à la demande (voir apps.py : tout passe par le helper hôte à liste blanche) -------
@app.get("/api/apps")
async def apps_list():
    return await apps_client.list()


@app.post("/api/apps/{app_id}/start")
async def apps_start(app_id: str):
    return await apps_client.act(app_id, "start")


@app.post("/api/apps/{app_id}/stop")
async def apps_stop(app_id: str):
    return await apps_client.act(app_id, "stop")


@app.get("/api/apps/{app_id}/logs")
async def apps_logs(app_id: str, lines: int = 80):
    return await apps_client.logs(app_id, lines)


# --- health / auth -----------------------------------------------------------------------
@app.get("/api/health")
async def health():
    return {"ok": True}


@app.get("/login", response_class=HTMLResponse)
async def login_page():
    return auth.login_page()


@app.post("/login")
async def login_submit(request: Request):
    body = await request.body()
    form = parse_form(body)
    username, password = form.get("username", ""), form.get("password", "")
    ok, error = await auth.check(client_ip(request), username, password)
    if not ok:
        return HTMLResponse(auth.login_page(error=error, username=username), status_code=401)
    token = auth.create_session()
    resp = RedirectResponse("/", status_code=303)
    resp.headers["set-cookie"] = session_cookie(token, auth.secure_cookie, SESSION_DAYS * 86400)
    return resp


@app.post("/api/auth/logout")
async def logout(request: Request):
    auth.end_session(request.cookies.get(COOKIE))
    resp = JSONResponse({"ok": True})
    resp.headers["set-cookie"] = session_cookie("", auth.secure_cookie, 0)
    return resp


# --- state / live updates -----------------------------------------------------------------
@app.get("/api/state")
async def get_state():
    return control.snapshot()


@app.get("/api/events")
async def events():
    queue = bus.subscribe()

    async def stream():
        try:
            yield "event: state\ndata: %s\n\n" % _json(control.snapshot())
            while True:
                yield await queue.get()
        finally:
            bus.unsubscribe(queue)

    return StreamingResponse(stream(), media_type="text/event-stream",
                              headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _json(data) -> str:
    return json.dumps(data, separators=(",", ":"))


# --- controls ------------------------------------------------------------------------------
@app.post("/api/fan")
async def set_fan(body: dict = Body(...)):
    await control.set_fan_mode(int(body["mode"]))
    return control.snapshot()


@app.post("/api/turbo")
async def set_turbo(body: dict = Body(...)):
    await control.set_turbo(int(body["pct"]))
    return control.snapshot()


@app.post("/api/cpu-clock")
async def set_cpu_clock(body: dict = Body(...)):
    await control.set_cpu_max(body.get("mhz"))
    return control.snapshot()


@app.post("/api/gpu-clock")
async def set_gpu_clock(body: dict = Body(...)):
    await control.set_gpu_clock(body.get("mhz"))
    return control.snapshot()


@app.post("/api/power-mode")
async def set_power_mode(body: dict = Body(...)):
    await control.set_power_mode(str(body["mode"]))
    return control.snapshot()


# --- system: lock / unlock / sleep-block ----------------------------------
@app.post("/api/system/lock")
async def lock_screen():
    await control.lock_screen()
    return control.snapshot()


@app.post("/api/system/unlock")
async def unlock_screen(request: Request, body: dict = Body(...)):
    """Re-checks the fanctl-web password (NOT the Ubuntu account password —
    there is no remote equivalent of that check here) before unlocking,
    since this is the single most sensitive action the app can take. Same
    lockout as the login page."""
    ok, error = await auth.check_password(client_ip(request), str(body.get("password", "")))
    if not ok:
        message = ("Trop de tentatives, réessaie dans %s min." % error.split(":", 1)[1]
                   if error.startswith("locked:") else "Mot de passe incorrect.")
        # 403, not 401: the fanctl-web session itself is still valid, only
        # this extra re-check failed — a 401 here would trip the frontend's
        # global "session expired" handling and bounce the user to /login
        # just for mistyping the confirmation.
        return JSONResponse({"error": message}, status_code=403)
    await control.unlock_screen()
    return control.snapshot()


@app.post("/api/system/sleep-block")
async def set_sleep_blocked(body: dict = Body(...)):
    await control.set_sleep_blocked(bool(body["blocked"]))
    return control.snapshot()


@app.post("/api/system/auto-lock")
async def set_auto_lock(body: dict = Body(...)):
    await control.set_auto_lock(bool(body["enabled"]))
    return control.snapshot()


@app.post("/api/system/unstick-fan")
async def unstick_fan():
    """Manual trigger for the known EC-stuck recovery (see core.unstick_fan)
    — the tick loop also runs this on its own once it detects a stuck fan,
    this is for "I can already see it's wrong, don't make me wait"."""
    await control.unstick_fan()
    return control.snapshot()


@app.get("/api/displays")
async def get_displays():
    return await control.displays_view()


@app.post("/api/displays")
async def set_displays(body: dict = Body(...)):
    enabled = body.get("enabled")
    if not isinstance(enabled, list) or not all(isinstance(c, str) for c in enabled):
        raise ControlError("enabled must be a list of connector names")
    view = await control.set_displays(enabled)
    return {"displays": view, "state": control.snapshot()}


@app.get("/api/screens")
async def get_screens(refresh: int = 0):
    return await control.screens_view(refresh=bool(refresh))


@app.post("/api/screens/brightness")
async def set_screen_brightness(body: dict = Body(...)):
    key, pct = body.get("key"), body.get("pct")
    if not isinstance(key, str) or not key:
        raise ControlError("key must be a screen key")
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 0 <= pct <= 100:
        raise ControlError("pct must be a number 0-100")
    return {"key": key, "pct": await control.set_screen_level(key, float(pct))}


@app.get("/api/screens/equalizer")
async def get_equalizer():
    return await control.equalizer_view()


@app.put("/api/screens/equalizer")
async def put_equalizer(body: dict = Body(...)):
    key = body.get("key")
    if not isinstance(key, str) or not key:
        raise ControlError("key must be a screen key")

    def num(name):
        v = body.get(name)
        if v is None or v == "":
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0 or v > 1_000_000:
            raise ControlError("%s must be a positive number" % name)
        return float(v)
    return await control.equalizer_save(key, num("lux_max"), num("mid_pct"), num("mid_lux"))


@app.post("/api/screens/equalize")
async def post_equalize(body: dict = Body(...)):
    pct, lux, apply = body.get("pct"), body.get("lux"), body.get("apply", False)
    for name, v, hi in (("pct", pct, 100), ("lux", lux, 1_000_000)):
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= hi):
            raise ControlError("%s must be a number 0-%s" % (name, hi))
    if pct is None and lux is None:
        raise ControlError("pct or lux required")
    if not isinstance(apply, bool):
        raise ControlError("apply must be true or false")
    return await control.equalize(None if pct is None else float(pct), None if lux is None else float(lux), apply)


@app.post("/api/screens/veil-all")
async def set_screens_veil_all(body: dict = Body(...)):
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        raise ControlError("enabled must be true or false")
    return await control.set_veil_all(enabled)


@app.post("/api/screens/ceiling")
async def set_screen_ceiling(body: dict = Body(...)):
    key, pct = body.get("key"), body.get("pct")
    if not isinstance(key, str) or not key:
        raise ControlError("key must be a screen key")
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 30 <= pct <= 100:
        raise ControlError("pct must be a number 30-100")
    return {"key": key, "pct": await control.set_screen_ceiling(key, float(pct))}


@app.get("/api/windows")
async def get_windows():
    return await control.windows_call(windows.state)


@app.put("/api/windows/rule")
async def put_window_rule(body: dict = Body(...)):
    if not isinstance(body.get("id"), str) or not body["id"].strip():
        raise ControlError("id must be an application id (WM_CLASS)")
    return await control.windows_call(windows.set_rule, body)


@app.post("/api/windows/delete")
async def delete_window_rule(body: dict = Body(...)):
    if not isinstance(body.get("id"), str) or not body["id"]:
        raise ControlError("id must be an application id")
    await control.windows_call(windows.delete_rule, body["id"])
    return {"ok": True}


@app.post("/api/windows/capture")
async def capture_window(body: dict = Body(...)):
    if not isinstance(body.get("id"), str) or not body["id"]:
        raise ControlError("id must be an application id")
    return await control.windows_call(windows.capture, body["id"])


@app.post("/api/windows/apply")
async def apply_windows(body: dict = Body(default={})):
    rid = body.get("id")
    if rid is not None and not isinstance(rid, str):
        raise ControlError("id must be a string or null")
    return {"moved": await control.windows_call(windows.apply, rid)}


@app.put("/api/windows/options")
async def put_window_options(body: dict = Body(...)):
    opts = {k: bool(body[k]) for k in ("enabled", "auto_create", "reapply_on_layout") if k in body}
    await control.windows_call(windows.set_options, opts)
    return await control.windows_call(windows.state)


@app.post("/api/brightness")
async def set_brightness(body: dict = Body(...)):
    pct = body.get("pct")
    if isinstance(pct, bool) or not isinstance(pct, int):
        raise ControlError("pct must be an integer")
    await control.set_brightness(pct)
    return control.snapshot()


@app.post("/api/system/night-mode")
async def set_night_mode(body: dict = Body(...)):
    if bool(body["active"]):
        await control.enter_night_mode()
    else:
        await control.exit_night_mode()
    return control.snapshot()


# --- arrêt propre ----------------------------------------------------------------------------
def _shutdown_call(fn, *args):
    try:
        fn(*args)
    except ShutdownError as exc:
        raise ControlError(str(exc)) from exc
    return control.snapshot()


@app.post("/api/shutdown/start")
async def shutdown_start(body: dict = Body(default={})):
    return _shutdown_call(shutdown_mgr.begin, bool(body.get("force")))


@app.post("/api/shutdown/cancel")
async def shutdown_cancel():
    return _shutdown_call(shutdown_mgr.cancel)


@app.post("/api/shutdown/dismiss")
async def shutdown_dismiss():
    return _shutdown_call(shutdown_mgr.dismiss)


@app.put("/api/shutdown/schedule")
async def shutdown_schedule(body: dict = Body(...)):
    return _shutdown_call(shutdown_mgr.schedule, body.get("at"))


@app.delete("/api/shutdown/schedule")
async def shutdown_unschedule():
    return _shutdown_call(shutdown_mgr.unschedule)


# --- profiles --------------------------------------------------------------------------------
@app.post("/api/profiles")
async def create_profile():
    prof = await control.create_profile()
    return {"profile": prof, "state": control.snapshot()}


@app.post("/api/profiles/{profile_id}/duplicate")
async def duplicate_profile(profile_id: str, body: dict = Body(default={})):
    prof = await control.duplicate_profile(profile_id, body.get("points"))
    return {"profile": prof, "state": control.snapshot()}


@app.post("/api/profiles/{profile_id}/select")
async def select_profile(profile_id: str):
    await control.select_profile(profile_id)
    return control.snapshot()


@app.put("/api/default-profile")
async def set_default_profile(body: dict = Body(...)):
    pid = body.get("id")
    if pid is not None and not isinstance(pid, str):
        raise ControlError("id must be a profile id or null")
    await control.set_default_profile(pid)
    return control.snapshot()


@app.put("/api/profiles/{profile_id}")
async def update_profile(profile_id: str, body: dict = Body(...)):
    prof = await control.update_profile(profile_id, body)
    return {"profile": prof, "state": control.snapshot()}


@app.delete("/api/profiles/{profile_id}")
async def delete_profile(profile_id: str):
    await control.delete_profile(profile_id)
    return control.snapshot()


# --- bureau à distance (voir remote.py : trois verrous, désactivé par défaut) ------------------------
def _sid(request: Request) -> str:
    return auth.session_id(request.cookies.get(COOKIE))


def _int(value, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


@app.get("/api/remote")
async def remote_state(request: Request):
    return remote.snapshot(_sid(request))


@app.put("/api/remote")
async def remote_enable(request: Request, body: dict = Body(...)):
    remote.set_enabled(bool(body.get("enabled")))
    return remote.snapshot(_sid(request))


@app.post("/api/remote/controls")
async def remote_controls(request: Request, body: dict = Body(...)):
    """Arme (mot de passe fanctl re-demandé, même verrou que le déverrouillage) ou désarme la souris/le clavier."""
    remote.require_enabled()
    if not body.get("armed"):
        remote.disarm(_sid(request))
        return remote.snapshot(_sid(request))
    ok, error = await auth.check_password(client_ip(request), str(body.get("password", "")))
    if not ok:
        message = ("Trop de tentatives, réessaie dans %s min." % error.split(":", 1)[1]
                   if error.startswith("locked:") else "Mot de passe incorrect.")
        return JSONResponse({"error": message}, status_code=403)   # 403 et pas 401 : la session reste valide
    remote.arm(_sid(request))
    return remote.snapshot(_sid(request))


@app.get("/api/remote/monitors")
async def remote_monitors():
    remote.require_enabled()
    data = await remote.request("GET", "/monitors")
    # Le voile d'assombrissement par écran (extension fanctl) est dessiné dans le compositeur, donc la capture
    # le contient : on transmet son niveau pour que l'interface puisse compenser (clé "x,y" de l'écran).
    try:
        levels = json.loads((Path(os.environ.get("XDG_CONFIG_HOME", "/config")) / "fanctl" / "dim-levels.json").read_text())
    except (OSError, ValueError):
        levels = {}
    for m in data.get("monitors", []):
        lv = levels.get("%d,%d" % (m["x"], m["y"]))
        m["dim"] = float(lv) if isinstance(lv, (int, float)) and 0 < lv < 1 else 1.0
    return data


@app.get("/api/remote/stream")
async def remote_stream(mon: str, w: int = 1280, q: int = 60, fps: int = 12):
    remote.require_enabled()
    path = "/stream?mon=%s&w=%d&q=%d&fps=%d" % (remote.check_monitor(mon), _int(w, 160, 2560, 1280),
                                                 _int(q, 20, 95, 60), _int(fps, 1, 30, 12))
    ctype, body = await remote.stream(path)
    return StreamingResponse(body, media_type=ctype, headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.get("/api/remote/frame")
async def remote_frame(mon: str, w: int = 1280, q: int = 60, fps: int = 12, since: int = -1):
    """Mode « tirer » : le navigateur redemande une image dès qu'il a reçu la précédente (aucun tampon réseau)."""
    remote.require_enabled()
    path = "/frame?mon=%s&w=%d&q=%d&fps=%d&since=%d" % (remote.check_monitor(mon), _int(w, 160, 2560, 1280),
                                                         _int(q, 20, 95, 60), _int(fps, 1, 30, 12), _int(since, -1, 2**31, -1))
    status, seq, data = await remote.frame(path)
    headers = {"Cache-Control": "no-store", "X-Seq": seq}
    if status == 204 or not data:
        return Response(status_code=204, headers=headers)
    return Response(content=data, media_type="image/jpeg", headers=headers)


@app.post("/api/remote/input")
async def remote_input(request: Request, body: dict = Body(...)):
    remote.require_enabled()
    sid = _sid(request)
    if not remote.is_armed(sid):
        return JSONResponse({"error": "Contrôles non armés", "armed": False}, status_code=403)
    events = body.get("events")
    if not isinstance(events, list) or len(events) > 200:
        raise RemoteError("events invalide")
    remote.touch(sid)
    return await remote.request("POST", "/input", {"events": events})


# --- static frontend ---------------------------------------------------------------------
if (STATIC_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")


@app.get("/favicon.svg")
async def favicon():
    path = STATIC_DIR / "favicon.svg"
    if path.exists():
        return FileResponse(path)
    return PlainTextResponse("", status_code=404)


@app.get("/{full_path:path}")
async def spa(full_path: str):
    index = STATIC_DIR / "index.html"
    if index.exists():
        # Always revalidate: index.html is what points at the current hashed
        # JS bundle, and a browser reusing a stale copy keeps running the
        # previous build's UI after a redeploy (hashed assets themselves are
        # safe to cache — their name changes when they do).
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    return PlainTextResponse("frontend not built", status_code=503)
