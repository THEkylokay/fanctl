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
        <button class="btn" @click="toggleFullscreen" title="Plein écran">⛶</button>
      </div>

      <div class="rm-bar">
        <button class="btn" :class="{ active: info.armed }" :disabled="busy" @click="toggleControls">
          {{ info.armed ? '🖱️ Contrôles activés' : '🔒 Activer les contrôles' }}
        </button>
        <template v-if="info.armed">
          <button class="btn" :class="{ active: dragMode }" @click="dragMode = !dragMode"
                  title="Un doigt qui glisse = bouton gauche maintenu (déplacer une fenêtre, sélectionner…)">✋ Glisser</button>
          <button class="btn" :class="{ active: kbdOpen }" @click="kbdOpen = !kbdOpen">⌨️ Clavier</button>
          <button class="btn" :class="{ active: mouseOpen }" @click="mouseOpen = !mouseOpen"
                  title="Boutons de souris : gauche, molette, droit, double-clic, joystick de défilement">🖱️ Souris</button>
          <label v-if="kbdOpen || mouseOpen" class="rm-size" title="Taille des touches">
            🔠 <input type="range" min="0.6" max="1.6" step="0.05" v-model.number="kbScale" />
          </label>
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
        2 doigts : défiler (ou toucher = clic droit). Ctrl / ⊞ / Alt / AltGr restent enfoncés 3 s après la dernière touche. Désarmé automatiquement après
        {{ Math.round(info.arm_idle_s / 60) }} min sans action.
      </p>

      <p class="status-line danger" v-if="loadError">{{ loadError }}</p>

      <!-- Racine du plein écran : écrans (ratio jamais touché) + clavier à l'écran -->
      <div class="rm-root" ref="root" :class="{ fs: isFs, split: splitKb, portrait: !landscape }" :style="{ '--r': stageR, '--ks': kbScale }">
        <div class="rm-fit">
          <div class="rm-stage" ref="stage" :class="{ armed: info.armed }">
            <div v-for="m in shownMonitors" :key="m.id" class="rm-mon" :style="monStyle(m)">
              <img :src="frames[m.id]" alt="" draggable="false" :data-mon="m.id" :style="imgStyle(m)"
                   @pointerdown="onDown($event, m)" @pointermove="onMove($event, m)" @pointerup="onUp($event, m)"
                   @pointercancel="onCancel($event)" @contextmenu.prevent />
              <span class="rm-label">{{ m.id }}</span>
              <!-- bouton discret : focus sur cet écran / retour à la vue d'ensemble -->
              <button v-if="view === 'all'" class="rm-zoom" title="Focus sur cet écran" @click.stop="view = m.id">🔍</button>
              <button v-else class="rm-zoom" title="Revenir à tous les écrans" @click.stop="view = 'all'">🗺️</button>
            </div>
          </div>
        </div>

        <!-- barre flottante, seulement en plein écran (la barre de la page n'est plus visible) -->
        <div v-if="isFs" class="rm-fsbar">
          <button v-if="info.armed" class="btn" :class="{ active: kbdOpen }" @click="kbdOpen = !kbdOpen" title="Clavier">⌨️</button>
          <button v-if="info.armed && splitKb" class="btn" :class="{ active: rightPart === 'kb' }"
                  @click="rightPart = rightPart === 'kb' ? 'off' : 'kb'" title="Afficher / masquer la partie droite du clavier">◨</button>
          <button v-if="info.armed && splitKb" class="btn" :class="{ active: rightPart === 'mouse' }"
                  @click="rightPart = rightPart === 'mouse' ? 'kb' : 'mouse'" title="Boutons de souris à droite">🖱️</button>
          <button v-if="info.armed && !splitKb" class="btn" :class="{ active: mouseOpen }" @click="mouseOpen = !mouseOpen" title="Souris">🖱️</button>
          <button v-if="info.armed && (kbdOpen || mouseOpen || rightPart === 'mouse')" class="btn" @click="kbScale = Math.max(0.6, +(kbScale - 0.1).toFixed(2))" title="Touches plus petites">A−</button>
          <button v-if="info.armed && (kbdOpen || mouseOpen || rightPart === 'mouse')" class="btn" @click="kbScale = Math.min(1.6, +(kbScale + 0.1).toFixed(2))" title="Touches plus grandes">A+</button>
          <button v-if="info.armed" class="btn" :class="{ active: dragMode }" @click="dragMode = !dragMode" title="Glisser">✋</button>
          <button class="btn" @click="toggleFullscreen" title="Quitter le plein écran">✕</button>
        </div>

        <template v-if="info.armed">
          <template v-if="splitKb">
            <div v-if="kbdOpen" class="rm-kbpanel left"><RemoteKeyboard part="left" :mods="mods" :caps="caps" @press="pressKey" /></div>
            <div v-if="rightShown" class="rm-kbpanel right" :class="{ mouse: rightPart === 'mouse' }">
              <RemoteKeyboard v-if="rightPart === 'kb'" part="right" :mods="mods" :caps="caps" @press="pressKey" />
              <RemoteMouse v-else :drag-mode="dragMode" @btn="mouseBtn" @dbl="mouseDbl" @scroll="mouseScroll"
                           @toggle-drag="dragMode = !dragMode" @refresh="send({ t: 'refresh' })" />
            </div>
          </template>
          <div v-else-if="kbdOpen || mouseOpen" class="rm-kbbelow">
            <RemoteKeyboard v-if="kbdOpen" class="kbmain" part="all" :mods="mods" :caps="caps" @press="pressKey" />
            <div v-if="mouseOpen" class="rm-mousebox" :class="{ alone: !kbdOpen }">
              <RemoteMouse :drag-mode="dragMode" @btn="mouseBtn" @dbl="mouseDbl" @scroll="mouseScroll"
                           @toggle-drag="dragMode = !dragMode" @refresh="send({ t: 'refresh' })" />
            </div>
          </div>
        </template>
      </div>

      <div class="btn-row" style="margin-top:8px;">
        <button class="btn danger-outline" :disabled="busy" @click="enable(false)">⏹️ Désactiver le bureau à distance</button>
      </div>
    </template>
  </section>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { api } from '../api.js'
import RemoteKeyboard from './RemoteKeyboard.vue'
import RemoteMouse from './RemoteMouse.vue'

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
const root = ref(null)
const kbdOpen = ref(false)
const caps = ref(false)
const dragMode = ref(false)
const mods = reactive(new Set())
const frames = reactive({})     // id d'écran -> URL de la dernière image reçue
const mouseOpen = ref(localStorage.getItem('fanctl.remote.mouse') !== '0')
const rightPart = ref('kb')     // plein écran paysage : ce que montre la partie droite ('kb' | 'mouse' | 'off')
const kbScale = ref(Math.min(1.6, Math.max(0.6, parseFloat(localStorage.getItem('fanctl.remote.kbscale')) || 1)))
watch(kbScale, (v) => localStorage.setItem('fanctl.remote.kbscale', String(v)))
watch(mouseOpen, (v) => localStorage.setItem('fanctl.remote.mouse', v ? '1' : '0'))
let visible = !document.hidden

watch(quality, (q) => { localStorage.setItem('fanctl.remote.quality', q); restartStreams() })
watch(view, () => { restartStreams() })
watch(kbdOpen, (v) => { if (!v) releaseHeld() })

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
    else { monitors.value = []; stopStreams(); releaseHeld(); kbdOpen.value = false; pseudoFs.value = false }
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
// Rapport L/H de la scène : celui des écrans réels, jamais déformé (barres noires autour si besoin).
const stageR = computed(() => {
  if (view.value === 'all') return bounds.value.w / bounds.value.h
  const m = shownMonitors.value[0]
  return m ? m.w / m.h : 16 / 9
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
// Mode « tirer » : une requête = l'image la plus récente de l'écran, redemandée dès qu'elle est arrivée. Rien ne
// s'empile dans les tampons réseau (un flux MJPEG continu accumulait du retard dès que le Wi-Fi ralentissait).
const PRESETS = {  // [largeur, qualité JPEG, images/s max] : vue seule / vue d'ensemble (une image de bureau pèse 100-300 Ko : en Wi-Fi, la taille fait la latence)
  eco:    { one: [800, 40, 8],    all: [400, 40, 5] },
  normal: { one: [1024, 45, 15],  all: [560, 45, 10] },
  fluid:  { one: [1280, 55, 24],  all: [720, 50, 15] },
}
const pulls = {}
function frameUrl(id, since) {
  const [w, q, fps] = PRESETS[quality.value][view.value === 'all' ? 'all' : 'one']
  return `/api/remote/frame?mon=${encodeURIComponent(id)}&w=${w}&q=${q}&fps=${fps}&since=${since}`
}
function startPull(m) {
  stopPull(m.id)
  const st = { ctl: new AbortController(), seq: -1, fails: 0, old: [] }
  pulls[m.id] = st
  const id = m.id
  ;(async () => {
    while (!st.ctl.signal.aborted) {
      try {
        const r = await fetch(frameUrl(id, st.seq), { signal: st.ctl.signal, cache: 'no-store' })
        if (r.status === 401) { window.location.assign('/login'); return }
        if (r.status === 204) { st.fails = 0; continue }
        if (!r.ok) throw new Error('http ' + r.status)
        const blob = await r.blob()
        if (st.ctl.signal.aborted) return
        st.seq = parseInt(r.headers.get('X-Seq') || '0', 10)
        st.fails = 0
        const url = URL.createObjectURL(blob)
        if (frames[id]) { const o = frames[id]; setTimeout(() => URL.revokeObjectURL(o), 1500) }
        frames[id] = url
      } catch (e) {
        if (st.ctl.signal.aborted) return
        st.fails++
        if (st.fails === 3 && pulls[id] === st) { stopPull(id); await loadMonitors(); return }   // la disposition a peut-être changé
        await new Promise((res) => setTimeout(res, Math.min(4000, 400 * st.fails)))
      }
    }
  })()
}
function stopPull(id) {
  const st = pulls[id]
  if (st) st.ctl.abort()
  delete pulls[id]
  if (frames[id]) { URL.revokeObjectURL(frames[id]); delete frames[id] }
}
function stopStreams() { for (const id of Object.keys(pulls)) stopPull(id) }
function restartStreams() {
  stopStreams()
  if (!visible || !info.value?.enabled) return
  for (const m of shownMonitors.value) startPull(m)
}
function onVisibility() {
  visible = !document.hidden
  if (visible) restartStreams()
  else { stopStreams(); releaseHeld() }      // onglet caché ou téléphone verrouillé : on ne consomme rien
}
// ---- plein écran + orientation ---------------------------------------------------------------------
// La racine (écrans + clavier) passe en plein écran, pas la scène seule : le clavier reste affichable et les
// écrans gardent leur rapport. Sans API plein écran (iOS) : repli sur un plein écran « CSS » (position: fixed).
const nativeFs = ref(false)
const pseudoFs = ref(false)
const isFs = computed(() => nativeFs.value || pseudoFs.value)
const landscape = ref(window.innerWidth > window.innerHeight)
const splitKb = computed(() => isFs.value && landscape.value)
const rightShown = computed(() => rightPart.value === 'mouse' || (rightPart.value === 'kb' && kbdOpen.value))   // paysage plein écran : clavier coupé en deux, de part et d'autre
function toggleFullscreen() {
  if (isFs.value) {
    if (document.fullscreenElement) document.exitFullscreen()
    pseudoFs.value = false
    return
  }
  if (root.value?.requestFullscreen) root.value.requestFullscreen().catch(() => { pseudoFs.value = true })
  else pseudoFs.value = true
}
function onFsChange() { nativeFs.value = document.fullscreenElement === root.value }
function onResize() { landscape.value = window.innerWidth > window.innerHeight; scheduleOver() }
function onEsc(e) { if (e.key === 'Escape' && pseudoFs.value) pseudoFs.value = false }

// Une touche posée sur un écran distant est translucide ; sur le noir autour (ou la page), opaque.
let overRaf = 0
function scheduleOver() {
  cancelAnimationFrame(overRaf)
  overRaf = requestAnimationFrame(updateOver)
}
function updateOver() {
  if (!root.value || !stage.value) return
  const r = stage.value.getBoundingClientRect()
  for (const el of root.value.querySelectorAll('.rm-key')) {
    const k = el.getBoundingClientRect()
    const over = k.right > r.left && k.left < r.right && k.bottom > r.top && k.top < r.bottom
    if (over) el.dataset.over = '1'
    else delete el.dataset.over
  }
}
let ro = null
watch([isFs, splitKb, kbdOpen, mouseOpen, rightPart, kbScale, view, stageR, () => monitors.value.length], () => nextTick(scheduleOver), { flush: 'post' })

// ---- contrôles (armement) --------------------------------------------------------------------------
async function toggleControls() {
  controlError.value = ''
  if (info.value.armed) {
    try { info.value = await api.setRemoteControls(false) } catch (e) { controlError.value = e.message }
    releaseHeld()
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
  const last = queue[queue.length - 1]
  if (ev.t === 'move' && last?.t === 'move' && last.mon === ev.mon) {
    queue[queue.length - 1] = ev
  } else if (ev.t === 'scroll' && last?.t === 'scroll') {
    last.dx += ev.dx; last.dy += ev.dy
  } else if (ev.t === 'refresh' && last?.t === 'refresh') {
    // déjà prévu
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

// ---- clavier à l'écran ---------------------------------------------------------------------------
// Les caractères partent comme du texte (indépendant de la disposition du PC) ; avec Ctrl/Alt/⊞ ils partent comme raccourci.
// Ctrl gauche / Ctrl droit / Alt / ⊞ sont de VRAIES touches enfoncées sur le PC : elles restent maintenues 3 s après la
// dernière touche pressée (chaque appui — clavier à l'écran — repousse le délai de toutes les touches tenues, elles
// s'additionnent), puis sont relâchées. Retoucher une touche tenue la relâche tout de suite. Maj et AltGr sont des
// « couches » locales : Maj vaut pour la touche suivante, AltGr aussi pour une touche qui a un caractère AltGr (sinon 3 s).
const HELD_SYM = { LCtrl: 'Control_L', RCtrl: 'Control_R', Alt: 'Alt_L', Super: 'Super' }
const HOLD_MS = 3000
let holdTimer = null
const heldKeys = () => [...mods].filter((x) => x in HELD_SYM)
const isLetter = (ch) => ch.toLowerCase() !== ch.toUpperCase()
function touchHold() {
  clearTimeout(holdTimer)
  holdTimer = null
  if (!mods.size) return
  if (heldKeys().length) send({ t: 'refresh' })       // l'hôte relâche seul une touche oubliée au bout de 10 s : on le prévient qu'on la tient encore
  holdTimer = setTimeout(releaseHeld, HOLD_MS)
}
function releaseHeld() {
  clearTimeout(holdTimer)
  holdTimer = null
  for (const id of heldKeys()) send({ t: 'key', sym: HELD_SYM[id], s: 0 })
  mods.clear()
}
function pressKey(k, repeat = false) {
  if (k.t === 'mod') {
    navigator.vibrate?.(8)
    if (k.mod === 'Caps') { caps.value = !caps.value; return }
    const on = mods.has(k.mod)
    if (on) mods.delete(k.mod); else mods.add(k.mod)
    if (k.mod in HELD_SYM) send({ t: 'key', sym: HELD_SYM[k.mod], s: on ? 0 : 1 })
    touchHold()
    return
  }
  if (!repeat) navigator.vibrate?.(8)
  const shiftMods = mods.has('Shift') ? ['Shift'] : []
  if (k.t === 'sym') {
    send({ t: 'tap', sym: k.sym, mods: shiftMods })     // les touches tenues (Ctrl, Alt, ⊞) sont déjà enfoncées côté PC
  } else {
    const shift = mods.has('Shift')
    const alt = mods.has('AltGr') && k.alt
    const ch = alt ? k.alt : isLetter(k.base) ? (shift !== caps.value ? k.shift : k.base) : (shift ? k.shift : k.base)
    if (heldKeys().length) send({ t: 'tap', sym: alt ? k.alt : k.base, mods: shiftMods })
    else send({ t: 'text', text: ch })
    if (alt && !repeat) mods.delete('AltGr')
  }
  if (!repeat) mods.delete('Shift')
  touchHold()
}

// ---- souris à l'écran ------------------------------------------------------------------------------------
function mouseBtn(b, down) { send({ t: 'btn', b, s: down }) }
function mouseDbl() {
  for (let i = 0; i < 2; i++) { send({ t: 'btn', b: 'left', s: 1 }); send({ t: 'btn', b: 'left', s: 0 }) }
}
function mouseScroll(dx, dy) { send({ t: 'scroll', dx, dy }) }

onMounted(() => {
  loadInfo()
  document.addEventListener('visibilitychange', onVisibility)
  document.addEventListener('fullscreenchange', onFsChange)
  document.addEventListener('keydown', onEsc)
  window.addEventListener('resize', onResize)
  ro = new ResizeObserver(scheduleOver)
  watch(root, (el) => { ro.disconnect(); if (el) { ro.observe(el); if (stage.value) ro.observe(stage.value) } }, { immediate: true })
})
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', onVisibility)
  document.removeEventListener('fullscreenchange', onFsChange)
  document.removeEventListener('keydown', onEsc)
  window.removeEventListener('resize', onResize)
  ro?.disconnect()
  cancelAnimationFrame(overRaf)
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {})
  releaseHeld()
  stopStreams()
  clearTimeout(gesture?.timer)
})
</script>

<style scoped>
.rm-card { max-width: 1400px; margin: 0 auto; }
.rm-bar { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; margin-bottom: 6px; }
.rm-chips { display: flex; gap: 6px; flex-wrap: wrap; flex: 1 1 auto; }
.rm-quality { border: 1px solid var(--border); background: var(--surface-2); color: var(--text); border-radius: 8px; padding: 5px 8px; font-size: 12.5px; }
/* Racine : page normale = scène puis clavier dessous ; plein écran = fond noir, scène ajustée sans déformation */
.rm-root { position: relative; width: 100%; }
.rm-fit { width: 100%; }
.rm-stage { position: relative; aspect-ratio: var(--r); width: min(100%, calc(80dvh * var(--r))); margin: 0 auto; background: #05070a; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; }
.rm-size { display: inline-flex; align-items: center; gap: 4px; font-size: 13px; }
.rm-size input { width: 90px; }
.rm-kbbelow { margin: 8px auto 0; max-width: 1000px; display: flex; gap: 8px; align-items: stretch; --kh: calc(clamp(26px, 7.1vw, 36px) * var(--ks, 1)); --kfs: calc(clamp(11px, 3.4vw, 15px) * var(--ks, 1)); --kgap: 2px; }
.rm-kbbelow .kbmain { flex: 1 1 0; width: auto; min-width: 0; }
.rm-mousebox { flex: 0 0 calc(var(--kh) * 3.3); min-width: 0; }
.rm-mousebox.alone { margin-left: auto; }
.rm-root.fs { position: fixed; inset: 0; z-index: 2000; width: auto; display: flex; flex-direction: column; background: #000; }
.rm-root:fullscreen { position: static; width: 100%; height: 100%; display: flex; flex-direction: column; background: #000; }
.rm-root.fs .rm-fit { flex: 1 1 0; min-height: 0; container-type: size; display: flex; align-items: center; justify-content: center; }
.rm-root.fs .rm-stage { width: min(100cqw, calc(100cqh * var(--r))); border: 0; border-radius: 0; margin: 0; }
.rm-root.fs .rm-kbbelow { margin: 0 auto; padding: 4px 4px calc(4px + env(safe-area-inset-bottom)); width: 100%; background: #000; }
/* paysage plein écran : moitiés du clavier de part et d'autre, par-dessus l'écran (touches translucides sur l'image) */
.rm-kbpanel { position: absolute; bottom: 0; z-index: 5; max-width: 49vw; --u: calc(min(54px, calc(44vw / 9.5)) * var(--ks, 1)); --kh: calc(clamp(22px, 8dvh, 39px) * var(--ks, 1)); --kfs: calc(clamp(11px, 3.1dvh, 14px) * var(--ks, 1)); --kgap: 3px; padding: 0 4px calc(4px + env(safe-area-inset-bottom)); box-sizing: border-box; }
.rm-kbpanel.left { left: 0; width: calc(var(--u) * 8 + 8px); }
.rm-kbpanel.right { right: 0; width: calc(var(--u) * 9.5 + 8px); }
.rm-kbpanel.right.mouse { width: calc(var(--kh) * 3.6 + 8px); }
.rm-fsbar { position: absolute; top: 6px; left: 50%; transform: translateX(-50%); z-index: 6; display: flex; gap: 6px; opacity: .55; }
.rm-fsbar:hover, .rm-fsbar:active { opacity: 1; }
.rm-mon { position: absolute; box-sizing: border-box; outline: 1px solid color-mix(in srgb, var(--primary) 55%, transparent); }
.rm-mon img { width: 100%; height: 100%; display: block; object-fit: fill; user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; }
.rm-stage.armed .rm-mon img { touch-action: none; cursor: crosshair; }
.rm-label { position: absolute; left: 4px; top: 3px; font-size: 10.5px; color: #fff; background: rgba(0, 0, 0, .55); padding: 1px 5px; border-radius: 4px; pointer-events: none; }
.rm-zoom { position: absolute; right: 4px; top: 4px; min-width: 30px; height: 30px; border: 0; background: rgba(0, 0, 0, .45); color: #fff; border-radius: 6px; font-size: 14px; padding: 0 6px; cursor: pointer; opacity: .55; touch-action: manipulation; }
.rm-zoom:hover, .rm-zoom:active { opacity: 1; }
</style>
