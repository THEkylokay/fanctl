// Clavier AZERTY français, coupé en deux moitiés (gauche / droite) pour le mode paysage plein écran.
// Touche caractère : { base, shift, alt (AltGr), w } ; touche spéciale : { sym, label, w } ;
// modificateur collant : { mod, label, w }. `join` : les deux moitiés d'une même touche (barre d'espace).
const c = (base, shift, alt, w = 1) => ({ t: 'char', base, shift: shift ?? base.toUpperCase(), alt, w })
const s = (label, sym, w = 1, extra = {}) => ({ t: 'sym', label, sym, w, ...extra })
const m = (label, mod, w = 1) => ({ t: 'mod', label, mod, w })
const letters = (str) => [...str].map((ch) => c(ch))
const fkeys = (a, b) => Array.from({ length: b - a + 1 }, (_, i) => s('F' + (a + i), 'F' + (a + i), 1, { small: true }))

export const LEFT = [
  [s('Échap', 'Escape', 1.5, { small: true }), ...fkeys(1, 6)],
  [c('²', '²'), c('&', '1'), c('é', '2', '~'), c('"', '3', '#'), c("'", '4', '{'), c('(', '5', '['), c('-', '6', '|')],
  [s('Tab', 'Tab', 1.5, { small: true }), ...letters('a'), c('z'), c('e', undefined, '€'), c('r'), c('t'), c('y')],
  [m('⇪', 'Caps', 1.75), ...letters('qsdfgh')],
  [m('⇧', 'Shift', 1.25), c('<', '>'), ...letters('wxcvb')],
  [m('Ctrl', 'Control', 1.25), m('⊞', 'Super', 1.25), m('Alt', 'Alt', 1.25), s(' ', 'Space', 4, { join: 'space' })],
]
export const RIGHT = [
  [...fkeys(7, 12), s('Ins', 'Insert', 1, { small: true }), s('Supp', 'Delete', 1, { small: true })],
  [c('è', '7', '`'), c('_', '8', '\\'), c('ç', '9', '^'), c('à', '0', '@'), c(')', '°', ']'), c('=', '+', '}'), s('⌫', 'BackSpace', 2.5)],
  [...letters('uiop'), c('^', '¨'), c('$', '£', '¤'), s('Déb', 'Home', 1, { small: true }), s('Pg↑', 'PageUp', 1, { small: true })],
  [...letters('jklm'), c('ù', '%'), c('*', 'µ'), s('⏎', 'Enter', 1.5), s('Fin', 'End', 1, { small: true }), s('Pg↓', 'PageDown', 1, { small: true })],
  [c('n'), c(',', '?'), c(';', '.'), c(':', '/'), c('!', '§'), m('⇧', 'Shift', 1.5), s('↑', 'Up')],
  [s(' ', 'Space', 2.5, { join: 'space' }), m('AltGr', 'AltGr', 1.25), m('Ctrl', 'Control', 1.25), s('←', 'Left'), s('↓', 'Down'), s('→', 'Right')],
]

// Clavier entier : même rangées, moitiés recollées (les touches `join` fusionnent en une seule).
export const ALL = LEFT.map((row, i) => {
  const out = [...row]
  for (const k of RIGHT[i]) {
    const last = out[out.length - 1]
    if (k.join && last && last.join === k.join) out[out.length - 1] = { ...last, w: last.w + k.w }
    else out.push(k)
  }
  return out
})
export const UNITS = (rows) => Math.max(...rows.map((r) => r.reduce((a, k) => a + k.w, 0)))
