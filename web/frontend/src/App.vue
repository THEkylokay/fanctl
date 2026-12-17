<template>
  <div class="topbar">
    <div class="brand"><img src="/favicon.svg" alt="" />fanctl</div>
    <div style="display:flex; align-items:center; gap:14px;">
      <span class="sub" v-if="state">{{ footerLine }}</span>
      <button class="logout-btn" @click="logout">Déconnexion</button>
    </div>
  </div>

  <div v-if="errorMsg" class="error-banner">{{ errorMsg }}</div>
  <div v-if="state && state.last_error" class="warn-banner">⚠ {{ state.last_error }}</div>

  <div v-if="!state" class="card">Connexion au serveur…</div>

  <template v-else>
    <div class="grid">
      <!-- Sensors -->
      <section class="card">
        <h2>Capteurs</h2>
        <div class="sensor-row" v-for="t in state.temps" :key="t.key">
          <span>{{ t.label }}</span>
          <span class="val" :class="tempClass(t.c)">{{ t.c === null ? '—' : t.c + '°C' }}</span>
        </div>
        <div class="sensor-row" v-for="f in state.fans" :key="f.key">
          <span>{{ f.label }}</span>
          <span class="val">{{ f.rpm }} RPM</span>
        </div>
        <div class="sensor-row">
          <span>Duty ventilo</span>
          <span class="val">{{ state.pwm_pct === null ? '—' : state.pwm_pct + '%' }}</span>
        </div>
      </section>

      <!-- Fan mode -->
      <section class="card">
        <h2>Mode ventilateur</h2>
        <div class="btn-row">
          <button class="btn" :class="{ active: !state.curve_active && state.fan_mode === 0 }"
                  @click="setFan(0)">🔥 Max effort</button>
          <button class="btn" :class="{ active: state.curve_active }"
                  :disabled="!selectedProfile" @click="setFan(1)">🎛️ Manuel</button>
          <button class="btn" :class="{ active: !state.curve_active && state.fan_mode === 2 }"
                  @click="setFan(2)">🤖 Auto</button>
        </div>
        <p class="status-line" :class="state.stress_override ? 'danger' : 'ok'">{{ state.curve_text }}</p>
        <p class="help-text">Max effort = ventilos à fond, fixe · Manuel = suit la courbe du profil
          sélectionné · Auto = contrôlé par le firmware (bug connu : peut rester à 0 RPM un moment).</p>
        <button class="btn" style="margin-top:8px;" :disabled="unsticking" @click="unstickFan">
          {{ unsticking ? '🩹 Déblocage…' : '🩹 Débloquer les ventilos' }}
        </button>
        <p class="help-text">Pour le bug EC connu sur cette machine (ventilos figés, ne répondent
          plus à aucune commande). La détection tourne aussi automatiquement en arrière-plan — ce
          bouton est juste plus rapide si tu l'as déjà remarqué.</p>
      </section>

      <!-- Turbo -->
      <section class="card">
        <h2>Turbo CPU</h2>
        <div class="turbo-row">
          <input type="range" min="0" max="100" v-model.number="turboDraft"
                 @pointerdown="draggingTurbo = true" @input="draggingTurbo = true" @change="commitTurbo" />
          <span class="turbo-readout">{{ turboDraft === 0 ? 'OFF' : turboDraft + '%' }}</span>
        </div>
        <p class="help-text">0 désactive le Turbo Boost. Le pilote ne descend jamais sous {{ state.min_perf_pct }}%.</p>
      </section>

      <!-- CPU clock cap -->
      <section class="card" v-if="state.cpu_clock_max">
        <h2>Fréquence CPU</h2>
        <div class="turbo-row">
          <input type="range" :min="state.cpu_clock_min" :max="state.cpu_clock_max" step="100" v-model.number="cpuDraft"
                 @pointerdown="draggingCpu = true" @input="draggingCpu = true" @change="commitCpu" />
          <span class="turbo-readout">{{ cpuDraft >= state.cpu_clock_max ? 'AUTO' : cpuDraft + ' MHz' }}</span>
        </div>
        <p class="help-text">Plafonne la fréquence max de tous les cœurs (les cœurs économes E-cores ne dépassent de toute façon
          pas leur propre maximum). À fond = pas de limite. Se combine avec le Turbo ci-dessus : c'est la plus basse des
          deux limites qui s'applique.</p>
      </section>

      <!-- GPU clock cap -->
      <section class="card">
        <h2>Fréquence GPU</h2>
        <div class="turbo-row">
          <input type="range" :min="gpuMin" :max="state.gpu_clock_max" step="15" v-model.number="gpuDraft"
                 @pointerdown="draggingGpu = true" @input="draggingGpu = true" @change="commitGpu" />
          <span class="turbo-readout">{{ gpuDraft >= state.gpu_clock_max ? 'AUTO' : gpuDraft + ' MHz' }}</span>
        </div>
        <p class="help-text">Plafonne la fréquence max du GPU (moins de chaleur, moins de FPS). À fond = pas de limite.
          La limite de puissance, elle, est verrouillée par le firmware de ce portable.</p>
      </section>

      <!-- Power mode -->
      <section class="card">
        <h2>Mode d'énergie</h2>
        <div class="btn-row">
          <button v-for="m in state.power_modes" :key="m" class="btn"
                  :class="{ active: state.power_mode === m }" @click="setPowerMode(m)">
            {{ powerModeIcon(m) }} {{ powerModeLabel(m) }}
          </button>
        </div>
        <p class="help-text">Performance n'est jamais proposé. Basculer de profil applique le mode
          enregistré avec lui, le cas échéant.</p>
      </section>

      <!-- System: lock / unlock / sleep-block -->
      <section class="card">
        <h2>Système</h2>
        <div class="btn-row">
          <button class="btn" @click="lockScreen">🔒 Verrouiller</button>
          <button class="btn" :class="{ active: state.sleep_blocked }" @click="toggleSleepBlock">
            {{ state.sleep_blocked ? '🚫 Veille bloquée' : '🌙 Veille autorisée' }}
          </button>
          <button class="btn" v-if="!showUnlock" @click="showUnlock = true">🔓 Déverrouiller</button>
        </div>
        <div class="btn-row" style="margin-top:7px;">
          <button class="btn" :class="{ active: state.auto_lock_enabled === false }"
                  :disabled="state.auto_lock_enabled === null" @click="toggleAutoLock">
            {{ state.auto_lock_enabled === null ? '🔐 Verrouillage auto (indisponible)'
               : state.auto_lock_enabled === false ? '🔓 Verrouillage auto désactivé' : '🔐 Verrouillage auto actif' }}
          </button>
        </div>
        <div v-if="showUnlock" style="margin-top:9px; display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
          <input type="password" placeholder="Mot de passe fanctl" v-model="unlockPassword"
                 @keyup.enter="submitUnlock"
                 style="flex:1; min-width:160px; padding:7px 10px; border-radius:8px; border:1px solid var(--border); background:var(--surface); color:var(--text);" />
          <button class="btn" style="flex:0 0 auto;" :disabled="unlocking" @click="submitUnlock">Confirmer</button>
          <button class="btn" style="flex:0 0 auto;" @click="showUnlock = false; unlockPassword = ''; unlockError = ''">Annuler</button>
        </div>
        <p class="help-text" style="color:var(--danger)" v-if="unlockError">{{ unlockError }}</p>
        <p class="help-text">Veille bloquée = aucune mise en veille possible (inactivité, couvercle…)
          jusqu'à réautorisation ici. Verrouillage auto désactivé = plus besoin de retaper le mot de
          passe Ubuntu après 15 min d'inactivité — pense à le réactiver (ou à verrouiller toi-même) en
          partant. Déverrouiller redemande le mot de passe <strong>fanctl</strong> (pas celui d'Ubuntu,
          pas d'équivalent distant à celui-ci).</p>
      </section>
    </div>

    <!-- Screens, brightness, night mode -->
    <section class="card" style="margin-top:10px;">
      <h2>Écrans &amp; luminosité</h2>
      <div class="screens-body">
        <div class="screens-map">
          <DisplayMap :monitors="displays" :selected="pendingScreens" @toggle="togglePending" />
          <p class="help-text">Disposition réelle du bureau. Clique un écran pour l'allumer ou l'éteindre
            (au moins un reste allumé), puis <strong>Appliquer</strong>. Un contour orange = changement
            en attente. Au redémarrage, tout revient à ta disposition habituelle.</p>
        </div>
        <div class="screens-side">
          <div class="btn-row">
            <button class="btn" :disabled="!(screensChanged || brightChanged) || applyingScreens" @click="applyScreens">✅ Appliquer</button>
            <button class="btn" :disabled="!(screensChanged || brightChanged)" @click="resetPending">↩️ Annuler</button>
          </div>
          <div class="btn-row">
            <button class="btn" :disabled="applyingScreens" @click="allScreensOn">💡 Tout allumer</button>
            <button class="btn" title="Relire l'état réel des écrans" @click="refreshDisplays">🔄</button>
          </div>

          <div class="sensor-row"><span><strong>Luminosité par écran</strong> (appliquée avec « Appliquer »)</span></div>
          <p class="help-text" v-if="!screenList.length">Recherche des écrans…</p>
          <div v-for="s in screenList" :key="s.key" class="screen-bright">
            <div class="sensor-row">
              <span>{{ s.name }} <span class="screen-conn">{{ s.connector }}</span></span>
              <span class="screen-kind" :class="{ veil: s.backend === 'dim' }">{{ backendLabel(s) }}</span>
            </div>
            <div class="slider-row">
              <input type="range" :min="s.min" max="100" v-model.number="s.draft"
                     :disabled="s.backend === 'none'" />
              <span class="slider-readout" :class="{ pending: s.draft !== s.level }">{{ s.draft ?? '—' }}%</span>
            </div>
            <p class="help-text" v-if="s.backend === 'none'">{{ s.note }}</p>
          </div>
          <p class="help-text" v-if="screenList.some((s) => s.backend === 'dim')">
            « Voile » : cet écran n'a pas de réglage matériel accessible (dock DisplayLink, pas de DDC/CI).
            L'image est assombrie par le bureau, le rétroéclairage reste à fond. Minimum 10 %.</p>
          <p class="help-text">
            <button class="btn" title="Relire la luminosité réelle des écrans" @click="refreshScreens(true)">🔄 Relire</button>
            Les réglages sont mémorisés par écran (même débranché puis rebranché, même sur un autre port).</p>

          <button class="btn" :class="{ active: state.night_mode_active }"
                  :disabled="!state.night_mode_active && !state.has_night_profile" @click="toggleNightMode">
            {{ state.night_mode_active ? '☀️ Repasser en mode jour' : '🌙 Activer le mode nuit' }}
          </button>
          <p class="help-text" v-if="!state.has_night_profile && !state.night_mode_active">
            Nécessite un profil nommé <strong>"night mode"</strong>.</p>
          <p class="help-text">Mode nuit : éteint les écrans externes, garde celui du laptop allumé au
            minimum de luminosité et passe sur le profil "night mode". Mode jour restaure les écrans, la
            luminosité et le profil d'avant.</p>
        </div>
      </div>
    </section>

    <!-- Profiles + curve -->
    <section class="card" style="margin-top:10px;">
      <h2>Profils</h2>
      <div class="tabs">
        <button v-for="p in state.profiles" :key="p.id" class="tab"
                :class="{ active: p.id === state.selected_id }" @click="selectProfile(p.id)">
          {{ p.name }}<span v-if="p.id === state.default_profile_id" title="Appliqué au démarrage du PC"> ★</span>
        </button>
        <button class="tab add" v-if="state.profiles.length < maxProfiles" @click="createProfile">+ Nouveau</button>
      </div>

      <div class="profile-body" v-if="selectedProfile">
        <div class="curve-col">
          <CurveEditor v-model:points="editingPoints" :boost="boostOn" @commit="markDirty" />
        </div>
        <div class="side-col">
          <p class="help-text" style="margin-top:0;">Réglages enregistrés dans ce profil :</p>
          <ul class="attached" v-if="attachedItems.length">
            <li v-for="it in attachedItems" :key="it.key">
              <span>{{ it.text }}</span>
              <button class="x" type="button" title="Détacher ce réglage du profil" @click="detach(it.key)">✕</button>
            </li>
          </ul>
          <p class="help-text" v-else style="margin-top:0;">Aucun — <strong>Enregistrer</strong> y attache tout.</p>
          <button class="btn" @click="saveProfile">💾 Enregistrer</button>
          <button class="btn" @click="toggleDefaultProfile">
            {{ selectedProfile.id === state.default_profile_id ? '★ Défaut au démarrage' : '☆ Définir par défaut' }}
          </button>
          <button class="btn" @click="renameProfile">✏️ Renommer</button>
          <button class="btn danger-outline" @click="deleteProfile">🗑️ Supprimer</button>
          <span class="status-line" v-if="dirty" style="color:var(--warn)">modifié, non enregistré</span>
          <span class="status-line ok" v-else-if="justSaved">enregistré ✓</span>
          <p class="help-text"><strong>Enregistrer</strong> attache à ce profil la courbe ET l'état actuel
            de tout le reste : turbo, fréquence CPU, énergie, veille, verrouillage auto, luminosité de CHAQUE écran, écrans allumés,
            mode nuit. Choisir ce profil les réapplique.</p>
        </div>
      </div>
      <p v-else class="help-text">Crée un profil (+) pour commencer.</p>

      <!-- Points as a table: same data as the graph, editable by typing -->
      <PointsTable v-if="selectedProfile" v-model:points="editingPoints" :boost="boostOn" @commit="markDirty" />
      <p v-if="selectedProfile" class="help-text">
        Plancher de sécurité (pointillés) : {{ boostOn ? 'Turbo activé — plancher strict' : 'Turbo désactivé — plancher abaissé' }}.
        Les 85–89°C montent progressivement, seul 90°C = 100 %.
      </p>
    </section>

    <footer class="pagefoot">fanctl — gestion distante</footer>
  </template>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api, watchState } from './api.js'
