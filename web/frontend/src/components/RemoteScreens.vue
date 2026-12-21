<template>
  <section class="card rm-card">
    <h2>Bureau à distance</h2>

    <p class="status-line" v-if="!info">Chargement…</p>

    <!-- Désactivé : rien ne tourne, aucune route ne répond -->
    <template v-else-if="!info.enabled">
      <p class="help-text">
        Voir les écrans du PC en direct depuis ce navigateur (téléphone compris), et au besoin les piloter :
        le doigt devient la souris sur l'écran touché, le clavier apparaît à la demande.
        Désactivé par défaut. La vue ne donne aucun pouvoir ; la souris et le clavier se débloquent séparément,
        en retapant le mot de passe fanctl.
      </p>
      <div class="btn-row"><button class="btn" :disabled="busy" @click="enable(true)">▶️ Activer le bureau à distance</button></div>
    </template>

    <template v-else>
      <div class="rm-bar">
        <div class="rm-chips">
          <button class="btn" :class="{ active: view === 'all' }" @click="view = 'all'">🗺️ Tous</button>
          <button v-for="m in monitors" :key="m.id" class="btn" :class="{ active: view === m.id }"
                  :title="m.name" @click="view = m.id">{{ m.id }}</button>
        </div>
        <select class="rm-quality" v-model="quality" title="Qualité / fluidité de l'image">
          <option value="eco">Éco</option>
          <option value="normal">Normal</option>
          <option value="fluid">Fluide</option>
        </select>
        <button class="btn" :class="{ active: boost }" @click="boost = !boost"
                title="Afficher tous les écrans au même niveau de luminosité (annule l'effet des voiles dans cette page seulement)">☀️</button>
        <button class="btn" @click="fullscreen" title="Plein écran">⛶</button>
      </div>

      <div class="rm-bar">
        <button class="btn" :class="{ active: info.armed }" :disabled="busy" @click="toggleControls">
          {{ info.armed ? '🖱️ Contrôles activés' : '🔒 Activer les contrôles' }}
        </button>
        <template v-if="info.armed">
          <button class="btn" :class="{ active: dragMode }" @click="dragMode = !dragMode"
                  title="Un doigt qui glisse = bouton gauche maintenu (déplacer une fenêtre, sélectionner…)">✋ Glisser</button>
          <button class="btn" :class="{ active: kbdOpen }" @click="toggleKeyboard">⌨️ Clavier</button>
          <button class="btn" :class="{ active: keysOpen }" @click="keysOpen = !keysOpen" title="Touches spéciales">⎇ Touches</button>
        </template>
      </div>

      <div v-if="askPassword" class="unlock-row">
        <input type="password" placeholder="Mot de passe fanctl" v-model="password" ref="pwInput"
               autocomplete="current-password" @keyup.enter="armControls" />
        <button class="btn" :disabled="busy" @click="armControls">OK</button>
        <button class="btn" @click="askPassword = false; password = ''">✕</button>
      </div>
      <p class="status-line danger" v-if="controlError">{{ controlError }}</p>

      <p class="help-text" v-if="info.armed">
        1 doigt : toucher = clic · rester appuyé = clic droit · glisser = déplacer le pointeur ·
        2 doigts : défiler (ou toucher = clic droit). Désarmé automatiquement après
        {{ Math.round(info.arm_idle_s / 60) }} min sans action.
      </p>

      <div v-if="keysOpen && info.armed" class="rm-keys">
        <button v-for="k in modKeys" :key="k.sym" class="btn" :class="{ active: mods.has(k.sym) }" @click="toggleMod(k.sym)">{{ k.label }}</button>
        <button v-for="k in plainKeys" :key="k.sym" class="btn" @click="tapKey(k.sym)">{{ k.label }}</button>
      </div>

      <p class="status-line danger" v-if="loadError">{{ loadError }}</p>

      <!-- Scène : les écrans, à leur place physique -->
      <div class="rm-stage" ref="stage" :class="{ armed: info.armed }" :style="{ aspectRatio: stageRatio }">
        <div v-for="m in shownMonitors" :key="m.id" class="rm-mon" :style="monStyle(m)">
          <img :src="streams[m.id]" alt="" draggable="false" :data-mon="m.id" :style="imgStyle(m)"
               @pointerdown="onDown($event, m)" @pointermove="onMove($event, m)" @pointerup="onUp($event, m)"
               @pointercancel="onCancel($event)" @contextmenu.prevent @error="streamFailed(m.id)" />
          <span class="rm-label">{{ m.id }}</span>
          <!-- bouton discret : focus sur cet écran / retour à la vue d'ensemble -->
          <button v-if="view === 'all'" class="rm-zoom" title="Focus sur cet écran" @click.stop="view = m.id">🔍</button>
          <button v-else class="rm-zoom" title="Revenir à tous les écrans" @click.stop="view = 'all'">🗺️</button>
        </div>
      </div>

      <textarea ref="kbd" class="rm-kbd" rows="1" autocomplete="off" autocorrect="off" autocapitalize="off"
                spellcheck="false" enterkeyhint="enter" @input="onKbdInput" @beforeinput="onKbdBeforeInput"
                @keydown="onKbdKeydown" @compositionstart="composing = true" @compositionend="onCompositionEnd"
                @blur="kbdOpen = false"></textarea>

      <div class="btn-row" style="margin-top:8px;">
        <button class="btn danger-outline" :disabled="busy" @click="enable(false)">⏹️ Désactiver le bureau à distance</button>
      </div>
    </template>
  </section>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { api } from '../api.js'

