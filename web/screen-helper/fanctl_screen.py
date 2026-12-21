#!/usr/bin/python3
"""fanctl-screen : petit service HÔTE qui donne à fanctl-web la vue et le contrôle des écrans.

Pourquoi un service sur l'hôte et pas dans le conteneur : la capture d'écran et l'injection
d'entrées passent par l'API D-Bus de GNOME (Mutter ScreenCast + RemoteDesktop) et par PipeWire /
GStreamer, déjà présents sur la machine. Les mettre dans l'image Docker l'alourdirait de plusieurs
centaines de Mo pour rien.

Sécurité :
- il n'écoute QUE sur une socket unix (par défaut $XDG_RUNTIME_DIR/fanctl-screen.sock, mode 0600,
  propriétaire = l'utilisateur de la session) : aucun port réseau. Seuls l'utilisateur et root
  (donc le conteneur fanctl-web, qui monte ce dossier) peuvent s'y connecter ;
- il n'a aucune authentification propre : c'est fanctl-web (mot de passe, cookie de session,
  interrupteurs « activé » et « contrôles ») qui garde la porte ;
- activation par socket (systemd) : il ne tourne que lorsqu'on s'en sert et s'arrête seul
  après un moment d'inactivité.

API (HTTP/1.1 sur la socket) :
  GET  /monitors                          écrans (taille logique, position, rotation)
  GET  /stream?mon=HDMI-1&w=1280&q=60&fps=15   flux MJPEG (multipart/x-mixed-replace)
  GET  /snapshot?mon=HDMI-1&w=640&q=60    une seule image JPEG
  POST /input    {"events":[...]}         souris / clavier (voir handle_event)
  GET  /status
"""

from __future__ import annotations

import json
import logging
import os
import socket
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib, Gst  # noqa: E402

log = logging.getLogger("fanctl_screen")

IDLE_EXIT_S = int(os.environ.get("FANCTL_SCREEN_IDLE_S", "120"))   # arrêt après ce délai sans vue ni entrée
SESSION_IDLE_S = 45                                                  # fin de la session de capture sans usage
MAX_VIEWERS = 16
MAX_W = 2560
KEEPALIVE_S = 2.0                                                    # ré-émet la dernière image si l'écran est fixe

RD = "org.gnome.Mutter.RemoteDesktop"
SC = "org.gnome.Mutter.ScreenCast"
DC = "org.gnome.Mutter.DisplayConfig"

BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}          # BTN_LEFT / RIGHT / MIDDLE (evdev)
NAMED_KEYS = {
    "Enter": 0xFF0D, "Return": 0xFF0D, "BackSpace": 0xFF08, "Backspace": 0xFF08, "Tab": 0xFF09,
    "Escape": 0xFF1B, "Esc": 0xFF1B, "Delete": 0xFFFF, "Home": 0xFF50, "End": 0xFF57,
    "Left": 0xFF51, "Up": 0xFF52, "Right": 0xFF53, "Down": 0xFF54, "PageUp": 0xFF55, "PageDown": 0xFF56,
    "Insert": 0xFF63, "Shift": 0xFFE1, "Control": 0xFFE3, "Ctrl": 0xFFE3, "Alt": 0xFFE9, "AltGr": 0xFE03,
    "Super": 0xFFEB, "Meta": 0xFFEB, "CapsLock": 0xFFE5, "Menu": 0xFF67, "Space": 0x20,
    "PrintScreen": 0xFF61, "Control_L": 0xFFE3, "Control_R": 0xFFE4, "Alt_L": 0xFFE9, "Alt_R": 0xFFEA,
}
for _i in range(1, 13):
    NAMED_KEYS["F%d" % _i] = 0xFFBD + _i


def keysym_of(sym) -> int | None:
    """Nom de touche (« Enter », « F5 »…), caractère unique, ou keysym numérique."""
    if isinstance(sym, int):
        return sym if 0 < sym < 0x20000000 else None
    if not isinstance(sym, str) or not sym:
        return None
    if sym in NAMED_KEYS:
        return NAMED_KEYS[sym]
    if len(sym) == 1:
        cp = ord(sym)
        if cp == 10:
            return 0xFF0D
        if cp == 9:
            return 0xFF09
        if cp < 0x20 or cp == 0x7F:
            return None
        return cp if cp < 0x100 else 0x01000000 + cp
    return None