import CurveEditor from './components/CurveEditor.vue'
import PointsTable from './components/PointsTable.vue'
import DisplayMap from './components/DisplayMap.vue'
import { MAX_PROFILES } from './curveMath.js'

const state = ref(null)
const errorMsg = ref('')
const turboDraft = ref(0)
const gpuDraft = ref(3105)
const cpuDraft = ref(5500)
let draggingCpu = false
// After a slider is released, snapshots that were already in flight still carry the OLD value: ignore
// them for a few seconds so the knob stays where the user put it instead of jumping back and forth.
const holdUntil = { turbo: 0, cpu: 0, gpu: 0 }
const HOLD_MS = 4000
const gpuMin = 600
const editingPoints = ref([])
const dirty = ref(false)
const justSaved = ref(false)
const maxProfiles = MAX_PROFILES
const showUnlock = ref(false)
const unlockPassword = ref('')
const unlockError = ref('')
const unlocking = ref(false)
const unsticking = ref(false)
const displays = ref([])
const pendingScreens = ref(new Set())
const screensDirty = ref(false)
const applyingScreens = ref(false)
const screenList = ref([])
let stopWatch = null
let displayTimer = null
let draggingTurbo = false
let draggingGpu = false

// CPU boost on? (turbo_value 0 = boost off.) Picks the strict or the lower fan floor.
const boostOn = computed(() => !state.value || state.value.turbo_value !== 0)