const emit = defineEmits(['error'])

const info = ref(null)
const monitors = ref([])
const view = ref('all')
const quality = ref(localStorage.getItem('fanctl.remote.quality') || 'normal')
const busy = ref(false)
const loadError = ref('')
const controlError = ref('')
const askPassword = ref(false)
const password = ref('')
const pwInput = ref(null)
const stage = ref(null)
const kbd = ref(null)
const kbdOpen = ref(false)
const keysOpen = ref(false)
const dragMode = ref(false)
const composing = ref(false)
const mods = reactive(new Set())
const streams = reactive({})
let visible = !document.hidden

watch(quality, (q) => { localStorage.setItem('fanctl.remote.quality', q); restartStreams() })
watch(view, () => { restartStreams() })

// ---- état / écrans -----------------------------------------------------------------------------
async function loadInfo() {
  try {
    info.value = await api.remote()
    if (info.value.enabled) await loadMonitors()
  } catch (e) {
    emit('error', e.message)
  }
}

async function loadMonitors() {
  loadError.value = ''
  try {
    monitors.value = (await api.remoteMonitors()).monitors
    restartStreams()
  } catch (e) {
    loadError.value = e.message
  }
}

async function enable(on) {
  busy.value = true
  try {
    info.value = await api.setRemote(on)
    if (on) await loadMonitors()
    else { monitors.value = []; stopStreams(); kbdOpen.value = false }
  } catch (e) {
    emit('error', e.message)
  } finally {
    busy.value = false
  }
}

