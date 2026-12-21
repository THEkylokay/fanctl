"""Authentification : un compte unique (identifiant + mot de passe définis dans .env).

Même principe que to720p (voir ce projet pour le détail) : TOUT est refusé sans
session valide, sauf la page de connexion elle-même, l'icône et /api/health.
Sans session, une page redirige vers /login et une route /api/... répond 401.

Différence volontaire : pas de base de données ici (un fanctl redémarré
déconnecte tout le monde, ce qui est anodin pour un outil mono-utilisateur) —
les sessions ne vivent qu'en mémoire, pour rester aussi léger que possible.

- Mot de passe : jamais stocké en clair après le démarrage (empreinte scrypt
  salée), comparaison à temps constant.
- Session : jeton aléatoire de 256 bits dans un cookie HttpOnly + SameSite=Strict.
- Anti force brute : 5 échecs en 15 min depuis une même adresse = blocage 15 min ;
  chaque échec est ralenti d'une seconde.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import logging
import os
import secrets
import time
from urllib.parse import parse_qs

log = logging.getLogger("fanctl_web.auth")

COOKIE = "fanctl_session"
SESSION_DAYS = 30
_MAX_FAILURES = 5
_WINDOW = 15 * 60
PUBLIC_PATHS = {"/login", "/favicon.svg", "/api/health"}


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


class Auth:
    def __init__(self) -> None:
        self.username = os.environ.get("AUTH_USERNAME", "").strip()
        password = os.environ.get("AUTH_PASSWORD", "")
        if not self.username or len(password) < 8:
            raise RuntimeError("AUTH_USERNAME and AUTH_PASSWORD (8 characters minimum) must be set in .env")
        self._salt = secrets.token_bytes(16)
        self._hash = _scrypt(password, self._salt)
        self.secure_cookie = os.environ.get("AUTH_COOKIE_SECURE", "false").lower() in ("1", "true", "yes")
        self._sessions: dict[str, float] = {}  # token digest -> expiry (epoch seconds)
        self._failures: dict[str, list[float]] = {}

    # --- Sessions --------------------------------------------------------------------
    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode("ascii", "ignore")).hexdigest()

    def valid(self, token: str | None) -> bool:
        if not token or len(token) > 100:
            return False
        expires = self._sessions.get(self._digest(token))
        if expires is None or expires < time.time():
            return False
        return True

    def session_id(self, token: str | None) -> str:
        """Identifiant opaque (empreinte) d'une session, pour y attacher un état sans garder le jeton."""
        return self._digest(token or "")

    def create_session(self) -> str:
        token = secrets.token_urlsafe(32)
        self._sessions[self._digest(token)] = time.time() + SESSION_DAYS * 86400
        self._gc()
        return token

    def end_session(self, token: str | None) -> None:
        if token:
            self._sessions.pop(self._digest(token), None)

    def _gc(self) -> None:
        now = time.time()
        expired = [d for d, exp in self._sessions.items() if exp < now]
        for d in expired:
            self._sessions.pop(d, None)

    # --- Contrôle des identifiants ------------------------------------------------------
    def _locked_minutes(self, ip: str) -> int:
        now = time.time()
        recent = [t for t in self._failures.get(ip, []) if now - t < _WINDOW]
        self._failures[ip] = recent
        if len(recent) >= _MAX_FAILURES:
            return max(1, int((_WINDOW - (now - recent[0])) / 60) + 1)
        return 0

    async def check_password(self, ip: str, password: str) -> tuple[bool, str]:
        """Re-check just the password against the single configured account —
        used to re-confirm a sensitive action (unlock) within an already
        logged-in session, without a second username field."""
        return await self.check(ip, self.username, password)

    async def check(self, ip: str, username: str, password: str) -> tuple[bool, str]:
        locked = self._locked_minutes(ip)
        if locked:
            return False, "locked:%d" % locked
        ok_user = hmac.compare_digest(username.encode("utf-8"), self.username.encode("utf-8"))
        ok_pass = hmac.compare_digest(await asyncio.to_thread(_scrypt, password, self._salt), self._hash)
        if ok_user and ok_pass:
            self._failures.pop(ip, None)
            return True, ""
        self._failures.setdefault(ip, []).append(time.time())
        log.warning("failed login from %s", ip)
        await asyncio.sleep(1.0)
        return False, "bad"

    # --- Page de connexion ---------------------------------------------------------------------
    def login_page(self, error: str = "", username: str = "") -> str:
        message = ""
        if error == "bad":
            message = "Identifiant ou mot de passe incorrect."
        elif error.startswith("locked:"):
            message = "Trop de tentatives. Réessaie dans %s min." % error.split(":", 1)[1]
        alert = '<p class="err" role="alert">%s</p>' % html.escape(message) if message else ""
        return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark"><meta name="referrer" content="no-referrer">
