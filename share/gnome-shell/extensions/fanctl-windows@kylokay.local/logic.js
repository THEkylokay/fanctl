// Pure logic of the fanctl Windows extension: no GNOME imports, so it can be unit-tested with node.
//
// Why this exists: Mutter numbers monitors (0, 1, 2...) in an order that changes from one boot to
// the next (DisplayLink screens enumerate late and in any order). Window managers that remember
// "monitor 2" therefore put windows on the wrong screen. Here a screen is identified by its EDID
// (vendor|product|serial, the same key fanctl uses everywhere), and a window's place is stored
// RELATIVE to that screen's top-left corner, so it survives any renumbering or layout move.

export const MIN_SIZE = 120;

// Same key format as fanctl's app/display.py: EDID triple, with "@connector" when it is ambiguous.
export function edidKey(spec) {
    return [spec[1] ?? '', spec[2] ?? '', spec[3] ?? ''].join('|');
}

// logical: Mutter GetCurrentState logical monitors [{x, y, primary, monitors: [[connector, vendor, product, serial], ...]}]
// shell:   Main.layoutManager.monitors [{index, x, y, width, height}] (logical pixels)
// -> [{index, key, connector, x, y, w, h, primary}]
export function buildLayout(logical, shell) {
    const out = [];
    for (const lm of logical) {
        const spec = lm.monitors?.[0];
        if (!spec) continue;
        const sm = shell.find((s) => s.x === lm.x && s.y === lm.y);
        if (!sm) continue;
        out.push({
            index: sm.index, key: edidKey(spec), connector: spec[0],
            x: sm.x, y: sm.y, w: sm.width, h: sm.height, primary: !!lm.primary,
            _empty: !(spec[1] || spec[2] || spec[3]),
        });
    }
    const count = {};
    for (const m of out) count[m.key] = (count[m.key] ?? 0) + 1;
    for (const m of out) {
        if (count[m.key] > 1 || m._empty) m.key += '@' + m.connector;
        delete m._empty;
    }
    return out;
}

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

// Where a rule wants its window now. null = the rule's screen is not connected (leave the window alone).
export function resolveTarget(rule, layout) {
    if (!rule || rule.enabled === false || !rule.screen) return null;
    const m = layout.find((l) => l.key === rule.screen);
    if (!m) return null;
    const w = clamp(Math.round(rule.w ?? 0), MIN_SIZE, m.w);
    const h = clamp(Math.round(rule.h ?? 0), MIN_SIZE, m.h);
    const hasSize = Number.isFinite(rule.w) && Number.isFinite(rule.h) && rule.w > 0 && rule.h > 0;
    const hasPos = Number.isFinite(rule.x) && Number.isFinite(rule.y);
    return {
        index: m.index, key: m.key, hasSize, hasPos,
        x: m.x + clamp(Math.round(rule.x ?? 0), 0, Math.max(0, m.w - (hasSize ? w : MIN_SIZE))),
        y: m.y + clamp(Math.round(rule.y ?? 0), 0, Math.max(0, m.h - (hasSize ? h : MIN_SIZE))),
        w, h, maximized: !!rule.maximized,
    };
}

// The screen holding most of a rectangle (absolute coordinates), or null if it is on none.
export function locate(rect, layout) {
    let best = null;
    let bestArea = 0;
    for (const m of layout) {
        const iw = Math.min(rect.x + rect.width, m.x + m.w) - Math.max(rect.x, m.x);
        const ih = Math.min(rect.y + rect.height, m.y + m.h) - Math.max(rect.y, m.y);
        if (iw > 0 && ih > 0 && iw * ih > bestArea) { best = m; bestArea = iw * ih; }
    }
    return best;
}

// A rule updated from what the window looks like now. A maximized window only tells us "maximized
// on that screen": its rectangle is the whole screen, which would wipe the remembered normal size.
export function learn(rule, rect, layout, {maximized = false, workspace = null} = {}) {
    const m = locate(rect, layout);
    if (!m) return null;
    const next = {...(rule ?? {}), screen: m.key, maximized: !!maximized};
    if (!maximized) {
        next.x = rect.x - m.x;
        next.y = rect.y - m.y;
        next.w = rect.width;
        next.h = rect.height;
    }
    if (workspace !== null && workspace !== undefined) next.workspace = workspace;
    return next;
}

export function sameRule(a, b) {
    const keys = ['screen', 'x', 'y', 'w', 'h', 'maximized', 'workspace', 'enabled', 'auto'];
    return keys.every((k) => (a?.[k] ?? null) === (b?.[k] ?? null));
}

// Rules from Deja Window's saved states, which only know a Mutter index and absolute coordinates.
// The index is useless (it changes per boot) but the coordinates are stable, since the layout comes from
// monitors.xml: the screen that CONTAINS the saved point is the real target.
export function migrateDeja(states, layout) {
    const rules = {};
    for (const [id, s] of Object.entries(states ?? {})) {
        if (!s || typeof s !== 'object') continue;
        const hasPos = Number.isFinite(s.x) && Number.isFinite(s.y);
        const hasSize = Number.isFinite(s.width) && Number.isFinite(s.height) && s.width > 50 && s.height > 50;
        const rect = {x: s.x ?? 0, y: s.y ?? 0, width: s.width ?? 0, height: s.height ?? 0};
        const centre = {x: rect.x + rect.width / 2, y: rect.y + rect.height / 2, width: 1, height: 1};
        const m = hasPos ? (locate(centre, layout) ?? locate({...rect, width: rect.width || 1, height: rect.height || 1}, layout)) : null;
        const rule = {id, enabled: true, auto: true, screen: m ? m.key : null,
            maximized: !!s.maximized, workspace: Number.isInteger(s.workspace) && s.workspace >= 0 ? s.workspace : null};
        if (m && hasPos) { rule.x = Math.max(0, rect.x - m.x); rule.y = Math.max(0, rect.y - m.y); }
        if (hasSize) { rule.w = s.width; rule.h = s.height; }
        rules[id] = rule;
    }
    return rules;
}