// ---- disposition -------------------------------------------------------------------------------
const bounds = computed(() => {
  const ms = monitors.value
  if (!ms.length) return { x: 0, y: 0, w: 16, h: 9 }
  const x = Math.min(...ms.map((m) => m.x)), y = Math.min(...ms.map((m) => m.y))
  return { x, y, w: Math.max(...ms.map((m) => m.x + m.w)) - x, h: Math.max(...ms.map((m) => m.y + m.h)) - y }
})
const shownMonitors = computed(() => (view.value === 'all' ? monitors.value : monitors.value.filter((m) => m.id === view.value)))
const stageRatio = computed(() => {
  if (view.value === 'all') return `${bounds.value.w} / ${bounds.value.h}`
  const m = shownMonitors.value[0]
  return m ? `${m.w} / ${m.h}` : '16 / 9'
})
// Les écrans assombris par fanctl (voile dans le compositeur) arrivent noirs : on remet tous les écrans au même niveau (gain 1/niveau du voile, au plus ×10 ; le voile lui-même n'est pas touché).
const boost = ref(localStorage.getItem('fanctl.remote.boost') !== '0')
watch(boost, (v) => localStorage.setItem('fanctl.remote.boost', v ? '1' : '0'))
function imgStyle(m) {
  return boost.value && m.dim && m.dim < 1 ? { filter: `brightness(${Math.min(10, 1 / m.dim).toFixed(2)})` } : {}
}
function monStyle(m) {
  if (view.value !== 'all') return { left: 0, top: 0, width: '100%', height: '100%' }
  const b = bounds.value
  return { left: ((m.x - b.x) / b.w) * 100 + '%', top: ((m.y - b.y) / b.h) * 100 + '%',
           width: (m.w / b.w) * 100 + '%', height: (m.h / b.h) * 100 + '%' }
}

// ---- flux vidéo --------------------------------------------------------------------------------
const PRESETS = {  // [largeur, qualité JPEG, images/s] : vue seule / vue d'ensemble
  eco:    { one: [800, 45, 6],   all: [400, 40, 4] },
  normal: { one: [1280, 60, 12], all: [640, 50, 8] },
  fluid:  { one: [1920, 70, 20], all: [800, 55, 12] },
}
let nonce = 0
function streamUrl(m) {
  const [w, q, fps] = PRESETS[quality.value][view.value === 'all' ? 'all' : 'one']
  return `/api/remote/stream?mon=${encodeURIComponent(m.id)}&w=${w}&q=${q}&fps=${fps}&n=${++nonce}`
}
// Un <img> multipart (MJPEG) retiré du DOM garde sa connexion ouverte tant que le navigateur ne l'a pas
// ramassé : on le détourne explicitement vers une image vide pour couper le flux tout de suite (et ne pas
// saturer les 6 connexions par site que le navigateur autorise).
const BLANK = 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw=='
function cancelImages() { stage.value?.querySelectorAll('img').forEach((i) => { i.src = BLANK }) }
function stopStreams() {
  const ids = Object.keys(streams)
  for (const k of ids) delete streams[k]
  cancelImages()
}
function restartStreams() {
  stopStreams()
  if (!visible || !info.value?.enabled) return
  nextTick(() => { for (const m of shownMonitors.value) streams[m.id] = streamUrl(m) })
}
const retries = {}
function streamFailed(id) {   // flux coupé (réseau, veille, écrans rebranchés…) : on retente doucement
  if (!streams[id]) return
  const m = monitors.value.find((x) => x.id === id)
  delete streams[id]
  retries[id] = Math.min((retries[id] || 0) + 1, 6)
  setTimeout(async () => {
    if (!visible || !info.value?.enabled || !m) return
    if (retries[id] >= 3) await loadMonitors()       // la disposition a peut-être changé
    else if (shownMonitors.value.some((x) => x.id === id)) streams[id] = streamUrl(m)
  }, 1000 * retries[id])
}
function onVisibility() {
  visible = !document.hidden
  if (visible) restartStreams()
  else stopStreams()      // onglet caché ou téléphone verrouillé : on ne consomme rien
}
function fullscreen() {
  const el = stage.value
  if (document.fullscreenElement) document.exitFullscreen()
  else el?.requestFullscreen?.()
}

// ---- contrôles (armement) --------------------------------------------------------------------------
async function toggleControls() {
  controlError.value = ''
  if (info.value.armed) {
    try { info.value = await api.setRemoteControls(false) } catch (e) { controlError.value = e.message }
    kbdOpen.value = false
    return
  }
  askPassword.value = true
  await nextTick()
  pwInput.value?.focus()
}
async function armControls() {
  busy.value = true
  controlError.value = ''
  try {
    info.value = await api.setRemoteControls(true, password.value)
    askPassword.value = false
    password.value = ''
  } catch (e) {
    controlError.value = e.message
  } finally {
    busy.value = false
  }
}