const selectedProfile = computed(() =>
  state.value ? state.value.profiles.find((p) => p.id === state.value.selected_id) : null)

function powerModeLabel(m) {
  return m === 'power-saver' ? 'Économie' : m === 'balanced' ? 'Équilibré' : m
}
function powerModeIcon(m) {
  return m === 'power-saver' ? '🔋' : m === 'balanced' ? '⚖️' : '⚙️'
}

const attachedItems = computed(() => {
  const p = selectedProfile.value
  if (!p) return []
  const items = []
  const yes = (v, a, b) => (v ? a : b)
  if (p.turbo_pct != null) items.push({ key: 'turbo_pct', text: `⚡ Turbo : ${p.turbo_pct === 0 ? 'OFF' : p.turbo_pct + '%'}` })
  if (p.power_mode) items.push({ key: 'power_mode', text: `${powerModeIcon(p.power_mode)} Énergie : ${powerModeLabel(p.power_mode)}` })
  if (p.sleep_blocked != null) items.push({ key: 'sleep_blocked', text: `🌙 Veille : ${yes(p.sleep_blocked, 'bloquée', 'autorisée')}` })
  if (p.auto_lock_enabled != null) items.push({ key: 'auto_lock_enabled', text: `🔐 Verrouillage auto : ${yes(p.auto_lock_enabled, 'actif', 'désactivé')}` })
  if (p.cpu_max_mhz != null) items.push({ key: 'cpu_max_mhz', text: `🧠 CPU max : ${state.value && p.cpu_max_mhz >= state.value.cpu_clock_max ? 'AUTO' : p.cpu_max_mhz + ' MHz'}` })
  if (p.screen_levels) {
    const names = new Map(screenList.value.map((s) => [s.key, s.name]))
    const txt = Object.entries(p.screen_levels).map(([k, v]) => `${names.get(k) || k.split('|').slice(0, 2).join(' ')} ${v}%`).join(' · ')
    items.push({ key: 'screen_levels', text: `🔆 Luminosité par écran : ${txt}` })
  }
  if (p.brightness != null) items.push({ key: 'brightness', text: `🔆 Luminosité : ${p.brightness}%` })
  if (p.displays) items.push({ key: 'displays', text: `🖥️ Écrans : ${p.displays.join(', ')}` })
  if (p.night_mode != null) items.push({ key: 'night_mode', text: `🌙 Mode nuit : ${yes(p.night_mode, 'oui', 'non')}` })
  return items
})