class ScreenUnavailable(Exception):
    pass


class Monitor:
    def __init__(self, connector: str, name: str, x: int, y: int, w: int, h: int, primary: bool, rotation: int):
        self.id, self.name, self.x, self.y, self.w, self.h = connector, name, x, y, w, h
        self.primary, self.rotation = primary, rotation
        self.stream_path: str | None = None
        self.node: int | None = None

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "x": self.x, "y": self.y, "w": self.w, "h": self.h,
                "primary": self.primary, "rotation": self.rotation}


class Branch:
    """Une branche d'encodage JPEG (largeur, qualité, fps) greffée sur la source d'un écran ; partagée
    par tous les spectateurs qui ont demandé exactement les mêmes réglages."""

    def __init__(self, source: "Source", w: int, q: int, fps: int):
        self.source, self.key = source, (w, q, fps)
        mon = source.mon
        h = max(2, round(w * mon.h / mon.w))
        h += h % 2
        w += w % 2
        self.cond = threading.Condition()
        self.seq = 0
        self.jpeg: bytes | None = None
        self.viewers = 0
        self.last_data = b""
        mk = Gst.ElementFactory.make
        self.queue = mk("queue")
        self.queue.set_property("leaky", 2)               # jette le plus ancien : jamais de retard qui s'accumule
        self.queue.set_property("max-size-buffers", 2)
        self.queue.set_property("max-size-bytes", 0)
        self.queue.set_property("max-size-time", 0)
        scale = mk("videoscale")
        scale.set_property("method", 1)
        caps = mk("capsfilter")
        caps.set_property("caps", Gst.Caps.from_string(f"video/x-raw,width={w},height={h},pixel-aspect-ratio=1/1"))
        conv = mk("videoconvert")
        enc = mk("jpegenc")
        enc.set_property("quality", q)
        self.sink = mk("appsink")
        self.sink.set_property("emit-signals", True)
        self.sink.set_property("max-buffers", 1)
        self.sink.set_property("drop", True)
        self.sink.set_property("sync", False)
        self.sink.connect("new-sample", self._on_sample)
        self.elements = [self.queue, scale, caps, conv, enc, self.sink]
        self.limiter = RateLimit(fps)
        self.queue.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, self.limiter.probe)
        self.tee_pad = None

    def _on_sample(self, sink):
        sample = sink.emit("pull-sample")
        buf = sample.get_buffer()
        data = buf.extract_dup(0, buf.get_size())
        with self.cond:
            if data != self.last_data:        # écran fixe : pas de nouvelle image à envoyer
                self.last_data = self.jpeg = data
                self.seq += 1
                self.cond.notify_all()
        return Gst.FlowReturn.OK

    def wait_frame(self, last_seq: int, timeout: float) -> tuple[int, bytes | None]:
        with self.cond:
            if self.seq == last_seq:
                self.cond.wait(timeout)
            return self.seq, self.jpeg


class RateLimit:
    """Jette les images qui arrivent plus vite que `fps` (avant tout travail coûteux). La toute dernière image
    d'une rafale peut être jetée : `keepalive-time` de la source la ré-émet peu après."""

    def __init__(self, fps: float):
        self.gap = 1.0 / fps
        self.last = 0.0

    def probe(self, _pad, _info):
        now = time.monotonic()
        if now - self.last < self.gap * 0.9:
            return Gst.PadProbeReturn.DROP
        self.last = now
        return Gst.PadProbeReturn.OK