// ---- envoi des entrées : file ordonnée, déplacements fusionnés -----------------------------------------
let queue = []
let sending = false
function send(ev) {
  if (ev.t === 'move' && queue.length && queue[queue.length - 1].t === 'move' && queue[queue.length - 1].mon === ev.mon) {
    queue[queue.length - 1] = ev
  } else {
    queue.push(ev)
  }
  flush()
}
async function flush() {
  if (sending) return
  sending = true
  try {
    while (queue.length) {
      const batch = queue.splice(0, 100)
      try {
        await api.remoteInput(batch)
      } catch (e) {
        if (e.status === 403) {   // désarmé (inactivité ou fonction coupée)
          queue = []
          info.value = await api.remote().catch(() => info.value)
          controlError.value = 'Contrôles désarmés : réactive-les.'
        } else {
          controlError.value = e.message
        }
        break
      }
    }
  } finally {
    sending = false
  }
}

// ---- gestes tactiles (aussi valables à la souris, pour tester depuis un PC) ----------------------------------
const TAP_MS = 350, LONG_MS = 500, SLOP = 8
const ptrs = new Map()
let gesture = null
let lastMoveSent = 0

function norm(e, m) {
  const r = e.currentTarget.getBoundingClientRect()
  return { mon: m.id, x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)) }
}
function onDown(e, m) {
  if (!info.value?.armed) {
    if (view.value === 'all') view.value = m.id   // sans contrôles, toucher un écran = l'agrandir
    return
  }
  e.preventDefault()
  e.currentTarget.setPointerCapture(e.pointerId)
  ptrs.set(e.pointerId, { x: e.clientX, y: e.clientY, sx: e.clientX, sy: e.clientY, t: Date.now() })
  if (ptrs.size === 1) {
    gesture = { mon: m, moved: false, long: false, dragging: false, multi: false, start: norm(e, m), t: Date.now(), scrollY: 0, scrollX: 0 }
    gesture.timer = setTimeout(() => {
      if (gesture && !gesture.moved && !gesture.multi) {   // appui long = clic droit
        gesture.long = true
        navigator.vibrate?.(25)
        send({ t: 'move', ...pos(gesture.start) })
        send({ t: 'btn', b: 'right', s: 1 }); send({ t: 'btn', b: 'right', s: 0 })
      }
    }, LONG_MS)
  } else if (gesture) {
    gesture.multi = true
    clearTimeout(gesture.timer)
  }
}
const pos = (n) => ({ mon: n.mon, x: n.x, y: n.y })
function onMove(e, m) {
  const p = ptrs.get(e.pointerId)
  if (!p || !gesture) return
  const dx = e.clientX - p.x, dy = e.clientY - p.y
  p.x = e.clientX; p.y = e.clientY
  if (Math.hypot(e.clientX - p.sx, e.clientY - p.sy) > SLOP) gesture.moved = true
  if (!gesture.moved) return
  if (gesture.multi) {   // 2 doigts : défilement (moyenne des deux doigts)
    const r = e.currentTarget.getBoundingClientRect()
    const scale = m.w / r.width                    // pixels réels de l'écran par pixel affiché
    gesture.scrollY += (dy / ptrs.size) * scale
    gesture.scrollX += (dx / ptrs.size) * scale
    const sy = Math.trunc(gesture.scrollY / 6) * 6, sx = Math.trunc(gesture.scrollX / 6) * 6
    if (sx || sy) {
      gesture.scrollY -= sy; gesture.scrollX -= sx
      send({ t: 'scroll', dx: -sx * 0.5, dy: -sy * 0.5 })
    }
    return
  }
  if (gesture.long) return
  clearTimeout(gesture.timer)
  const now = performance.now()
  if (dragMode.value && !gesture.dragging) {
    send({ t: 'move', ...pos(gesture.start) })
    send({ t: 'btn', b: 'left', s: 1 })
    gesture.dragging = true
  }
  if (now - lastMoveSent > 25) {
    lastMoveSent = now
    send({ t: 'move', ...norm(e, m) })
  }
}
function onUp(e, m) {
  const p = ptrs.get(e.pointerId)
  ptrs.delete(e.pointerId)
  if (!p || !gesture) return
  const g = gesture
  if (ptrs.size === 0) {
    clearTimeout(g.timer)
    gesture = null
    if (g.dragging) {
      send({ t: 'move', ...norm(e, m) })
      send({ t: 'btn', b: 'left', s: 0 })
    } else if (g.multi) {
      if (!g.moved && Date.now() - g.t < TAP_MS + 150) {   // toucher à 2 doigts = clic droit
        send({ t: 'move', ...pos(g.start) })
        send({ t: 'btn', b: 'right', s: 1 }); send({ t: 'btn', b: 'right', s: 0 })
      }
    } else if (!g.moved && !g.long) {
      send({ t: 'move', ...norm(e, m) })
      send({ t: 'btn', b: 'left', s: 1 }); send({ t: 'btn', b: 'left', s: 0 })
    } else if (g.moved && !g.long) {
      send({ t: 'move', ...norm(e, m) })
    }
  }
}
function onCancel(e) {
  ptrs.delete(e.pointerId)
  if (!ptrs.size && gesture) {
    clearTimeout(gesture.timer)
    if (gesture.dragging) send({ t: 'btn', b: 'left', s: 0 })
    gesture = null
  }
}