const footerLine = computed(() => {
  if (!state.value) return ''
  const bits = [`pstate: ${state.value.pstate_active ? 'actif' : 'inactif'}`]
  if (state.value.power_mode) bits.push(`énergie: ${powerModeLabel(state.value.power_mode)}`)
  if (state.value.sleep_blocked) bits.push('veille bloquée')
  if (state.value.auto_lock_enabled === false) bits.push('verrouillage auto désactivé')
  return bits.join('  ·  ')
})

// 80°C+ = rouge ("température très élevée"), 65-79°C = orange, en dessous = normal.
function tempClass(c) {
  if (c === null) return ''
  if (c >= 80) return 'hot'
  if (c >= 65) return 'warm'
  return ''
}

function syncEditingPoints() {
  editingPoints.value = selectedProfile.value ? selectedProfile.value.points.map((pt) => [...pt]) : []
  dirty.value = false
}

// Applies a state snapshot (from an SSE push OR directly from a mutating
// API call's own response) to the UI right away — not waiting for the next
// periodic SSE tick (up to ~1s later) is what makes buttons feel instant
// instead of laggy, since every POST/PUT/DELETE below already returns the
// post-write snapshot.
function applySnapshot(snapshot) {
  if (!snapshot) return
  const hadProfile = state.value?.selected_id
  state.value = snapshot
  if (!draggingTurbo && Date.now() > holdUntil.turbo) turboDraft.value = snapshot.turbo_value ?? 0
  if (!draggingCpu && Date.now() > holdUntil.cpu && snapshot.cpu_clock_max) cpuDraft.value = snapshot.cpu_clock_cap ?? snapshot.cpu_clock_max
  if (!draggingGpu && Date.now() > holdUntil.gpu) gpuDraft.value = snapshot.gpu_clock_cap ?? snapshot.gpu_clock_max
  if (hadProfile !== snapshot.selected_id) syncEditingPoints()
}

