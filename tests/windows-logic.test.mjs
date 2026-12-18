// node --test tests/windows-logic.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import {buildLayout, resolveTarget, locate, learn, migrateDeja} from '../share/gnome-shell/extensions/fanctl-windows@kylokay.local/logic.js';

// The layout of this desktop; Mutter's index order is what changes per boot.
const logical = [
  {x: 5560, y: 604, primary: false, monitors: [['DVI-I-1', 'GSM', 'LG ULTRAGEAR', '0x0007a9c8']]},
  {x: 3000, y: 244, primary: true, monitors: [['HDMI-1', 'HKC', 'E2721H', '0000000000001']]},
  {x: 0, y: 840, primary: false, monitors: [['eDP-1', 'BOE', '0x0c76', '0x00000000']]},
  {x: 1920, y: 0, primary: false, monitors: [['DVI-I-2', 'HKC', 'N01', '0000000000001']]},
];
const shellA = [[5560, 604, 1920, 1080], [3000, 244, 2560, 1440], [0, 840, 1920, 1080], [1920, 0, 1080, 1920]];
const mk = (order) => order.map((i, idx) => ({index: idx, x: shellA[i][0], y: shellA[i][1], width: shellA[i][2], height: shellA[i][3]}));

test('keys are EDID based and independent of the Mutter index order', () => {
  const a = buildLayout(logical, mk([0, 1, 2, 3]));
  const b = buildLayout(logical, mk([3, 2, 1, 0]));   // another boot: indices reversed
  const key = (l, c) => l.find((m) => m.connector === c);
  assert.equal(key(a, 'HDMI-1').key, 'HKC|E2721H|0000000000001');
  assert.equal(key(a, 'HDMI-1').index, 1);
  assert.equal(key(b, 'HDMI-1').index, 2);
  assert.equal(key(a, 'HDMI-1').key, key(b, 'HDMI-1').key);
});

test('a rule lands on the same physical screen whatever the index order', () => {
  const rule = {screen: 'HKC|E2721H|0000000000001', x: 100, y: 50, w: 800, h: 600};
  for (const order of [[0, 1, 2, 3], [3, 2, 1, 0], [2, 0, 3, 1]]) {
    const t = resolveTarget(rule, buildLayout(logical, mk(order)));
    assert.equal(t.x, 3100); assert.equal(t.y, 294);
    assert.equal(t.index, order.indexOf(1));
  }
});

test('unplugged screen: no target (the window is left alone)', () => {
  const layout = buildLayout(logical, mk([0, 1, 2, 3])).filter((m) => m.connector !== 'HDMI-1');
  assert.equal(resolveTarget({screen: 'HKC|E2721H|0000000000001', x: 0, y: 0, w: 500, h: 500}, layout), null);
  assert.equal(resolveTarget({screen: null, x: 0, y: 0, w: 500, h: 500}, layout), null);
});

test('size and position are clamped inside the screen', () => {
  const layout = buildLayout(logical, mk([0, 1, 2, 3]));
  const t = resolveTarget({screen: 'BOE|0x0c76|0x00000000', x: 1800, y: 1000, w: 4000, h: 4000}, layout);
  assert.equal(t.w, 1920); assert.equal(t.h, 1080); assert.equal(t.x, 0); assert.equal(t.y, 840);
});

test('learn stores a position relative to the screen and keeps the size when maximized', () => {
  const layout = buildLayout(logical, mk([0, 1, 2, 3]));
  const r = learn({id: 'x', enabled: true}, {x: 3100, y: 294, width: 800, height: 600}, layout, {maximized: false, workspace: 0});
  assert.deepEqual([r.screen, r.x, r.y, r.w, r.h], ['HKC|E2721H|0000000000001', 100, 50, 800, 600]);
  const m = learn(r, {x: 3000, y: 244, width: 2560, height: 1440}, layout, {maximized: true, workspace: 0});
  assert.equal(m.maximized, true); assert.equal(m.w, 800);
  assert.equal(learn(r, {x: -5000, y: -5000, width: 10, height: 10}, layout), null);
});

test('migration from Deja Window uses the coordinates, not its stale monitor index', () => {
  const layout = buildLayout(logical, mk([0, 1, 2, 3]));
  const rules = migrateDeja({
    'org.gnome.TextEditor': {monitor: 0, x: 2845, y: 569, width: 786, height: 753, maximized: false, workspace: 0},
    Tk: {monitor: 3, x: -154, y: 782, width: 2229, height: 1196, workspace: 0},
    vlc: {x: 2746, y: 645, width: 908, height: 716},
  }, layout);
  // 2845+393 = 3238 is inside HDMI-1 (3000..5560), whatever "monitor 0" meant that day
  assert.equal(rules['org.gnome.TextEditor'].screen, 'HKC|E2721H|0000000000001');
  assert.equal(rules['org.gnome.TextEditor'].x, 2845 - 3000 < 0 ? 0 : 2845 - 3000);
  assert.ok(rules.Tk.screen);   // the centre lies on a real screen
});