class Source:
    """UN SEUL consommateur PipeWire par écran (deux lecteurs simultanés d'un même flux se gênent à la
    négociation du format) ; chaque réglage demandé est une branche d'un `tee`."""

    def __init__(self, mon: Monitor):
        self.mon = mon
        self.pipe = Gst.Pipeline.new(None)
        mk = Gst.ElementFactory.make
        src = mk("pipewiresrc")
        src.set_property("path", str(mon.node))
        src.set_property("do-timestamp", True)
        src.set_property("keepalive-time", 120)           # ré-émet la dernière image si l'écran ne change plus
        self.tee = mk("tee")
        self.tee.set_property("allow-not-linked", True)
        raw = mk("capsfilter")      # mémoire système uniquement : sans ça PipeWire propose du DMA-BUF et la négociation échoue
        raw.set_property("caps", Gst.Caps.from_string("video/x-raw"))
        self.pipe.add(src)
        self.pipe.add(raw)
        self.pipe.add(self.tee)
        src.link(raw)
        raw.link(self.tee)
        self.limiter = RateLimit(30)                       # plafond global avant la conversion/mise à l'échelle
        src.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, self.limiter.probe)
        self.branches: dict[tuple, Branch] = {}
        self.pipe.set_state(Gst.State.PLAYING)

    def get_branch(self, w: int, q: int, fps: int) -> Branch:
        key = (w, q, fps)
        br = self.branches.get(key)
        if br is None:
            br = Branch(self, w, q, fps)
            for e in br.elements:
                self.pipe.add(e)
            for a, b in zip(br.elements, br.elements[1:]):
                a.link(b)
            br.tee_pad = self.tee.request_pad_simple("src_%u")
            br.tee_pad.link(br.queue.get_static_pad("sink"))
            for e in br.elements:
                e.sync_state_with_parent()
            self.branches[key] = br
        return br

    def drop_branch(self, br: Branch) -> None:
        self.branches.pop(br.key, None)
        if not self.branches:
            self.pipe.set_state(Gst.State.NULL)
            return

        def detach(pad, _info):
            pad.unlink(br.queue.get_static_pad("sink"))
            for e in br.elements:
                e.set_state(Gst.State.NULL)
                self.pipe.remove(e)
            self.tee.release_request_pad(pad)
            return Gst.PadProbeReturn.REMOVE

        br.tee_pad.add_probe(Gst.PadProbeType.BLOCK_DOWNSTREAM, detach)

    def stop(self) -> None:
        self.pipe.set_state(Gst.State.NULL)


