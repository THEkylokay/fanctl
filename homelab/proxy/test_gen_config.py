"""Tests de gen_config.py (fonction pure `build`) : python3 -I -m unittest homelab/proxy/test_gen_config.py"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gen_config as g  # noqa: E402

APPS = [
    {"id": "design-board", "port": 8189, "auth": "sso", "health": {"url": "http://127.0.0.1:8189/"}},
    {"id": "vaultwarden", "host": "vault", "port": 8222, "ip_scheme": "https", "upstream": "127.0.0.1:8222"},
    {"id": "authelia", "host": "auth", "ip_fallback": False, "auth": "portal", "upstream": "127.0.0.1:9091"},
    {"id": "wireguard"},                                                   # pas d'interface web : aucun site
    {"id": "evil", "upstream": "10.0.0.5:80"},                             # upstream hors loopback : ignoré
    {"id": "Bad Id", "upstream": "127.0.0.1:1"},
]


def build(sso=False, **kw):
    return g.build(APPS, "aceesh", "192.168.1.20", sso, 80, 443, 53, ["192.168.1.1", "1.1.1.1"], **kw)


class Build(unittest.TestCase):
    def test_sites_and_names(self):
        caddy, _cor, sites = build()
        self.assertEqual([s["host"] for s in sites], ["fanctl", "design-board", "vault", "auth"])
        for n in ("fanctl", "design-board", "vault", "auth"):
            self.assertIn("\n%s.aceesh {" % n, "\n" + caddy)
        self.assertNotIn("10.0.0.5", caddy)

    def test_bind_only_lan_ip(self):
        caddy, cor, _ = build()
        self.assertIn("default_bind 192.168.1.20", caddy)
        self.assertNotIn("0.0.0.0", caddy + cor)
        self.assertEqual(cor.count("bind 192.168.1.20 127.0.0.1"), 2)

    def test_ip_fallback(self):
        caddy, _c, _s = build()
        self.assertIn("http://192.168.1.20:8189 {", caddy)
        self.assertIn("https://192.168.1.20:8222 {", caddy)
        self.assertNotIn("9091 {", caddy.replace("127.0.0.1:9091", ""))        # authelia : pas de secours IP

    def test_sso_only_when_on(self):
        off = build(sso=False)[0]
        on = build(sso=True)[0]
        self.assertNotIn("forward_auth", off)
        self.assertNotIn("lab.aceesh {\n\tforward_auth", off)
        self.assertEqual(on.count("forward_auth 127.0.0.1:9091"), 1)            # design-board par son nom canonique seulement
        block = on.split("design-board.lab.aceesh {")[1].split("\n}\n")[0]
        self.assertIn("forward_auth", block)
        # le nom court redirige vers le nom canonique (domaine du cookie), sans proxy
        short = on.split("\ndesign-board.aceesh {")[1].split("\n}\n")[0]
        self.assertIn("redir https://design-board.lab.aceesh{uri} 302", short)
        self.assertNotIn("reverse_proxy", short)
        for host in ("vault.aceesh {", "fanctl.aceesh {"):
            self.assertNotIn("forward_auth", on.split("\n" + host)[1].split("\n}\n")[0])
        ip_block = on.split("http://192.168.1.20:8189 {")[1].split("\n}\n")[0]
        self.assertNotIn("forward_auth", ip_block)

    def test_portal_always_on_cookie_domain(self):
        for sso in (False, True):
            c = build(sso=sso)[0]
            self.assertIn("\nauth.lab.aceesh {\n\treverse_proxy 127.0.0.1:9091", c)
            self.assertIn("redir https://auth.lab.aceesh{uri} 302", c.split("\nauth.aceesh {")[1].split("\n}\n")[0])
            self.assertNotIn("forward_auth", c.split("\nauth.lab.aceesh {")[1].split("\n}\n")[0])

    def test_down_page_and_dns(self):
        caddy, cor, _ = build()
        self.assertIn("est arrêtée", caddy)
        self.assertIn("forward . 192.168.1.1 1.1.1.1", cor)
        self.assertIn("template IN A aceesh", cor)
        self.assertNotIn("lab.internal", caddy + cor)

    def test_ca_download_exposes_only_root_cert(self):
        caddy = build()[0]
        self.assertIn("handle /ca.crt", caddy)
        self.assertIn("rewrite * /root.crt", caddy)
        self.assertNotIn("root.key", caddy)

    def test_fanctl_alias_under_cookie_domain(self):
        caddy = build()[0]
        self.assertIn("fanctl.lab.aceesh {\n\tredir https://fanctl.aceesh{uri} 302", caddy)

    def test_has_users(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "u.yml")
            self.assertFalse(g.has_users(f))
            open(f, "w").write('users:\n  _p:\n    disabled: true\n    password: "$x"\n')
            self.assertFalse(g.has_users(f))
            open(f, "w").write('users:\n  a:\n    disabled: false\n    password: "$x"\n')
            self.assertTrue(g.has_users(f))


if __name__ == "__main__":
    unittest.main()
