#!/usr/bin/python3 -I
"""Génère le Caddyfile et le Corefile du homelab depuis le CATALOGUE des applis (une seule source de vérité).

    gen_config.py --out DIR [--catalogue FILE] [--domain aceesh] [--sso-domain lab.aceesh] [--lan-ip 192.168.1.20]
                  [--sso auto|on|off] [--users-file FILE]
                  [--http-port 80 --https-port 443 --dns-port 53] [--upstream-dns 192.168.1.1,1.1.1.1,9.9.9.9]

Par appli du catalogue (champs facultatifs, voir web/apps-helper/README.md) :
  - un NOM  <host|id>.<domaine>  (court : vault.aceesh) → HTTPS (CA privée de Caddy), redirection HTTP→HTTPS, reverse_proxy vers `upstream`
    (127.0.0.1:port, sinon déduit de health.url) ;
  - un SECOURS  <lan-ip>:<port>  (champ `port`, schéma `ip_scheme` http|https) : même appli, par IP, sans DNS — c'est le
    port que l'appli avait avant d'être repliée sur 127.0.0.1 ; il passe par Caddy, donc l'« appli arrêtée » s'affiche aussi ;
  - `auth: "sso"` : quand le SSO est actif (--sso on, ou auto = il existe au moins un utilisateur dans --users-file), le nom court
    <host>.<domaine> REDIRIGE vers <host>.<domaine-sso> (lab.aceesh) qui passe d'abord par Authelia (forward_auth). Pourquoi : un
    cookie de SSO exige un domaine « enregistrable » (Domain=aceesh seul — un TLD — est REJETÉ par Chrome, vérifié) ; le cookie
    est donc posé sur lab.aceesh, que le portail Authelia (auth.lab.aceesh) et les applis protégées partagent.
  - `auth: "portal"` : le portail Authelia lui-même : servi sur auth.<domaine-sso> ; auth.<domaine> redirige vers lui. Le SECOURS par IP ne peut pas porter de cookie de SSO : il reste comme avant
    (LAN de confiance) ; `ip_fallback: false` le supprime pour une appli.
Quand l'appli est arrêtée (502/503/504), Caddy sert la page « appli arrêtée » avec un lien vers fanctl.

DNS (CoreDNS) : la zone <domaine> (aceesh, donc aussi *.lab.aceesh) répond la lan-ip pour TOUT nom (joker) ; le reste est relayé aux résolveurs amont
(la box d'abord, puis publics) pour que le téléphone garde Internet. CoreDNS est lié à lan-ip ET 127.0.0.1 — jamais 0.0.0.0
(systemd-resolved tient 127.0.0.53/54 et libvirt 192.168.122.1 sur le port 53).

Aucune écriture hors de --out ; rien n'est lancé.
"""
import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

ALWAYS_ON = {"fanctl": 7778}          # nom -> port loopback (déjà publié par son propre conteneur, donc sans secours IP)
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
IP_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")


def upstream_of(app: dict) -> str | None:
    up = app.get("upstream")
    if not up:
        u = urlparse((app.get("health") or {}).get("url") or "")
        up = "%s:%s" % (u.hostname, u.port) if u.hostname and u.port else None
    if up and re.match(r"^(127\.0\.0\.1|localhost):\d{2,5}$", up):
        return up
    return None


def has_users(path: str | None) -> bool:
    """Le fichier d'utilisateurs Authelia contient-il au moins un compte ACTIF (`disabled: false`) ?"""
    if not path:
        return False
    try:
        text = Path(path).read_text()
    except OSError:
        return False
    return bool(re.search(r"^\s+disabled:\s*false\b", text, re.M))


