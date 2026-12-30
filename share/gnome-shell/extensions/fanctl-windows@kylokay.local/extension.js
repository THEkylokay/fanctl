import Meta from 'gi://Meta';
import GLib from 'gi://GLib';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {buildLayout, resolveTarget, learn, sameRule, migrateDeja} from './logic.js';

// fanctl Windows: puts each window back on the right SCREEN (identified by its EDID, not by Mutter's
// per-boot monitor number) with the right size. One rule per application (WM_CLASS), kept in
// ~/.config/fanctl/windows.json and edited from the fanctl web UI over D-Bus (org.fanctl.Windows).
//
// Rule: {id, enabled, auto, screen: "vendor|product|serial", x, y, w, h, maximized, workspace}
//   x, y are relative to the screen's top-left corner. auto = follow the window when I move it.
//
// Safety rules: a rule whose screen is not connected is skipped (never "any screen"), nothing is
// learned while that is the case or while the monitors are still settling after a hot-plug.

const IFACE = `<node><interface name="org.fanctl.Windows">
  <method name="State"><arg type="s" direction="out" name="json"/></method>
  <method name="SetRule"><arg type="s" direction="in" name="json"/><arg type="s" direction="out" name="json"/></method>
  <method name="DeleteRule"><arg type="s" direction="in" name="id"/></method>
  <method name="Capture"><arg type="s" direction="in" name="id"/><arg type="s" direction="out" name="json"/></method>
  <method name="Apply"><arg type="s" direction="in" name="id"/><arg type="i" direction="out" name="n"/></method>
  <method name="ApplyAll"><arg type="i" direction="out" name="n"/></method>
  <method name="SetOptions"><arg type="s" direction="in" name="json"/></method>
</interface></node>`;

const SETTLE_MS = 8000;        // no learning while monitors are (re)appearing
const AFTER_APPLY_MS = 2500;   // geometry changes right after we placed a window are ours, not the user's
const LEARN_DELAY_MS = 1200;   // debounce while the user drags / resizes
const REAPPLY_DELAY_MS = 1500; // after a layout change, wait for the shell to finish before re-placing
// A new window is still "settling" for this long: toolkits restore their OWN maximized state / size a few
// seconds after the first frame (Electron, Chromium, Qt, GTK4) and Mutter may auto-maximize big new windows.
// During that time we keep putting the window back where its rule says, and we never LEARN from it.
// Right after the login (a dozen apps autostarting, DisplayLink screens appearing) it is longer; for a window the
// user opens later it is short. And it ENDS THE MOMENT THE USER TOUCHES THE WINDOW (grabs it to move / resize it, or
// clicks / types in it): from then on the window is theirs, we never move it again.
const GRACE_MS = 8000;
const GRACE_LATER_MS = 4000;
const LOGIN_PHASE_MS = 90000;
const PLACE_STEPS_MS = [120, 900, 2200, 4000, 8000];
const USER_INPUT_GUARD_MS = 250; // input this soon after the window appeared is the click / key that launched it
const REPAIR_DELAY_MS = 200;   // a window that maximizes itself during its grace period is repaired this fast
const MAX_BOTH = Meta.MaximizeFlags?.BOTH;

const maxArgs = (fn) => (typeof fn === 'function' && fn.length > 0 && MAX_BOTH !== undefined ? [MAX_BOTH] : []);

