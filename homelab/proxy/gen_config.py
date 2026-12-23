#!/usr/bin/python3 -I
"""Génère le Caddyfile et le Corefile du homelab depuis le CATALOGUE des applis (une seule source de vérité).

    gen_config.py --domain lab.localhost --out DIR [--catalogue FILE] [--bind 127.0.0.1]
                  [--http-port 18080 --https-port 18443 --dns-port 5353 --dns-ip 127.0.0.1]

Un nom par appli : <id>.<domaine> → reverse_proxy vers son `upstream` (127.0.0.1:port, sinon déduit de
health.url). Quand l'appli est arrêtée (connexion refusée → 502/503/504), Caddy sert la page « app arrêtée »
avec un lien vers fanctl. Les applis TOUJOURS allumées (fanctl, filebrowser…) se déclarent dans `ALWAYS_ON`
ci-dessous (nom → port) ; elles n'ont pas besoin du catalogue de démarrage/arrêt.

Aucune écriture hors de --out ; rien n'est lancé.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

ALWAYS_ON = {"fanctl": 7778, "files": 6767}          # nom -> port local (loopback)
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")


def upstream_of(app: dict) -> str | None:
    up = app.get("upstream")
    if not up:
        u = urlparse((app.get("health") or {}).get("url") or "")
        up = "%s:%s" % (u.hostname, u.port) if u.hostname and u.port else None
    if up and re.match(r"^(127\.0\.0\.1|localhost):\d{2,5}$", up):
        return up
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain", default="lab.internal")
    ap.add_argument("--out", required=True)
    ap.add_argument("--catalogue", default=str(Path.home() / ".config/fanctl-apps/catalogue.json"))
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--http-port", type=int, default=80)
    ap.add_argument("--https-port", type=int, default=443)
    ap.add_argument("--dns-port", type=int, default=53)
    ap.add_argument("--dns-ip", default="127.0.0.1", help="adresse que les noms doivent résoudre (IP du PC sur le VPN/LAN)")
    a = ap.parse_args()
    if not re.match(r"^[a-z0-9.-]+$", a.domain):
        sys.exit("domaine invalide")
    apps = json.loads(Path(a.catalogue).read_text())["apps"]
    sites: list[tuple[str, str, bool]] = [(n, "127.0.0.1:%d" % p, True) for n, p in ALWAYS_ON.items()]
    for e in apps:
        up = upstream_of(e)
        if NAME_RE.match(e.get("id", "")) and up:
            sites.append((e["id"], up, False))
    port_suffix = "" if a.https_port == 443 else ":%d" % a.https_port

    c = ["# GÉNÉRÉ par gen_config.py depuis le catalogue — ne pas éditer à la main.",
         "{", "\tadmin off", "\tlocal_certs                 # CA privée de Caddy (tls internal) pour tous les noms",
         "\tskip_install_trust", "\tdefault_sni fanctl.%s" % a.domain, "\tauto_https disable_redirects", "\tdefault_bind %s" % a.bind,
         "\thttp_port %d" % a.http_port, "\thttps_port %d" % a.https_port, "}", ""]
    for name, up, always in sites:
        c += ["%s.%s {" % (name, a.domain), "\treverse_proxy %s" % up]
        if not always:
            c += ["\thandle_errors {",
                  "\t\t@down expression {err.status_code} in [502, 503, 504]",
                  "\t\thandle @down {",
                  "\t\t\theader Content-Type \"text/html; charset=utf-8\"",
                  "\t\t\trespond <<HTML",
                  "\t\t\t\t<!doctype html><meta charset=utf-8><meta name=viewport content=\"width=device-width,initial-scale=1\">",
                  "\t\t\t\t<title>App arrêtée</title><body style=\"font:16px system-ui;background:#0e1319;color:#e4ebf3;display:grid;place-items:center;min-height:100vh;margin:0\">",
                  "\t\t\t\t<main style=\"text-align:center;max-width:26em;padding:1em\"><div style=\"font-size:56px\">💤</div>",
                  "\t\t\t\t<h1>%s est arrêtée</h1><p>Cette application tourne à la demande.</p>" % name,
                  "\t\t\t\t<p><a style=\"color:#6aaef0\" href=\"https://fanctl.%s%s/\">Ouvrir fanctl → Applications pour la démarrer</a></p></main>" % (a.domain, port_suffix),
                  "\t\t\t\tHTML 503",
                  "\t\t}", "\t}"]
        c += ["}", ""]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "Caddyfile").write_text("\n".join(c))
    zone = ["# GÉNÉRÉ par gen_config.py — zone %s : tous les noms → %s" % (a.domain, a.dns_ip),
            "%s:%d {" % (a.domain, a.dns_port), "\tbind %s" % a.dns_ip,
            "\thosts {"]
    zone += ["\t\t%s %s.%s" % (a.dns_ip, n, a.domain) for n, _u, _a in sites]
    zone += ["\t}", "\terrors", "\tlog", "}", ""]
    (out / "Corefile").write_text("\n".join(zone))
    print("écrit : %s, %s (%d sites)" % (out / "Caddyfile", out / "Corefile", len(sites)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