onMounted(() => {
  stopWatch = watchState(applySnapshot)
  refreshDisplays()
  refreshScreens()
  // Hot-plugging or another tool can change the screens behind our back; the
  // check shells out to the desktop session, so it's slow-polled and skipped
  // while the tab is hidden.
  displayTimer = setInterval(() => {
    if (document.visibilityState === 'visible' && !applyingScreens.value) {
      refreshDisplays()
      if (!applyingScreens.value) refreshScreens()
    }
  }, 20000)
})
onBeforeUnmount(() => {
  if (stopWatch) stopWatch()
  if (displayTimer) clearInterval(displayTimer)
})

const brightChanged = computed(() => screenList.value.some((s) => s.backend !== 'none' && s.draft !== s.level))
const screensChanged = computed(() => {
  const on = new Set(displays.value.filter((m) => m.enabled).map((m) => m.connector))
  const want = pendingScreens.value
  return on.size !== want.size || [...on].some((c) => !want.has(c))
})

function resetPending() {
  screenList.value.forEach((s) => { s.draft = s.level })
  pendingScreens.value = new Set(displays.value.filter((m) => m.enabled).map((m) => m.connector))
  screensDirty.value = false
}

async function refreshDisplays() {
  try {
    const v = await api.displays()
    displays.value = v.monitors
    if (!screensDirty.value) resetPending()
  } catch {
    /* keep showing the last known screens; a failed poll isn't worth a banner */
  }
}