// ---- clavier -------------------------------------------------------------------------------------
const modKeys = [{ sym: 'Control', label: 'Ctrl' }, { sym: 'Alt', label: 'Alt' }, { sym: 'Shift', label: 'Maj' }, { sym: 'Super', label: '⊞' }]
const plainKeys = [
  { sym: 'Escape', label: 'Échap' }, { sym: 'Tab', label: 'Tab' }, { sym: 'Enter', label: '⏎' }, { sym: 'BackSpace', label: '⌫' },
  { sym: 'Delete', label: 'Suppr' }, { sym: 'Left', label: '←' }, { sym: 'Up', label: '↑' }, { sym: 'Down', label: '↓' }, { sym: 'Right', label: '→' },
  { sym: 'Home', label: 'Début' }, { sym: 'End', label: 'Fin' }, { sym: 'PageUp', label: 'Pg↑' }, { sym: 'PageDown', label: 'Pg↓' }, { sym: 'F5', label: 'F5' },
]
function toggleMod(sym) { mods.has(sym) ? mods.delete(sym) : mods.add(sym) }
function tapKey(sym) {
  send({ t: 'tap', sym, mods: [...mods] })
  mods.clear()
}
function toggleKeyboard() {
  if (kbdOpen.value) { kbd.value?.blur(); kbdOpen.value = false; return }
  kbdOpen.value = true
  resetKbd()
  kbd.value?.focus()
}
let prev = ''
function resetKbd() { if (kbd.value) kbd.value.value = ''; prev = '' }
function typeText(text) {
  if (!text) return
  if (mods.size) {   // ex. Ctrl actif puis « c » = Ctrl+C
    for (const ch of text) send({ t: 'tap', sym: ch, mods: [...mods] })
    mods.clear()
  } else {
    send({ t: 'text', text })
  }
}
// Le clavier du téléphone peut composer/corriger des mots : on compare l'ancien et le nouveau contenu du
// champ invisible et on envoie seulement la différence (Retour arrière + nouveaux caractères).
function onKbdInput(e) {
  const cur = kbd.value.value
  if (composing.value) return
  let i = 0
  while (i < prev.length && i < cur.length && prev[i] === cur[i]) i++
  for (let n = prev.length - i; n > 0; n--) send({ t: 'tap', sym: 'BackSpace', mods: [] })
  typeText(cur.slice(i))
  prev = cur
  if (cur.length > 40 || /\s$/.test(cur)) resetKbd()
}
function onCompositionEnd() { composing.value = false; onKbdInput() }
function onKbdBeforeInput(e) {
  if (e.inputType === 'insertLineBreak' || e.inputType === 'insertParagraph') {
    e.preventDefault()
    tapKey('Enter')
  } else if (e.inputType === 'deleteContentBackward' && !kbd.value.value) {
    e.preventDefault()           // champ vide (le clavier ne ferait rien) : on envoie quand même l'effacement
    send({ t: 'tap', sym: 'BackSpace', mods: [] })
  }
}
const KEYMAP = { Enter: 'Enter', Backspace: 'BackSpace', Tab: 'Tab', Escape: 'Escape', Delete: 'Delete', ArrowLeft: 'Left', ArrowRight: 'Right',
  ArrowUp: 'Up', ArrowDown: 'Down', Home: 'Home', End: 'End', PageUp: 'PageUp', PageDown: 'PageDown', Insert: 'Insert' }