class Backend:
    """Session RemoteDesktop + ScreenCast partagée, créée à la demande et refermée après inactivité."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.rd_path: str | None = None
        self.monitors: dict[str, Monitor] = {}
        self.sources: dict[str, Source] = {}
        self.last_use = time.time()
        self.leases: dict[tuple, list] = {}              # (écran, w, q, fps) -> [branche, dernier usage]
        self.held_keys: dict[int, float] = {}            # keysym -> instant du dernier appui (touches maintenues)
        self.held_btns: dict[int, float] = {}            # boutons de souris maintenus

    # -- D-Bus ------------------------------------------------------------------------------------
    def _call(self, dest, path, iface, method, args=None):
        return self.bus.call_sync(dest, path, iface, method, args, None, Gio.DBusCallFlags.NONE, 5000, None)

    def read_layout(self) -> list[Monitor]:
        _serial, monitors, logical, _props = self._call(DC, "/org/gnome/Mutter/DisplayConfig", DC, "GetCurrentState").unpack()
        names = {m[0][0]: (m[0][1], m[0][2]) for m in monitors}
        out = []
        for x, y, scale, transform, primary, mons, _p in logical:
            conn = mons[0][0]
            mode = next((md for m in monitors if m[0][0] == conn for md in m[1] if md[6].get("is-current")), None)
            if mode is None:
                continue
            w, h = int(mode[1]), int(mode[2])
            if transform % 2:       # 90° / 270° : la capture est dans le repère logique (pivoté)
                w, h = h, w
            w, h = int(round(w / scale)), int(round(h / scale))
            vendor, product = names.get(conn, ("", ""))
            out.append(Monitor(conn, ("%s %s" % (vendor, product)).strip(), int(x), int(y), w, h, bool(primary), int(transform)))
        out.sort(key=lambda m: (m.x, m.y))
        return out

    def _create_rd_session(self) -> str:
        """Mutter refuse toute capture tant que l'écran est en veille/verrouillé (« Session creation inhibited »),
        ce qui est justement le cas quand on est loin du PC. Si c'est juste la veille (écran éteint, pas de mot
        de passe demandé), on la lève comme le ferait un coup de souris ; un vrai verrouillage reste infranchissable."""
        def create():
            return self._call(RD, "/org/gnome/Mutter/RemoteDesktop", RD, "CreateSession").unpack()[0]
        try:
            return create()
        except GLib.Error as exc:
            if "inhibited" not in str(exc):
                raise
        log.info("capture refusée (écran en veille ou verrouillé) : réveil de l'écran")
        try:
            self.bus.call_sync("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver",
                               "SetActive", GLib.Variant("(b)", (False,)), None, Gio.DBusCallFlags.NONE, 3000, None)
        except GLib.Error as exc:
            log.warning("réveil impossible : %s", exc)
        for _ in range(8):
            time.sleep(0.5)
            try:
                return create()
            except GLib.Error as exc:
                if "inhibited" not in str(exc):
                    raise
        raise ScreenUnavailable("L'écran du PC est verrouillé (ou ne se réveille pas) : déverrouille-le sur place, "
                                "puis réessaie.")

    def ensure_session(self) -> None:
        with self.lock:
            self.last_use = time.time()
            if self.rd_path:
                return
            layout = self.read_layout()
            rd_path = self._create_rd_session()
            sid = self.bus.call_sync(RD, rd_path, "org.freedesktop.DBus.Properties", "Get",
                                     GLib.Variant("(ss)", (RD + ".Session", "SessionId")), None,
                                     Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
            sc_path = self._call(SC, "/org/gnome/Mutter/ScreenCast", SC, "CreateSession",
                                 GLib.Variant("(a{sv})", ({"remote-desktop-session-id": GLib.Variant("s", sid)},))).unpack()[0]
            added: dict[str, threading.Event] = {}
            subs = []
            for mon in layout:
                st = self._call(SC, sc_path, SC + ".Session", "RecordMonitor",
                                GLib.Variant("(sa{sv})", (mon.id, {"cursor-mode": GLib.Variant("u", 1)}))).unpack()[0]
                mon.stream_path = st
                ev = threading.Event()
                added[st] = ev

                def on_sig(_c, _s, path, _i, _n, params, _ud, mon=mon, ev=ev):
                    mon.node = params.unpack()[0]
                    ev.set()
                subs.append(self.bus.signal_subscribe(SC, SC + ".Stream", "PipeWireStreamAdded", st, None,
                                                      Gio.DBusSignalFlags.NONE, on_sig, None))
            self._call(RD, rd_path, RD + ".Session", "Start")
            try:
                deadline = time.time() + 8
                for ev in added.values():
                    if not ev.wait(max(0.1, deadline - time.time())):
                        raise RuntimeError("le serveur graphique n'a pas ouvert le flux de capture")
            except Exception:
                try:
                    self._call(RD, rd_path, RD + ".Session", "Stop")
                finally:
                    for s in subs:
                        self.bus.signal_unsubscribe(s)
                raise
            for s in subs:
                self.bus.signal_unsubscribe(s)
            self.rd_path = rd_path
            self.monitors = {m.id: m for m in layout}
            log.info("session ouverte : %s", ", ".join("%s(node %s)" % (m.id, m.node) for m in layout))

    def close_session(self) -> None:
        with self.lock:
            if self.rd_path:
                self.release_all_held()
            self.leases.clear()
            for src in list(self.sources.values()):
                src.stop()
            self.sources.clear()
            if self.rd_path:
                try:
                    self._call(RD, self.rd_path, RD + ".Session", "Stop")
                except Exception as exc:   # la session peut déjà être morte (verrouillage, changement d'écrans)
                    log.info("fermeture de session : %s", exc)
                log.info("session fermée")
            self.rd_path = None
            self.monitors = {}

    def layout_changed(self) -> bool:
        """Écrans branchés/débranchés/déplacés depuis l'ouverture de la session : on repart de zéro."""
        try:
            now = {(m.id, m.x, m.y, m.w, m.h) for m in self.read_layout()}
        except Exception:
            return False
        return now != {(m.id, m.x, m.y, m.w, m.h) for m in self.monitors.values()}

    def get_monitors(self) -> list[dict]:
        with self.lock:
            if self.rd_path and self.layout_changed():
                self.close_session()
            self.ensure_session()
            return [m.public() for m in self.monitors.values()]

    # -- vidéo ------------------------------------------------------------------------------------
    def acquire(self, mon_id: str, w: int, q: int, fps: int) -> Branch:
        with self.lock:
            self.ensure_session()
            mon = self.monitors.get(mon_id)
            if mon is None:
                raise KeyError(mon_id)
            if self.viewers() >= MAX_VIEWERS:
                raise RuntimeError("trop de flux ouverts")
            src = self.sources.get(mon_id)
            if src is None:
                src = self.sources[mon_id] = Source(mon)
            br = src.get_branch(w, q, fps)
            br.viewers += 1
            self.last_use = time.time()
            return br

    def release(self, br: Branch) -> None:
        with self.lock:
            br.viewers -= 1
            self.last_use = time.time()
            if br.viewers <= 0:
                src = br.source
                if src.branches.get(br.key) is br:
                    src.drop_branch(br)
                    if not src.branches and self.sources.get(src.mon.id) is src:
                        del self.sources[src.mon.id]

    def viewers(self) -> int:
        with self.lock:
            return sum(b.viewers for s in self.sources.values() for b in s.branches.values())

    def lease_frame(self, mon_id: str, w: int, q: int, fps: int, since: int, wait: float):
        """Mode « tirer » (une requête = une image, toujours la plus récente) : pas de tampon réseau, donc pas de
        retard qui s'accumule quand le Wi-Fi ralentit. La branche d'encodage reste louée tant que les requêtes
        continuent (libérée par reap() après quelques secondes sans requête)."""
        key = (mon_id, w, q, fps)
        with self.lock:
            ls = self.leases.get(key)
            if ls is None:
                ls = self.leases[key] = [self.acquire(mon_id, w, q, fps), time.time(), time.time()]
            ls[1] = time.time()
            self.last_use = ls[1]
            br = ls[0]
        seq, jpeg = br.wait_frame(since, wait)
        if jpeg is None:                       # pas encore d'image : on attend la première (sans boucle serrée côté client)
            seq, jpeg = br.wait_frame(0, 1.0)
            if jpeg is None and time.time() - ls[2] > 8:   # flux muet depuis 8 s : on repart d'une session neuve
                self.close_session()
                raise ScreenUnavailable("pas d'image reçue de l'écran")
        return seq, jpeg

    def reap(self) -> None:
        now = time.time()
        with self.lock:
            for key, (br, last, _born) in list(self.leases.items()):
                if now - last > 4.0:
                    del self.leases[key]
                    self.release(br)
            # sécurité : une touche/un bouton resté enfoncé (navigateur fermé, réseau coupé) est relâché
            if self.rd_path:
                for sym, t in list(self.held_keys.items()):
                    if now - t > 10.0:
                        self._release_key(sym)
                for code, t in list(self.held_btns.items()):
                    if now - t > 10.0:
                        self._release_btn(code)

    def _release_key(self, sym: int) -> None:
        self.held_keys.pop(sym, None)
        try:
            self._call(RD, self.rd_path, RD + ".Session", "NotifyKeyboardKeysym", GLib.Variant("(ub)", (sym, False)))
        except Exception as exc:
            log.info("relâchement touche : %s", exc)

    def _release_btn(self, code: int) -> None:
        self.held_btns.pop(code, None)
        try:
            self._call(RD, self.rd_path, RD + ".Session", "NotifyPointerButton", GLib.Variant("(ib)", (code, False)))
        except Exception as exc:
            log.info("relâchement bouton : %s", exc)

    def release_all_held(self) -> None:
        for sym in list(self.held_keys):
            self._release_key(sym)
        for code in list(self.held_btns):
            self._release_btn(code)

    # -- entrées ----------------------------------------------------------------------------------
    def handle_event(self, ev: dict) -> None:
        t = ev.get("t")
        rd = self.rd_path
        if t == "move":
            mon = self.monitors.get(str(ev.get("mon")))
            if mon is None or mon.stream_path is None:
                raise ValueError("écran inconnu")
            x = min(max(float(ev["x"]), 0.0), 1.0) * (mon.w - 1)
            y = min(max(float(ev["y"]), 0.0), 1.0) * (mon.h - 1)
            self._call(RD, rd, RD + ".Session", "NotifyPointerMotionAbsolute",
                       GLib.Variant("(sdd)", (mon.stream_path, x, y)))
        elif t == "btn":
            code = BUTTONS.get(str(ev.get("b", "left")))
            if code is None:
                raise ValueError("bouton inconnu")
            down = bool(ev.get("s"))
            self._call(RD, rd, RD + ".Session", "NotifyPointerButton", GLib.Variant("(ib)", (code, down)))
            if down:
                self.held_btns[code] = time.time()
            else:
                self.held_btns.pop(code, None)
        elif t == "scroll":
            dx = max(-2000.0, min(2000.0, float(ev.get("dx", 0))))
            dy = max(-2000.0, min(2000.0, float(ev.get("dy", 0))))
            self._call(RD, rd, RD + ".Session", "NotifyPointerAxis", GLib.Variant("(ddu)", (dx, dy, 0)))
        elif t == "key":
            sym = keysym_of(ev.get("sym"))
            if sym is None:
                raise ValueError("touche inconnue")
            down = bool(ev.get("s"))
            self._call(RD, rd, RD + ".Session", "NotifyKeyboardKeysym", GLib.Variant("(ub)", (sym, down)))
            if down:
                self.held_keys[sym] = time.time()
            else:
                self.held_keys.pop(sym, None)
        elif t == "refresh":     # le client garde des touches maintenues : on repousse la sécurité de relâchement
            now = time.time()
            for k in self.held_keys:
                self.held_keys[k] = now
            for k in self.held_btns:
                self.held_btns[k] = now
        elif t == "tap":     # appui + relâchement d'une touche, avec modificateurs éventuels : {"sym":"c","mods":["Control"]}
            sym = keysym_of(ev.get("sym"))
            mods = [keysym_of(m) for m in ev.get("mods", [])][:4]
            if sym is None or None in mods:
                raise ValueError("touche inconnue")
            for m in mods:
                self._call(RD, rd, RD + ".Session", "NotifyKeyboardKeysym", GLib.Variant("(ub)", (m, True)))
            self._call(RD, rd, RD + ".Session", "NotifyKeyboardKeysym", GLib.Variant("(ub)", (sym, True)))
            self._call(RD, rd, RD + ".Session", "NotifyKeyboardKeysym", GLib.Variant("(ub)", (sym, False)))
            for m in reversed(mods):
                self._call(RD, rd, RD + ".Session", "NotifyKeyboardKeysym", GLib.Variant("(ub)", (m, False)))
        elif t == "text":
            for ch in str(ev.get("text", ""))[:500]:
                sym = keysym_of(ch)
                if sym is None:
                    continue
                self._call(RD, rd, RD + ".Session", "NotifyKeyboardKeysym", GLib.Variant("(ub)", (sym, True)))
                self._call(RD, rd, RD + ".Session", "NotifyKeyboardKeysym", GLib.Variant("(ub)", (sym, False)))
        else:
            raise ValueError("événement inconnu")

    def input(self, events: list) -> int:
        with self.lock:
            self.ensure_session()
            self.last_use = time.time()
            done = 0
            for ev in events[:200]:
                self.handle_event(ev)
                done += 1
            return done