function togglePending(connector) {
  const next = new Set(pendingScreens.value)
  if (next.has(connector)) {
    if (next.size === 1) { errorMsg.value = 'Garde au moins un écran allumé.'; return }
    next.delete(connector)
  } else {
    next.add(connector)
  }
  errorMsg.value = ''
  pendingScreens.value = next
  screensDirty.value = true
}

async function applyScreens() {
  const turningOff = displays.value.filter((m) => m.enabled && !pendingScreens.value.has(m.connector)).length
  if (screensChanged.value && turningOff
      && !window.confirm(`Éteindre ${turningOff} écran${turningOff > 1 ? 's' : ''} ?`)) return
  applyingScreens.value = true
  try {
    // 1. screens on/off first (slow, and the layout must have settled before touching brightness)
    if (screensChanged.value) {
      await sendScreens([...pendingScreens.value], true)
      await new Promise((r) => setTimeout(r, 2500))
      await refreshScreens(true, true)
    }
    // 2. then the brightness of every screen the user moved, one after the other
    for (const s of screenList.value.filter((x) => x.backend !== 'none' && x.draft !== x.level)) {
      try {
        await api.setScreenBrightness(s.key, s.draft)
      } catch (e) {
        errorMsg.value = e.message || String(e)
      }
    }
    await refreshScreens()
  } finally {
    applyingScreens.value = false
  }
}

async function allScreensOn() {
  await sendScreens(displays.value.map((m) => m.connector))
}

async function sendScreens(list, inner = false) {
  applyingScreens.value = true
  errorMsg.value = ''
  try {
    const r = await api.setDisplays(list)
    displays.value = r.displays.monitors
    applySnapshot(r.state)
    screensDirty.value = false
    resetPending()
    if (!inner) setTimeout(() => refreshScreens(), 2500)
  } catch (e) {
    errorMsg.value = e.message || String(e)
    await refreshDisplays()
  } finally {
    if (!inner) applyingScreens.value = false
  }
}

function backendLabel(s) {
  return s.backend === 'backlight' ? 'rétroéclairage'
    : s.backend === 'ddc' ? 'rétroéclairage (DDC/CI)'
    : s.backend === 'dim' ? 'voile' : 'non réglable'
}

async function refreshScreens(refresh = false, keepDrafts = false) {
  try {
    const v = await api.screens(refresh)
    // A slider the user moved but did not apply yet keeps its draft; the rest follows the real level.
    const old = new Map(screenList.value.map((s) => [s.key, s]))
    screenList.value = v.screens.map((s) => {
      const o = old.get(s.key)
      const pending = o && o.draft !== o.level
      return { ...s, draft: pending ? o.draft : s.level }
    })
  } catch {
    /* the list stays as it was; a failed poll isn't worth a banner */
  }
}