def build(apps: list[dict], domain: str, lan_ip: str, sso: bool, http_port: int, https_port: int,
          dns_port: int, upstream_dns: list[str], sso_domain: str = "lab.aceesh") -> tuple[str, str, list[dict]]:
    """(Caddyfile, Corefile, résumé des sites). Fonction pure : testée sans Docker."""
    sites: list[dict] = [{"id": n, "host": n, "up": "127.0.0.1:%d" % p, "always": True, "auth": False, "portal": False, "port": None, "scheme": "http"}
                         for n, p in ALWAYS_ON.items()]
    seen = {s["host"] for s in sites}
    for e in apps:
        up = upstream_of(e)
        if not (NAME_RE.match(e.get("id", "")) and up):
            continue
        host = e.get("host") or e["id"]
        if not NAME_RE.match(host) or host in seen:
            continue
        seen.add(host)
        port = e.get("port") if e.get("ip_fallback", True) else None
        sites.append({"id": e["id"], "host": host, "up": up, "always": False,
                      "auth": e.get("auth") == "sso" and sso, "portal": e.get("auth") == "portal", "port": port if isinstance(port, int) else None,
                      "scheme": "https" if e.get("ip_scheme") == "https" else "http"})
    port_suffix = "" if https_port == 443 else ":%d" % https_port

    def down_page(name: str) -> list[str]:
        return ["\thandle_errors {",
                "\t\t@down expression {err.status_code} in [502, 503, 504]",
                "\t\thandle @down {",
                "\t\t\theader Content-Type \"text/html; charset=utf-8\"",
                "\t\t\trespond <<HTML",
                "\t\t\t\t<!doctype html><meta charset=utf-8><meta name=viewport content=\"width=device-width,initial-scale=1\">",
                "\t\t\t\t<title>Appli arrêtée</title><body style=\"font:16px system-ui;background:#0e1319;color:#e4ebf3;display:grid;place-items:center;min-height:100vh;margin:0\">",
                "\t\t\t\t<main style=\"text-align:center;max-width:26em;padding:1em\"><div style=\"font-size:56px\">💤</div>",
                "\t\t\t\t<h1>%s est arrêtée</h1><p>Cette application tourne à la demande (ou, si elle est protégée, Authelia est arrêté).</p>" % name,
                "\t\t\t\t<p><a style=\"color:#6aaef0\" href=\"https://fanctl.%s%s/\">Ouvrir fanctl → Applications pour la démarrer</a></p></main>" % (domain, port_suffix),
                "\t\t\t\tHTML 503",
                "\t\t}", "\t}"]

    def proxy(s: dict, sso_here: bool) -> list[str]:
        out = []
        if sso_here:
            out += ["\tforward_auth 127.0.0.1:9091 {", "\t\turi /api/authz/forward-auth",
                    "\t\tcopy_headers Remote-User Remote-Groups Remote-Email Remote-Name", "\t}"]
        out += ["\treverse_proxy %s" % s["up"]]
        if not s["always"]:
            out += down_page(s["host"])
        return out

    c = ["# GÉNÉRÉ par gen_config.py depuis le catalogue — ne pas éditer à la main.",
         "{", "\tadmin off", "\tlocal_certs                 # CA privée de Caddy (tls internal) pour tous les noms",
         "\tskip_install_trust", "\tdefault_sni fanctl.%s" % domain, "\tdefault_bind %s" % lan_ip,
         "\thttp_port %d" % http_port, "\thttps_port %d" % https_port, "}", ""]
    # Certificat RACINE (public) de la CA privée, à installer une fois sur le téléphone : http://<lan-ip>/ca.crt (la clé reste illisible : un seul fichier exposé).
    c += ["http://%s:%d {" % (lan_ip, http_port), "\thandle /ca.crt {", "\t\troot * /data/caddy/pki/authorities/local",
          "\t\trewrite * /root.crt", "\t\theader Content-Type application/x-x509-ca-cert",
          "\t\theader Content-Disposition \"attachment; filename=lab-internal-ca.crt\"", "\t\tfile_server", "\t}",
          "\thandle {", "\t\tredir https://fanctl.%s%s/ 302" % (domain, port_suffix), "\t}", "}", ""]
    # Authelia exige une « default_redirection_url » sous le domaine du cookie : fanctl.lab.aceesh redirige vers le vrai fanctl.
    c += ["fanctl.%s {" % sso_domain, "\tredir https://fanctl.%s%s{uri} 302" % (domain, port_suffix), "}", ""]
    for s in sites:
        if s["auth"] or s["portal"]:                            # canonique sur le domaine du cookie ; le nom court y redirige
            c += ["%s.%s {" % (s["host"], domain), "\tredir https://%s.%s%s{uri} 302" % (s["host"], sso_domain, port_suffix), "}", ""]
            c += ["%s.%s {" % (s["host"], sso_domain)] + proxy(s, s["auth"]) + ["}", ""]
        else:
            c += ["%s.%s {" % (s["host"], domain)] + proxy(s, False) + ["}", ""]
        if s["port"]:                                         # secours par IP:port, sans DNS (ni SSO)
            c += ["%s://%s:%d {" % (s["scheme"], lan_ip, s["port"])] + proxy(s, False) + ["}", ""]
    cor = ["# GÉNÉRÉ par gen_config.py — zone %s : tout nom → %s ; le reste est relayé (le téléphone garde Internet)." % (domain, lan_ip),
           "%s:%d {" % (domain, dns_port), "\tbind %s 127.0.0.1" % lan_ip,
           "\ttemplate IN A %s {" % domain, "\t\tanswer \"{{ .Name }} 60 IN A %s\"" % lan_ip, "\t}",
           "\ttemplate IN AAAA %s {" % domain, "\t\trcode NOERROR", "\t}",
           "\terrors", "}", "",
           ".:%d {" % dns_port, "\tbind %s 127.0.0.1" % lan_ip,
           "\tforward . %s {" % " ".join(upstream_dns), "\t\tpolicy sequential", "\t\tmax_fails 2", "\t\texpire 10s", "\t}",
           "\tcache 300", "\terrors", "}", ""]
    return "\n".join(c), "\n".join(cor), sites


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain", default="aceesh")
    ap.add_argument("--sso-domain", default="lab.aceesh", help="domaine du cookie Authelia (doit avoir un point : un TLD seul est rejeté par les navigateurs)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--catalogue", default=str(Path.home() / ".config/fanctl-apps/catalogue.json"))
    ap.add_argument("--lan-ip", default="192.168.1.20", help="adresse LAN du PC : Caddy et CoreDNS n'écoutent QUE là (+ 127.0.0.1 pour le DNS)")
    ap.add_argument("--sso", choices=["auto", "on", "off"], default="auto")
    ap.add_argument("--users-file", help="fichier d'utilisateurs Authelia (pour --sso auto)")
    ap.add_argument("--http-port", type=int, default=80)
    ap.add_argument("--https-port", type=int, default=443)
    ap.add_argument("--dns-port", type=int, default=53)
    ap.add_argument("--upstream-dns", default="192.168.1.1,1.1.1.1,9.9.9.9")
    a = ap.parse_args()
    if not re.match(r"^[a-z0-9.-]+$", a.domain) or not IP_RE.match(a.lan_ip) or not re.match(r"^[a-z0-9-]+\.%s$" % re.escape(a.domain), a.sso_domain):
        sys.exit("domaine ou adresse invalide")
    ups = [x for x in a.upstream_dns.split(",") if IP_RE.match(x)]
    if not ups:
        sys.exit("--upstream-dns invalide")
    apps = json.loads(Path(a.catalogue).read_text())["apps"]
    sso = a.sso == "on" or (a.sso == "auto" and has_users(a.users_file))
    caddyfile, corefile, sites = build(apps, a.domain, a.lan_ip, sso, a.http_port, a.https_port, a.dns_port, ups, a.sso_domain)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "Caddyfile").write_text(caddyfile)
    (out / "Corefile").write_text(corefile)
    print("écrit : %s, %s (%d sites, SSO %s)" % (out / "Caddyfile", out / "Corefile", len(sites), "actif" if sso else "inactif"))
    for s in sites:
        print("  %s.%s%s%s" % (s["host"], a.sso_domain if (s["auth"] or s["portal"]) else a.domain, ("  |  %s://%s:%d" % (s["scheme"], a.lan_ip, s["port"])) if s["port"] else "", "  [SSO]" if s["auth"] else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
