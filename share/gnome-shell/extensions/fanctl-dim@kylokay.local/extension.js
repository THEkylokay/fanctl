import St from 'gi://St';
import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

// Voile noir par écran. Pilotage : D-Bus session org.fanctl.Dim /org/fanctl/Dim
//   List() -> JSON [{index,x,y,w,h,primary,level}]   level = luminosité 0.1..1 (1 = pas de voile)
//   SetLevel(x, y, level)   écran identifié par sa position logique (x,y)
const MIN_LEVEL = 0.1;
const IFACE = `<node><interface name="org.fanctl.Dim">
  <method name="List"><arg type="s" direction="out" name="json"/></method>
  <method name="SetLevel"><arg type="i" direction="in" name="x"/><arg type="i" direction="in" name="y"/><arg type="d" direction="in" name="level"/></method>
</interface></node>`;

export default class FanctlDim extends Extension {
    enable() {
        this._overlays = [];
        this._levels = {};   // "x,y" -> level, conservé tant que la session tourne
        this._file = Gio.File.new_for_path(GLib.build_filenamev([GLib.get_user_config_dir(), 'fanctl', 'dim-levels.json']));
        this._levels = this._load();
        this._monitorsId = Main.layoutManager.connect('monitors-changed', () => this._rebuild());
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE, this);
        this._dbus.export(Gio.DBus.session, '/org/fanctl/Dim');
        this._ownerId = Gio.bus_own_name_on_connection(Gio.DBus.session, 'org.fanctl.Dim', Gio.BusNameOwnerFlags.NONE, null, null);
        this._rebuild();
    }

    disable() {
        if (this._monitorsId) Main.layoutManager.disconnect(this._monitorsId);
        this._monitorsId = null;
        this._clear();
        this._dbus?.unexport();
        this._dbus = null;
        if (this._ownerId) Gio.bus_unown_name(this._ownerId);
        this._ownerId = null;
    }

    _key(m) { return `${m.x},${m.y}`; }

    _load() {
        try {
            const [ok, bytes] = this._file.load_contents(null);
            if (ok) return JSON.parse(new TextDecoder().decode(bytes));
        } catch (e) { /* pas encore de fichier */ }
        return {};
    }

    _save() {
        try {
            GLib.mkdir_with_parents(this._file.get_parent().get_path(), 0o755);
            this._file.replace_contents(new TextEncoder().encode(JSON.stringify(this._levels)), null, false, Gio.FileCreateFlags.NONE, null);
        } catch (e) { console.error(`fanctl Dim: sauvegarde impossible: ${e}`); }
    }

    _clear() {
        for (const o of this._overlays) {
            Main.layoutManager.removeChrome(o);
            o.destroy();
        }
        this._overlays = [];
    }

    _level(m) { return Math.min(1, Math.max(MIN_LEVEL, this._levels[this._key(m)] ?? 1)); }

    _rebuild() {
        this._clear();
        for (const m of Main.layoutManager.monitors) {
            const o = new St.Widget({
                style: 'background-color: black;',
                x: m.x, y: m.y, width: m.width, height: m.height,
                reactive: false, can_focus: false, track_hover: false,
                opacity: Math.round((1 - this._level(m)) * 255),
            });
            Main.layoutManager.addChrome(o, {affectsStruts: false, trackFullscreen: false});
            this._overlays.push(o);
        }
    }

    List() {
        const mons = Main.layoutManager.monitors;
        return JSON.stringify(mons.map((m, i) => ({
            index: i, x: m.x, y: m.y, w: m.width, h: m.height,
            primary: i === Main.layoutManager.primaryIndex, level: this._level(m),
        })));
    }

    SetLevel(x, y, level) {
        const mons = Main.layoutManager.monitors;
        const i = mons.findIndex(m => m.x === x && m.y === y);
        if (i < 0) return;
        const lv = Math.min(1, Math.max(MIN_LEVEL, level));
        this._levels[this._key(mons[i])] = lv;
        this._overlays[i].opacity = Math.round((1 - lv) * 255);
        this._save();
    }
}