function detach(key) {
  if (!selectedProfile.value) return
  applyState(() => api.updateProfile(selectedProfile.value.id, { [key]: null }))
}

async function applyState(fn) {
  try {
    errorMsg.value = ''
    const result = await fn()
    applySnapshot(result && result.state ? result.state : result)
    return result
  } catch (e) {
    errorMsg.value = e.message || String(e)
    return undefined
  }
}

function setFan(mode) { applyState(() => api.setFan(mode)) }
function setPowerMode(mode) { applyState(() => api.setPowerMode(mode)) }

function commitGpu() {
  draggingGpu = false
  holdUntil.gpu = Date.now() + HOLD_MS
  const v = gpuDraft.value
  applyState(() => api.setGpuClock(v >= state.value.gpu_clock_max ? null : v))
}

function commitCpu() {
  draggingCpu = false
  holdUntil.cpu = Date.now() + HOLD_MS
  const v = cpuDraft.value
  applyState(() => api.setCpuClock(v >= state.value.cpu_clock_max ? null : v))
}

function commitTurbo() {
  draggingTurbo = false
  holdUntil.turbo = Date.now() + HOLD_MS
  applyState(() => api.setTurbo(turboDraft.value))
}

async function selectProfile(id) { await applyState(() => api.selectProfile(id)); refreshDisplays(); setTimeout(() => refreshScreens(), 2500) }
function createProfile() { applyState(() => api.createProfile()) }

function toggleDefaultProfile() {
  if (!selectedProfile.value) return
  const isDefault = selectedProfile.value.id === state.value.default_profile_id
  applyState(() => api.setDefaultProfile(isDefault ? null : selectedProfile.value.id))
}

function markDirty() { dirty.value = true; justSaved.value = false }

async function saveProfile() {
  if (!selectedProfile.value) return
  await applyState(async () => {
    const result = await api.updateProfile(selectedProfile.value.id, {
      points: editingPoints.value,
      capture_system: true, // the server attaches the machine's live settings itself
    })
    dirty.value = false
    justSaved.value = true
    setTimeout(() => { justSaved.value = false }, 2000)
    return result
  })
}

function renameProfile() {
  if (!selectedProfile.value) return
  const name = window.prompt('Nouveau nom :', selectedProfile.value.name)
  if (!name || !name.trim() || name === selectedProfile.value.name) return
  applyState(() => api.updateProfile(selectedProfile.value.id, { name: name.trim() }))
}

function deleteProfile() {
  if (!selectedProfile.value) return
  if (!window.confirm(`Supprimer le profil "${selectedProfile.value.name}" ?`)) return
  applyState(() => api.deleteProfile(selectedProfile.value.id))
}

function lockScreen() { applyState(() => api.lockScreen()) }

async function unstickFan() {
  unsticking.value = true
  await applyState(() => api.unstickFan())
  unsticking.value = false
}
function toggleSleepBlock() { applyState(() => api.setSleepBlocked(!state.value.sleep_blocked)) }
function toggleAutoLock() {
  if (state.value.auto_lock_enabled === null) return
  applyState(() => api.setAutoLock(!state.value.auto_lock_enabled))
}

function toggleNightMode() {
  if (!state.value.night_mode_active) {
    if (!window.confirm('Éteindre les écrans externes et passer en mode nuit ?')) return
  }
  applyState(() => api.setNightMode(!state.value.night_mode_active)).then(() => {
    screensDirty.value = false
    refreshDisplays()
  })
}

async function submitUnlock() {
  if (!unlockPassword.value) return
  unlockError.value = ''
  unlocking.value = true
  try {
    const result = await api.unlockScreen(unlockPassword.value)
    applySnapshot(result)
    showUnlock.value = false
    unlockPassword.value = ''
  } catch (e) {
    unlockError.value = e.message || String(e)
  } finally {
    unlocking.value = false
  }
}

function logout() {
  applyState(async () => { await api.logout(); window.location.assign('/login') })
}
</script>