function onKbdKeydown(e) {   // clavier physique (PC) : touches spéciales et raccourcis, directement
  const sym = KEYMAP[e.key] || (/^F([1-9]|1[0-2])$/.test(e.key) ? e.key : null)
  const combo = e.ctrlKey || e.altKey || e.metaKey
  if (sym || (combo && e.key.length === 1)) {
    e.preventDefault()
    const m = [...mods]
    if (e.ctrlKey) m.push('Control')
    if (e.altKey) m.push('Alt')
    if (e.metaKey) m.push('Super')
    if (e.shiftKey && (sym || combo)) m.push('Shift')
    send({ t: 'tap', sym: sym || e.key, mods: [...new Set(m)] })
    mods.clear()
  }
}

onMounted(() => { loadInfo(); document.addEventListener('visibilitychange', onVisibility) })
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', onVisibility)
  cancelImages()
  stopStreams()
  clearTimeout(gesture?.timer)
})
</script>

<style scoped>
.rm-card { max-width: 1400px; margin: 0 auto; }
.rm-bar { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; margin-bottom: 6px; }
.rm-chips { display: flex; gap: 6px; flex-wrap: wrap; flex: 1 1 auto; }
.rm-quality { border: 1px solid var(--border); background: var(--surface-2); color: var(--text); border-radius: 8px; padding: 5px 8px; font-size: 12.5px; }
.rm-keys { display: flex; gap: 5px; flex-wrap: wrap; margin-bottom: 6px; }
.rm-stage { position: relative; width: 100%; max-height: 80dvh; margin: 0 auto; background: #05070a; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; }
.rm-stage:fullscreen { max-height: none; height: 100%; border: 0; border-radius: 0; }
.rm-mon { position: absolute; box-sizing: border-box; outline: 1px solid color-mix(in srgb, var(--primary) 55%, transparent); }
.rm-mon img { width: 100%; height: 100%; display: block; object-fit: fill; user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; }
.rm-stage.armed .rm-mon img { touch-action: none; cursor: crosshair; }
.rm-label { position: absolute; left: 4px; top: 3px; font-size: 10.5px; color: #fff; background: rgba(0, 0, 0, .55); padding: 1px 5px; border-radius: 4px; pointer-events: none; }
.rm-zoom { position: absolute; right: 4px; top: 4px; min-width: 30px; height: 30px; border: 0; background: rgba(0, 0, 0, .45); color: #fff; border-radius: 6px; font-size: 14px; padding: 0 6px; cursor: pointer; opacity: .55; touch-action: manipulation; }
.rm-zoom:hover, .rm-zoom:active { opacity: 1; }
.rm-kbd { position: fixed; left: 0; bottom: 0; width: 1px; height: 1px; opacity: 0; font-size: 16px; border: 0; padding: 0; resize: none; }
</style>