backend: Backend | None = None
last_activity = time.time()


def _clamp(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "fanctl-screen"

    def log_message(self, fmt, *args):   # pas de bruit : les requêtes d'entrée sont nombreuses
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

    def _params(self):
        u = urlparse(self.path)
        return u.path, {k: v[0] for k, v in parse_qs(u.query).items()}

    def do_GET(self):
        global last_activity
        last_activity = time.time()
        path, q = self._params()
        try:
            if path == "/monitors":
                return self._json({"monitors": backend.get_monitors()})
            if path == "/status":
                return self._json({"session": backend.rd_path is not None, "viewers": backend.viewers(),
                                   "sources": {k: [list(b) for b in v.branches] for k, v in backend.sources.items()}})
            if path == "/frame":
                return self._frame(q)
            if path in ("/stream", "/snapshot"):
                return self._video(path == "/snapshot", q)
            self._json({"error": "not found"}, 404)
        except (BrokenPipeError, ConnectionResetError):
            raise
        except KeyError as exc:
            self._json({"error": "écran inconnu : %s" % exc}, 404)
        except ScreenUnavailable as exc:
            self._json({"error": str(exc)}, 503)
        except Exception as exc:
            log.exception("GET %s", path)
            self._json({"error": str(exc)}, 500)

    def do_POST(self):
        global last_activity
        last_activity = time.time()
        path, _q = self._params()
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 200_000:
                return self._json({"error": "trop gros"}, 413)
            body = json.loads(self.rfile.read(length) or b"{}")
            if path == "/input":
                events = body.get("events")
                if not isinstance(events, list):
                    return self._json({"error": "events manquant"}, 400)
                return self._json({"done": backend.input(events)})
            self._json({"error": "not found"}, 404)
        except (ValueError, KeyError, TypeError) as exc:
            self._json({"error": "requête invalide : %s" % exc}, 400)
        except ScreenUnavailable as exc:
            self._json({"error": str(exc)}, 503)
        except Exception as exc:
            log.exception("POST %s", path)
            backend.close_session()            # la session est peut-être morte : la prochaine requête en recrée une
            self._json({"error": str(exc)}, 500)

    def _frame(self, q: dict):
        mon_id = q.get("mon", "")
        w = _clamp(q.get("w"), 160, MAX_W, 1280)
        quality = _clamp(q.get("q"), 20, 95, 60)
        fps = _clamp(q.get("fps"), 1, 30, 12)
        since = _clamp(q.get("since"), -1, 2**31, -1)
        seq, jpeg = backend.lease_frame(mon_id, w, quality, fps, since, 1.5 if since >= 0 else 6.0)
        if jpeg is None or seq == since:       # écran fixe depuis le dernier envoi : rien de nouveau
            self.send_response(204)
            self.send_header("X-Seq", str(seq))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(jpeg)))
        self.send_header("X-Seq", str(seq))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(jpeg)

    def _video(self, single: bool, q: dict):
        mon_id = q.get("mon", "")
        w = _clamp(q.get("w"), 160, MAX_W, 1280)
        quality = _clamp(q.get("q"), 20, 95, 60)
        fps = _clamp(q.get("fps"), 1, 30, 12)
        br = backend.acquire(mon_id, w, quality, fps)
        try:
            seq, jpeg = br.wait_frame(-1, 0)
            deadline = time.time() + 8
            while jpeg is None and time.time() < deadline:       # première image : avant d'envoyer le moindre en-tête
                seq, jpeg = br.wait_frame(0, 0.5)
            if jpeg is None:
                backend.close_session()                           # flux muet : on repart d'une session neuve
                return self._json({"error": "pas d'image reçue de l'écran"}, 504)
            if single:
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpeg)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(jpeg)
                return
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            last_seq, sent_at, min_gap = -1, 0.0, 1.0 / fps
            while True:
                seq, jpeg = br.wait_frame(last_seq, 0.5)
                now = time.time()
                if seq == last_seq and now - sent_at < KEEPALIVE_S:
                    continue
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpeg))
                self.wfile.write(jpeg)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
                last_seq, sent_at = seq, now
        finally:
            backend.release(br)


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
    """Socket fournie par systemd (LISTEN_FDS) ou, à défaut, créée ici (lancement à la main)."""
    if os.environ.get("LISTEN_PID") == str(os.getpid()) and int(os.environ.get("LISTEN_FDS", "0")) >= 1:
        return socket.socket(fileno=3)
    path = os.environ.get("FANCTL_SCREEN_SOCKET") or os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "fanctl-screen.sock")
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
    global backend
    logging.basicConfig(level=os.environ.get("FANCTL_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    Gst.init(None)
    threading.Thread(target=GLib.MainLoop().run, daemon=True, name="glib").start()
    backend = Backend()
    server = UnixServer(listening_socket())
    threading.Thread(target=server.serve_forever, daemon=True, name="http").start()
    try:
        while True:
            time.sleep(1)
            backend.reap()
            idle = time.time() - max(last_activity, backend.last_use)
            if backend.viewers() == 0 and backend.rd_path and idle > SESSION_IDLE_S:
                backend.close_session()
            if backend.viewers() == 0 and idle > IDLE_EXIT_S:
                log.info("inactif depuis %ds : arrêt", idle)
                break
    finally:
        backend.close_session()


if __name__ == "__main__":
    main()