export default class FanctlWindows extends Extension {
    enable() {
        this._file = Gio.File.new_for_path(GLib.build_filenamev([GLib.get_user_config_dir(), 'fanctl', 'windows.json']));
        this._data = this._load();
        this._layout = [];
        this._handles = new Map();      // MetaWindow -> {ids, appliedAt, learnTimer}
        this._timers = new Set();
        this._settleUntil = Date.now() + SETTLE_MS;
        this._enabledAt = Date.now();

        this._refreshLayout(() => {
            this._importDejaOnce();
            this._applyAll();
        });

        this._monitorsId = Main.layoutManager.connect('monitors-changed', () => {
            this._settleUntil = Date.now() + SETTLE_MS;
            this._refreshLayout(() => {
                if (this._data.options.reapply_on_layout) this._later(REAPPLY_DELAY_MS, () => this._applyAll());
            });
        });
        this._createdId = global.display.connect('window-created', (_d, win) => this._track(win));
        // The user takes the window (drag, resize, keyboard move): from now on the window is theirs.
        this._grabId = global.display.connect('grab-op-begin', (_d, win) => { if (win) this._userTook(win); });
        // A click or a key press in a window that is still settling (maximize button, double-click on the title bar,
        // typing in it...) means the same.
        this._inputId = global.stage.connect('captured-event', (_a, ev) => {
            const t = ev.type();
            if (t === Clutter.EventType.BUTTON_PRESS || t === Clutter.EventType.KEY_PRESS || t === Clutter.EventType.TOUCH_BEGIN) {
                const w = global.display.focus_window;
                const h = w && this._handles?.get(w);
                if (h && !h.user && Date.now() - h.born > USER_INPUT_GUARD_MS && Date.now() - h.born < h.grace) this._userTook(w);
            }
            return Clutter.EVENT_PROPAGATE;
        });
        // Place the window as soon as it is shown (before the first frame is painted when possible), not 120 ms later.
        this._mapId = global.window_manager.connect('map', (_wm, actor) => {
            const w = actor.meta_window;
            const h = this._handles?.get(w);
            if (h && !h.user && Date.now() - h.born < h.grace) this._applyWin(w, true);   // only the first map, never a later one
        });
        for (const actor of global.get_window_actors()) this._track(actor.meta_window);

        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE, this);
        this._dbus.export(Gio.DBus.session, '/org/fanctl/Windows');
        this._ownerId = Gio.bus_own_name_on_connection(Gio.DBus.session, 'org.fanctl.Windows', Gio.BusNameOwnerFlags.NONE, null, null);
    }

    disable() {
        if (this._monitorsId) Main.layoutManager.disconnect(this._monitorsId);
        if (this._createdId) global.display.disconnect(this._createdId);
        if (this._grabId) global.display.disconnect(this._grabId);
        if (this._inputId) global.stage.disconnect(this._inputId);
        if (this._mapId) global.window_manager.disconnect(this._mapId);
        this._monitorsId = this._createdId = this._grabId = this._inputId = this._mapId = null;
        for (const win of [...this._handles.keys()]) this._untrack(win);
        for (const id of this._timers) GLib.source_remove(id);
        this._timers.clear();
        if (this._saveTimer) { GLib.source_remove(this._saveTimer); this._saveTimer = 0; this._saveNow(); }
        this._dbus?.unexport();
        this._dbus = null;
        if (this._ownerId) Gio.bus_unown_name(this._ownerId);
        this._ownerId = null;
        this._handles = null;
        this._data = null;
    }

    // ---------------------------------------------------------------- persistence

    _load() {
        const empty = {version: 1, options: {enabled: true, auto_create: true, reapply_on_layout: true}, rules: {}};
        try {
            const [ok, bytes] = this._file.load_contents(null);
            if (ok) {
                const d = JSON.parse(new TextDecoder().decode(bytes));
                return {...empty, ...d, options: {...empty.options, ...(d.options ?? {})}, rules: d.rules ?? {}};
            }
        } catch (e) { /* no file yet */ }
        return empty;
    }

    _saveSoon() {
        if (this._saveTimer) return;
        this._saveTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 1500, () => {
            this._saveTimer = 0;
            this._saveNow();
            return GLib.SOURCE_REMOVE;
        });
    }

    _saveNow() {
        try {
            GLib.mkdir_with_parents(this._file.get_parent().get_path(), 0o755);
            this._file.replace_contents(new TextEncoder().encode(JSON.stringify(this._data, null, 1)), null, false, Gio.FileCreateFlags.NONE, null);
        } catch (e) { console.error(`fanctl Windows: cannot save: ${e}`); }
    }

    _later(ms, fn) {
        const id = GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
            this._timers.delete(id);
            try { fn(); } catch (e) { console.error(`fanctl Windows: ${e}`); }
            return GLib.SOURCE_REMOVE;
        });
        this._timers.add(id);
    }

    // ---------------------------------------------------------------- screens

    _refreshLayout(done) {
        const shell = Main.layoutManager.monitors.map((m, i) => ({index: i, x: m.x, y: m.y, width: m.width, height: m.height}));
        Gio.DBus.session.call('org.gnome.Mutter.DisplayConfig', '/org/gnome/Mutter/DisplayConfig',
            'org.gnome.Mutter.DisplayConfig', 'GetCurrentState', null, null, Gio.DBusCallFlags.NONE, 3000, null,
            (conn, res) => {
                try {
                    const v = conn.call_finish(res).recursiveUnpack();
                    const logical = v[2].map((l) => ({x: l[0], y: l[1], primary: l[4], monitors: l[5]}));
                    this._layout = buildLayout(logical, shell);
                } catch (e) {
                    console.error(`fanctl Windows: display config unreadable: ${e}`);
                }
                done?.();
            });
    }

    // One-time import of what Deja Window had learned. Its saved monitor numbers are stale, but its
    // absolute coordinates are not: the screen that contains the saved point is the real target.
    _importDejaOnce() {
        if (this._data.options.deja_imported || !this._layout.length) return;
        this._data.options.deja_imported = true;
        try {
            const dir = GLib.build_filenamev([GLib.get_user_data_dir(), 'gnome-shell', 'extensions', 'deja-window@mcast.gnomext.com', 'schemas']);
            if (!GLib.file_test(dir, GLib.FileTest.IS_DIR)) return;
            const src = Gio.SettingsSchemaSource.new_from_directory(dir, Gio.SettingsSchemaSource.get_default(), false);
            const schema = src.lookup('org.gnome.shell.extensions.deja-window', false);
            if (!schema) return;
            const states = JSON.parse(new Gio.Settings({settings_schema: schema}).get_string('window-app-states'));
            const rules = migrateDeja(states, this._layout);
            for (const [id, r] of Object.entries(rules)) if (!this._data.rules[id]) this._data.rules[id] = r;
            console.log(`fanctl Windows: imported ${Object.keys(rules).length} rules from Deja Window`);
        } catch (e) {
            console.error(`fanctl Windows: Deja Window import failed: ${e}`);
        }
        this._saveSoon();
    }

    // ---------------------------------------------------------------- windows

    _eligible(win) {
        try {
            return win && win.get_window_type() === Meta.WindowType.NORMAL && !win.get_transient_for() && !!win.get_wm_class();
        } catch (e) { return false; }
    }

    _track(win) {
        if (!this._handles || this._handles.has(win) || !this._eligible(win)) {
            // wm_class can arrive after the window: look again when it changes.
            if (this._handles && win && !this._handles.has(win) && !win.get_wm_class?.()) {
                const id = win.connect('notify::wm-class', () => { win.disconnect(id); this._track(win); });
            }
            return;
        }
        const h = {ids: [], appliedAt: 0, learnTimer: 0, born: Date.now(), repairTimer: 0, user: false,
            grace: Date.now() - this._enabledAt < LOGIN_PHASE_MS ? GRACE_MS : GRACE_LATER_MS};
        const on = (sig, fn) => h.ids.push(win.connect(sig, fn));
        on('position-changed', () => this._onGeometry(win));
        on('size-changed', () => this._onGeometry(win));
        on('notify::maximized-horizontally', () => this._onGeometry(win));
        on('notify::maximized-vertically', () => this._onGeometry(win));
        on('workspace-changed', () => this._onGeometry(win));
        on('unmanaged', () => this._untrack(win));
        this._handles.set(win, h);
        // Place it once the app has had a moment to map itself, then keep checking during the grace
        // period: many toolkits reposition / maximize themselves after their first frame, and after a
        // login with a dozen autostarting apps that can be several seconds later. Only the first
        // placement is unconditional; the later ones act only when the window deviates from its rule.
        PLACE_STEPS_MS.forEach((ms, i) => {
            if (i === 0 || ms <= h.grace) this._later(ms, () => { if (!this._handles?.get(win)?.user) this._applyWin(win, i > 0); });
        });
    }

    // The user grabbed / clicked / typed in the window: stop every automatic placement of it for good, and let the
    // normal learning (auto rules) take over right away, so that where they leave it is remembered.
    _userTook(win) {
        const h = this._handles?.get(win);
        if (!h || h.user) return;
        h.user = true;
        h.grace = 0;
        h.appliedAt = 0;
        if (h.repairTimer) { GLib.source_remove(h.repairTimer); this._timers.delete(h.repairTimer); h.repairTimer = 0; }
    }

    _untrack(win) {
        const h = this._handles?.get(win);
        if (!h) return;
        if (h.learnTimer) { GLib.source_remove(h.learnTimer); this._timers.delete(h.learnTimer); }
        if (h.repairTimer) { GLib.source_remove(h.repairTimer); this._timers.delete(h.repairTimer); }
        for (const id of h.ids) { try { win.disconnect(id); } catch (e) { /* already gone */ } }
        this._handles.delete(win);
    }

    _rule(win) { return this._data.rules[win.get_wm_class()] ?? null; }

    // Is the window somewhere else than its rule says (screen, size, position, maximized state)?
    _deviates(win, t) {
        const isMax = !!(win.maximized_horizontally && win.maximized_vertically);
        if (isMax !== t.maximized) return true;
        if (isMax) return win.get_monitor() !== t.index;
        if (win.get_monitor() !== t.index) return true;
        const r = win.get_frame_rect();
        const off = (a, b) => Math.abs(a - b) > 3;
        return (t.hasPos && (off(r.x, t.x) || off(r.y, t.y))) || (t.hasSize && (off(r.width, t.w) || off(r.height, t.h)));
    }

    _applyWin(win, onlyIfDeviates = false) {
        const h = this._handles?.get(win);
        if (!h || !this._data.options.enabled || win.is_fullscreen?.()) return false;
        const rule = this._rule(win);
        const t = resolveTarget(rule, this._layout);
        if (!t) return false;
        try {
            if (onlyIfDeviates && !this._deviates(win, t)) return false;
            h.appliedAt = Date.now();
            const wasMax = win.maximized_horizontally || win.maximized_vertically;
            if (wasMax) win.unmaximize(...maxArgs(win.unmaximize));
            if (win.get_monitor() !== t.index) win.move_to_monitor(t.index);
            if (t.hasSize || t.hasPos) {
                const r = win.get_frame_rect();
                win.move_resize_frame(true, t.hasPos ? t.x : r.x, t.hasPos ? t.y : r.y, t.hasSize ? t.w : r.width, t.hasSize ? t.h : r.height);
            }
            if (Number.isInteger(rule.workspace) && rule.workspace >= 0 && rule.workspace < global.workspace_manager.get_n_workspaces())
                win.change_workspace_by_index(rule.workspace, false);
            if (t.maximized) win.maximize(...maxArgs(win.maximize));
            h.appliedAt = Date.now();
            return true;
        } catch (e) {
            console.error(`fanctl Windows: cannot place ${win.get_wm_class()}: ${e}`);
            return false;
        }
    }

    _applyAll(id = null) {
        if (!this._handles) return 0;
        let n = 0;
        for (const win of this._handles.keys()) {
            if (id && win.get_wm_class() !== id) continue;
            if (this._applyWin(win)) n++;
        }
        return n;
    }

    // ---------------------------------------------------------------- learning

    _onGeometry(win) {
        const h = this._handles?.get(win);
        if (!h || !this._data.options.enabled) return;
        if (Date.now() - h.born < h.grace) {
            // The window is still settling: what it does now is the app's own doing, not the user's.
            // Don't learn; if it maximized itself against its rule, put it back right away.
            if (!h.repairTimer) {
                h.repairTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, REPAIR_DELAY_MS, () => {
                    this._timers.delete(h.repairTimer);
                    h.repairTimer = 0;
                    try { if (!h.user) this._applyWin(win, true); } catch (e) { console.error(`fanctl Windows: ${e}`); }
                    return GLib.SOURCE_REMOVE;
                });
                this._timers.add(h.repairTimer);
            }
            return;
        }
        if (h.learnTimer) { GLib.source_remove(h.learnTimer); this._timers.delete(h.learnTimer); }
        h.learnTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, LEARN_DELAY_MS, () => {
            this._timers.delete(h.learnTimer);
            h.learnTimer = 0;
            try { this._learnWin(win, false); } catch (e) { console.error(`fanctl Windows: ${e}`); }
            return GLib.SOURCE_REMOVE;
        });
        this._timers.add(h.learnTimer);
    }

    // force = explicit "Capture" request: ignores the safety delays and the rule's auto flag.
    _learnWin(win, force) {
        const h = this._handles?.get(win);
        if (!h || win.is_fullscreen?.()) return null;
        const id = win.get_wm_class();
        const rule = this._data.rules[id] ?? null;
        const now = Date.now();
        if (!force) {
            if (now < this._settleUntil || now - h.appliedAt < AFTER_APPLY_MS || now - h.born < h.grace) return null;
            if (rule && (rule.auto === false || rule.enabled === false)) return null;
            if (!rule && !this._data.options.auto_create) return null;
            // The rule's screen is unplugged: this window is wherever it landed, not where the user wants it.
            if (rule?.screen && !this._layout.some((l) => l.key === rule.screen)) return null;
        }
        const maximized = win.maximized_horizontally && win.maximized_vertically;
        const ws = win.get_workspace()?.index() ?? null;
        const next = learn(rule ?? {id, enabled: true, auto: true}, win.get_frame_rect(), this._layout, {maximized, workspace: win.on_all_workspaces ? null : ws});
        if (!next) return null;
        next.id = id;
        if (!sameRule(rule, next)) {
            this._data.rules[id] = next;
            this._saveSoon();
        }
        return next;
    }

    _windowsOf(id) {
        return [...(this._handles?.keys() ?? [])].filter((w) => w.get_wm_class() === id);
    }

    // ---------------------------------------------------------------- D-Bus

    State() {
        const open = {};
        for (const win of this._handles.keys()) {
            const id = win.get_wm_class();
            (open[id] ??= []).push(win.get_title() ?? '');
        }
        return JSON.stringify({options: this._data.options, rules: this._data.rules, layout: this._layout, open});
    }

    SetRule(json) {
        const r = JSON.parse(json);
        if (!r.id || typeof r.id !== 'string') throw new Error('rule without id');
        const prev = this._data.rules[r.id] ?? {};
        const num = (v) => (v === null || v === undefined || v === '' || !Number.isFinite(Number(v)) ? null : Math.round(Number(v)));
        const rule = {
            id: r.id,
            enabled: r.enabled !== false,
            auto: r.auto !== false,
            screen: r.screen ? String(r.screen) : null,
            x: num(r.x), y: num(r.y), w: num(r.w), h: num(r.h),
            maximized: !!r.maximized,
            workspace: num(r.workspace),
        };
        this._data.rules[r.id] = {...prev, ...rule};
        this._saveSoon();
        this._later(50, () => this._applyAll(r.id));
        return JSON.stringify(this._data.rules[r.id]);
    }

    DeleteRule(id) {
        delete this._data.rules[id];
        this._saveSoon();
    }

    Capture(id) {
        const wins = this._windowsOf(id);
        if (!wins.length) throw new Error(`no open window for ${id}`);
        const next = this._learnWin(wins[0], true);
        if (!next) throw new Error('window is on no known screen');
        this._saveSoon();
        return JSON.stringify(next);
    }

    Apply(id) { return this._applyAll(id); }

    ApplyAll() { return this._applyAll(); }

    SetOptions(json) {
        const o = JSON.parse(json);
        for (const k of ['enabled', 'auto_create', 'reapply_on_layout'])
            if (typeof o[k] === 'boolean') this._data.options[k] = o[k];
        this._saveSoon();
    }
}