<link rel="icon" type="image/svg+xml" href="/favicon.svg"><title>fanctl — Connexion</title>
<style>
:root{{--bg:#f3f5f8;--surface:#fff;--border:#d8dee6;--text:#18212b;--muted:#5b6878;--primary:#1b6ec2;--err:#c9413c}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0e1319;--surface:#151c24;--border:#2a3542;--text:#e4ebf3;--muted:#93a2b4;--primary:#4b9ae6;--err:#f06b66}}}}
*{{box-sizing:border-box}}body{{margin:0;min-height:100dvh;display:grid;place-items:center;padding:16px;background:var(--bg);color:var(--text);
font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,Ubuntu,sans-serif}}
form{{width:min(360px,100%);background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:24px;display:flex;flex-direction:column;gap:14px;
box-shadow:0 6px 24px rgba(0,0,0,.08)}}
.brand{{display:flex;align-items:center;gap:10px;font-size:20px;font-weight:600}}h1{{margin:0;font-size:16px;color:var(--muted);font-weight:500}}
label{{display:flex;flex-direction:column;gap:6px;font-weight:500}}
input{{font:inherit;color:inherit;padding:9px 11px;border-radius:8px;border:1px solid var(--border);background:var(--surface)}}
input:focus{{outline:2px solid var(--primary);outline-offset:1px}}
button{{font:inherit;padding:10px;border:0;border-radius:8px;background:var(--primary);color:#fff;font-weight:600;cursor:pointer}}
.err{{margin:0;color:var(--err);font-weight:500}}
</style></head>
<body><form method="post" action="/login" autocomplete="on">
<div class="brand">🌀 fanctl</div>
<h1>Connexion</h1>{alert}
<label>Identifiant<input name="username" autocomplete="username" required autofocus value="{html.escape(username)}" maxlength="200"></label>
<label>Mot de passe<input name="password" type="password" autocomplete="current-password" required maxlength="500"></label>
<button type="submit">Se connecter</button>
</form></body></html>"""


class AuthMiddleware:
    """Middleware ASGI pur (nécessaire pour laisser passer le flux SSE) : barrière devant toute l'application."""

    def __init__(self, app, auth_getter) -> None:
        self.app = app
        self._auth = auth_getter

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        auth: Auth | None = self._auth()
        path = scope.get("path", "/")
        if path in PUBLIC_PATHS or path == "/api/auth/logout":
            return await self.app(scope, receive, send)
        token = _cookie(scope, COOKIE)
        if auth is not None and auth.valid(token):
            return await self.app(scope, receive, send)
        if path.startswith("/api/"):
            body = b'{"error":"unauthorized"}'
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        await send({"type": "http.response.start", "status": 303,
                    "headers": [(b"location", b"/login"), (b"content-length", b"0")]})
        await send({"type": "http.response.body", "body": b""})


def _cookie(scope, name: str) -> str | None:
    for key, value in scope.get("headers", []):
        if key == b"cookie":
            for part in value.decode("latin-1").split(";"):
                k, _, v = part.strip().partition("=")
                if k == name:
                    return v
    return None


def client_ip(request) -> str:
    return request.client.host if request.client else "?"


def parse_form(body: bytes) -> dict[str, str]:
    data = parse_qs(body.decode("utf-8", "replace")[:5000], keep_blank_values=True)
    return {k: v[0] for k, v in data.items()}


def session_cookie(token: str, secure: bool, max_age: int) -> str:
    parts = [f"{COOKIE}={token}", "Path=/", "HttpOnly", "SameSite=Strict", f"Max-Age={max_age}"]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)
