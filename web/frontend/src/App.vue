<template>
  <div class="topbar">
    <div class="brand"><img src="/favicon.svg" alt="" />fanctl</div>
    <nav class="main-tabs" v-if="state">
      <button class="mtab" :class="{ active: tab === 'system' }" @click="setTab('system')">🎛️ Système</button>
      <button class="mtab" :class="{ active: tab === 'screens' }" @click="setTab('screens')">🖥️ Écrans</button>
      <button class="mtab" :class="{ active: tab === 'remote' }" @click="setTab('remote')">🖱️ À distance</button>
      <button class="mtab" :class="{ active: tab === 'apps' }" @click="setTab('apps')">🧩 Applications</button>
    </nav>
    <div class="top-right">
      <span class="sub" v-if="state">{{ footerLine }}</span>
      <button class="logout-btn" @click="logout">Déconnexion</button>
    </div>
  </div>

  <div v-if="errorMsg" class="error-banner">{{ errorMsg }}</div>
  <div v-if="state && state.last_error" class="warn-banner">⚠ {{ state.last_error }}</div>

  <div v-if="!state" class="card">Connexion au serveur…</div>

  <template v-else>
    <!-- ============ Tab 1: info + profiles ============ -->
    <div v-show="tab === 'system'" class="sys-layout">
      <div class="info-col">
        <section class="card">
          <h2>Capteurs</h2>
          <div class="sensors">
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
          </div>
        </section>

        <section class="card">
          <h2>Ventilateurs</h2>
          <div class="btn-row">
            <button class="btn" :class="{ active: !state.curve_active && state.fan_mode === 0 }"
                    @click="setFan(0)">🔥 Max</button>
            <button class="btn" :class="{ active: state.curve_active }"
                    :disabled="!selectedProfile" @click="setFan(1)">🎛️ Manuel</button>
            <button class="btn" :class="{ active: !state.curve_active && state.fan_mode === 2 }"
                    @click="setFan(2)">🤖 Auto</button>
            <button class="btn" :disabled="unsticking" @click="unstickFan">
              {{ unsticking ? '🩹 …' : '🩹 Débloquer' }}
            </button>
          </div>
          <p class="status-line" :class="state.stress_override ? 'danger' : 'ok'">{{ state.curve_text }}</p>
        </section>

        <section class="card">
          <h2>Performances</h2>
          <div class="srow">
            <span class="slabel">Turbo CPU</span>
            <input type="range" min="0" max="100" v-model.number="turboDraft"
                   @pointerdown="draggingTurbo = true" @input="draggingTurbo = true" @change="commitTurbo" />
            <span class="sread">{{ turboDraft === 0 ? 'OFF' : turboDraft + '%' }}</span>
          </div>
          <div class="srow" v-if="state.cpu_clock_max">
            <span class="slabel">Fréq. CPU</span>
            <input type="range" :min="state.cpu_clock_min" :max="state.cpu_clock_max" step="100" v-model.number="cpuDraft"
                   @pointerdown="draggingCpu = true" @input="draggingCpu = true" @change="commitCpu" />
            <span class="sread">{{ cpuDraft >= state.cpu_clock_max ? 'AUTO' : cpuDraft + ' MHz' }}</span>
          </div>
          <div class="srow">
            <span class="slabel">Fréq. GPU</span>
            <input type="range" :min="gpuMin" :max="state.gpu_clock_max" step="15" v-model.number="gpuDraft"
                   @pointerdown="draggingGpu = true" @input="draggingGpu = true" @change="commitGpu" />
            <span class="sread">{{ gpuDraft >= state.gpu_clock_max ? 'AUTO' : gpuDraft + ' MHz' }}</span>
          </div>
        </section>

        <section class="card">
          <h2>Énergie &amp; système</h2>
          <div class="btn-row">
            <button v-for="m in state.power_modes" :key="m" class="btn"
                    :class="{ active: state.power_mode === m }" @click="setPowerMode(m)">
              {{ powerModeIcon(m) }} {{ powerModeLabel(m) }}
            </button>
          </div>
          <div class="btn-row" style="margin-top:6px;">
            <button class="btn" @click="lockScreen">🔒 Verrouiller</button>
            <button class="btn" v-if="!showUnlock" @click="showUnlock = true">🔓 Déverrouiller</button>
            <button class="btn" :class="{ active: state.sleep_blocked }" @click="toggleSleepBlock">
              {{ state.sleep_blocked ? '🚫 Veille bloquée' : '🌙 Veille autorisée' }}
            </button>
            <button class="btn" :class="{ active: state.auto_lock_enabled === false }"
                    :disabled="state.auto_lock_enabled === null" @click="toggleAutoLock">
              {{ state.auto_lock_enabled === null ? '🔐 Verrou auto indisponible'
                 : state.auto_lock_enabled === false ? '🔓 Verrou auto off' : '🔐 Verrou auto on' }}
            </button>
          </div>
          <div v-if="showUnlock" class="unlock-row">
            <input type="password" placeholder="Mot de passe fanctl" v-model="unlockPassword"
                   @keyup.enter="submitUnlock" />
            <button class="btn" :disabled="unlocking" @click="submitUnlock">OK</button>
            <button class="btn" @click="showUnlock = false; unlockPassword = ''; unlockError = ''">✕</button>
          </div>
          <p class="status-line danger" v-if="unlockError">{{ unlockError }}</p>
        </section>

        <ShutdownCard :sd="state.shutdown" @state="(r) => applySnapshot(r && r.state ? r.state : r)" />
      </div>

      <section class="card prof-card">
        <h2>Profils</h2>
        <div class="tabs-wrap" ref="tabsWrap">
          <!-- hidden clone used only to measure whether all the tabs fit on one row -->
          <div class="tabs tabs-measure" ref="tabsMeasure" aria-hidden="true">
            <span v-for="p in state.profiles" :key="p.id" class="tab">{{ p.name }}<span v-if="p.id === state.default_profile_id"> ★</span></span>
            <span class="tab add">{{ addLabel }}</span>
          </div>
          <div class="tabs" v-if="!profilesAsDropdown">
            <button v-for="p in state.profiles" :key="p.id" class="tab"
                    :class="{ active: p.id === state.selected_id }" @click="selectProfile(p.id)">
              {{ p.name }}<span v-if="p.id === state.default_profile_id" title="Appliqué au démarrage du PC"> ★</span>
            </button>
            <button v-if="canAddProfile" class="tab add" @click="createProfile">+ Nouveau</button>
            <span v-else class="tab add full" :title="fullHint">{{ addLabel }}</span>
          </div>
          <div class="tabs tabs-dd" v-else>
            <select class="profile-select" :value="state.selected_id" @change="selectProfile($event.target.value)"
                    title="Changer de profil">
              <option v-for="p in state.profiles" :key="p.id" :value="p.id">
                {{ p.name }}{{ p.id === state.default_profile_id ? ' ★' : '' }}
              </option>
            </select>
            <span class="count">{{ state.profiles.length }} / {{ maxProfiles }}</span>
            <button v-if="canAddProfile" class="tab add" @click="createProfile">+ Nouveau</button>
            <span v-else class="tab add full" :title="fullHint">{{ addLabel }}</span>
          </div>
        </div>

        <div class="profile-grid" v-if="selectedProfile">
          <div class="curve-col">
            <CurveEditor v-model:points="editingPoints" :boost="boostOn" @commit="markDirty" />
            <div class="prof-actions">
              <button class="btn" @click="saveProfile">💾 Enregistrer</button>
              <button class="btn" @click="toggleDefaultProfile">
                {{ selectedProfile.id === state.default_profile_id ? '★ Défaut' : '☆ Par défaut' }}
              </button>
              <button class="btn" @click="renameProfile">✏️ Renommer</button>
              <button class="btn" :disabled="!canAddProfile" @click="duplicateProfile"
                      :title="canAddProfile ? 'Copier ce profil (courbe + réglages) pour repartir de lui' : fullHint">⧉ Dupliquer</button>
              <button class="btn danger-outline" @click="deleteProfile">🗑️ Supprimer</button>
              <span class="status-line" v-if="dirty" style="color:var(--warn)">modifié, non enregistré</span>
              <span class="status-line ok" v-else-if="justSaved">enregistré ✓</span>
            </div>
            <ul class="attached" v-if="attachedItems.length">
              <li v-for="it in attachedItems" :key="it.key">
                <span>{{ it.text }}</span>
                <button class="x" type="button" title="Détacher ce réglage du profil" @click="detach(it.key)">✕</button>
              </li>
            </ul>
          </div>
          <PointsTable v-model:points="editingPoints" :boost="boostOn" @commit="markDirty" />
        </div>
        <p v-else class="status-line">Crée un profil (+) pour commencer.</p>
      </section>
    </div>

    <!-- ============ Tab 2: screens ============ -->
    <div v-show="tab === 'screens'" class="scr-layout">
      <section class="card">
        <h2>Disposition</h2>
        <DisplayMap :monitors="displays" :selected="pendingScreens" @toggle="togglePending" />
        <div class="btn-row" style="margin-top:8px;">
          <button class="btn" :disabled="!screensChanged || applyingScreens" @click="applyScreens">✅ Appliquer</button>
          <button class="btn" :disabled="!screensChanged" @click="resetPending">↩️ Annuler</button>
          <button class="btn" :disabled="applyingScreens" @click="allScreensOn">💡 Tout allumer</button>
          <button class="btn" title="Relire l'état réel des écrans" @click="refreshDisplays(); refreshScreens(true)">🔄</button>
          <button class="btn" :class="{ active: state.night_mode_active }"
                  :disabled="!state.night_mode_active && !state.has_night_profile" @click="toggleNightMode"
                  :title="state.has_night_profile || state.night_mode_active ? '' : 'Nécessite un profil nommé « night mode »'">
            {{ state.night_mode_active ? '☀️ Mode jour' : '🌙 Mode nuit' }}
          </button>
        </div>
      </section>

      <section class="card">
        <h2>Luminosité</h2>
        <p class="status-line" v-if="!screenList.length">Recherche des écrans…</p>
        <div class="slider-row" v-if="screenList.length > 1" style="margin-bottom:6px;">
          <span class="srow-label">Tous</span>
          <input type="range" min="10" max="100" v-model.number="masterDraft" @change="commitMaster" />
          <span class="slider-readout">{{ masterDraft }}%</span>
        </div>
        <div class="btn-row" v-if="screenList.length && veilOk">
          <button class="btn" :class="{ active: veilAll }" :disabled="veilBusy" @click="toggleVeilAll"
                  title="Tous les écrans réglés par le voile logiciel, avec la même loi : un même % donne la même luminosité">
            🕶️ Voile partout (égaliser)
          </button>
        </div>
        <details v-if="veilAll" class="calib">
          <summary>Calibrage des écrans</summary>
          <p class="help-text">
            Le voile ne fait que baisser : un écran plus puissant qu'un autre reste plus lumineux à % égal.
            Mets tous les écrans à 100 %, affiche du blanc partout, puis baisse le plafond des écrans plus
            lumineux que le plus faible jusqu'à ce qu'ils paraissent pareils. Ensuite 50 % = 50 % partout.
          </p>
          <div v-for="s in screenList" :key="s.key + 'c'" class="slider-row">
            <span class="srow-label">{{ s.connector }}</span>
            <input type="range" min="30" max="100" v-model.number="s.ceilDraft" @change="commitCeiling(s)" />
            <span class="slider-readout">{{ s.ceilDraft }}%</span>
          </div>
          <p class="help-text" style="margin-top:10px;">
            <b>Par mesure :</b> mets les écrans à 100 %, affiche du blanc plein écran sur chacun, pose le capteur de
            lumière du téléphone à plat dessus (appli lux-mètre) et note les lux lus.
          </p>
          <div v-for="s in screenList" :key="s.key + 'l'" class="slider-row">
            <span class="srow-label">{{ s.connector }}</span>
            <input type="number" min="1" step="any" inputmode="decimal" placeholder="lux" v-model.number="luxByKey[s.key]"
                   style="flex:1; min-width:0;" />
          </div>
          <div class="btn-row">
            <button class="btn" :disabled="luxCount < 2 || veilBusy" @click="applyLux">🧮 Calculer les plafonds</button>
            <button class="btn" @click="resetCeilings">↩️ Plafonds à 100 %</button>
          </div>
        </details>
        <div v-for="s in screenList" :key="s.key" class="screen-bright">
          <div class="sensor-row">
            <span>{{ s.name }} <span class="screen-conn">{{ s.connector }}</span></span>
            <span class="screen-kind" :class="{ veil: s.backend === 'dim' }">{{ backendLabel(s) }}</span>
          </div>
          <div class="slider-row">
            <input type="range" :min="s.min" max="100" v-model.number="s.draft"
                   :disabled="s.backend === 'none'" @pointerdown="s.dragging = true" @input="s.dragging = true"
                   @change="commitScreen(s)" />
            <span class="slider-readout" :class="{ pending: s.draft !== s.level }">{{ s.draft ?? '—' }}%</span>
          </div>
          <p class="help-text" v-if="s.backend === 'none'">{{ s.note }}</p>
        </div>
      </section>

      <ScreenEqualizer :profile-name="selectedProfile ? selectedProfile.name : ''"
                       @applied="refreshScreens(true)" @error="(m) => (errorMsg = m)"
                       @save-profile="(lv) => selectedProfile && applyState(() => api.updateProfile(selectedProfile.id, { screen_levels: lv }))" />

      <section class="card win-card">
        <WindowsTable v-if="tab === 'screens'" :screens="screenList" @error="(m) => (errorMsg = m)" />
      </section>
    </div>

    <!-- ============ Tab 3: remote desktop (monté seulement quand l'onglet est ouvert : les flux s'arrêtent sinon) ============ -->
    <RemoteScreens v-if="tab === 'remote'" @error="(m) => (errorMsg = m)" />

    <!-- ============ Tab 4: applications à la demande (montée seulement quand l'onglet est ouvert : pas de sondage sinon) ============ -->
    <AppsPanel v-if="tab === 'apps'" @error="(m) => (errorMsg = m)" />

    <footer class="pagefoot">fanctl</footer>
  </template>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { api, watchState } from './api.js'
import CurveEditor from './components/CurveEditor.vue'
import PointsTable from './components/PointsTable.vue'
import DisplayMap from './components/DisplayMap.vue'
import ScreenEqualizer from './components/ScreenEqualizer.vue'
import WindowsTable from './components/WindowsTable.vue'
import ShutdownCard from './components/ShutdownCard.vue'
import RemoteScreens from './components/RemoteScreens.vue'
import AppsPanel from './components/AppsPanel.vue'
import { MAX_PROFILES } from './curveMath.js'

const state = ref(null)
const tab = ref(['screens', 'apps'].includes(localStorage.getItem('fanctl.tab')) ? localStorage.getItem('fanctl.tab') : 'system')
function setTab(t) {
  tab.value = t
  if (t !== 'remote') localStorage.setItem('fanctl.tab', t)  // la vue distante ne se rouvre jamais toute seule
}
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
const canAddProfile = computed(() => state.value.profiles.length < maxProfiles)
const addLabel = computed(() => canAddProfile.value ? '+ Nouveau' : `Maximum atteint (${maxProfiles}/${maxProfiles})`)
const fullHint = 'Supprime un profil pour pouvoir en créer un nouveau'
// Profile tabs while they fit on one row (and there are at most TABS_MAX of them), a dropdown otherwise.
const TABS_MAX = 8
const tabsWrap = ref(null)
const tabsMeasure = ref(null)
const profilesAsDropdown = ref(false)
function measureTabs() {
  const wrap = tabsWrap.value, m = tabsMeasure.value
  if (!wrap || !m) return
  profilesAsDropdown.value = state.value.profiles.length > TABS_MAX || m.getBoundingClientRect().width > wrap.clientWidth + 0.5
}
let tabsObserver = null
watch(tabsWrap, (el) => {
  tabsObserver?.disconnect()
  if (!el) return
  tabsObserver = new ResizeObserver(measureTabs)
  tabsObserver.observe(el)
  measureTabs()
  document.fonts?.ready.then(measureTabs)
})
watch(() => state.value?.profiles?.map(p => p.name + p.id + (p.id === state.value.default_profile_id)).join('|'),
      () => nextTick(measureTabs))
onBeforeUnmount(() => tabsObserver?.disconnect())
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

const screensChanged = computed(() => {
  const on = new Set(displays.value.filter((m) => m.enabled).map((m) => m.connector))
  const want = pendingScreens.value
  return on.size !== want.size || [...on].some((c) => !want.has(c))
})

function resetPending() {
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
  if (turningOff && !window.confirm(`Éteindre ${turningOff} écran${turningOff > 1 ? 's' : ''} ?`)) return
  await sendScreens([...pendingScreens.value])
}

async function allScreensOn() {
  await sendScreens(displays.value.map((m) => m.connector))
}

async function sendScreens(list) {
  applyingScreens.value = true
  errorMsg.value = ''
  try {
    const r = await api.setDisplays(list)
    displays.value = r.displays.monitors
    applySnapshot(r.state)
    screensDirty.value = false
    resetPending()
    setTimeout(() => refreshScreens(), 2500)
  } catch (e) {
    errorMsg.value = e.message || String(e)
    await refreshDisplays()
  } finally {
    applyingScreens.value = false
  }
}

function backendLabel(s) {
  return s.backend === 'backlight' ? 'rétroéclairage'
    : s.backend === 'ddc' ? 'rétroéclairage (DDC/CI)'
    : s.backend === 'dim' ? 'voile' : 'non réglable'
}

async function refreshScreens(refresh = false) {
  try {
    const v = await api.screens(refresh)
    // A slider being dragged, or just released and not confirmed yet, keeps what the user shows.
    const old = new Map(screenList.value.map((s) => [s.key, s]))
    screenList.value = v.screens.map((s) => {
      const o = old.get(s.key)
      const hold = o && (o.dragging || Date.now() < (o.holdUntil || 0) || sending.has(s.key))
      return { ...s, draft: hold ? o.draft : s.level, dragging: hold ? o.dragging : false, holdUntil: o?.holdUntil || 0,
               ceilDraft: o && Date.now() < (o.ceilHold || 0) ? o.ceilDraft : s.ceiling, ceilHold: o?.ceilHold || 0 }
    })
    veilAll.value = !!v.veil_all
    veilOk.value = !!v.veil_ok
  } catch {
    /* the list stays as it was; a failed poll isn't worth a banner */
  }
}

const veilAll = ref(false)
const veilOk = ref(false)
const veilBusy = ref(false)
const masterDraft = ref(50)
async function toggleVeilAll() {
  const on = !veilAll.value
  const msg = on
    ? "Passer tous les écrans en « voile » ?\nLe rétroéclairage réel (portable, DDC) sera remis à 100 % et seul le voile réglera la luminosité (noirs un peu moins profonds)."
    : "Revenir au réglage matériel d'origine (rétroéclairage) ?"
  if (!window.confirm(msg)) return
  veilBusy.value = true
  try {
    const v = await api.setVeilAll(on)
    veilAll.value = !!v.veil_all
    await refreshScreens(true)
  } catch (e) {
    errorMsg.value = e.message || String(e)
  } finally {
    veilBusy.value = false
  }
}
// Mesures au lux-mètre (faites avec les plafonds actuels) -> nouveaux plafonds : le plus faible écran garde
// son maximum, les autres sont ramenés à son niveau (au plus 30 % de baisse : plancher du calibrage).
const luxByKey = reactive({})
const luxCount = computed(() => screenList.value.filter((s) => luxByKey[s.key] > 0).length)
async function applyLux() {
  const rows = screenList.value.filter((s) => luxByKey[s.key] > 0)
  const full = rows.map((s) => ({ s, full: luxByKey[s.key] / Math.max(0.3, (s.ceiling || 100) / 100) }))   // lux à plafond 100 %
  const target = Math.min(...full.map((r) => r.full))
  veilBusy.value = true
  try {
    for (const r of full) {
      r.s.ceilDraft = Math.max(30, Math.min(100, Math.round((target / r.full) * 100)))
      const res = await api.setScreenCeiling(r.s.key, r.s.ceilDraft)
      r.s.ceiling = res.pct
    }
    await refreshScreens(true)
  } catch (e) {
    errorMsg.value = e.message || String(e)
  } finally {
    veilBusy.value = false
  }
}
async function resetCeilings() {
  for (const s of screenList.value) {
    s.ceilDraft = 100
    await commitCeiling(s)
  }
}
async function commitCeiling(s) {
  s.ceilHold = Date.now() + 4000
  try {
    const r = await api.setScreenCeiling(s.key, s.ceilDraft)
    s.ceiling = r.pct
    await refreshScreens()
  } catch (e) {
    errorMsg.value = e.message || String(e)
  }
}
function commitMaster() {
  for (const s of screenList.value) {
    if (s.backend === 'none') continue
    s.draft = Math.max(s.min, masterDraft.value)
    commitScreen(s)
  }
}

// Brightness goes to the screen when the slider is RELEASED (not at every % while dragging).
// One request per screen at a time: a second release during a slow one just replaces the value to send.
const sending = new Set()
const nextLevel = {}
async function commitScreen(s) {
  s.dragging = false
  s.holdUntil = Date.now() + 4000
  nextLevel[s.key] = s.draft
  if (sending.has(s.key)) return
  sending.add(s.key)
  try {
    while (nextLevel[s.key] !== undefined) {
      const v = nextLevel[s.key]
      delete nextLevel[s.key]
      const r = await api.setScreenBrightness(s.key, v)
      s.level = r.pct
    }
  } catch (e) {
    errorMsg.value = e.message || String(e)
  } finally {
    sending.delete(s.key)
    s.holdUntil = Date.now() + 1500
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

async function duplicateProfile() {
  if (!selectedProfile.value || !canAddProfile.value) return
  // The copy takes the curve as shown (unsaved edits included): the original goes back to its saved state.
  await applyState(() => api.duplicateProfile(selectedProfile.value.id, editingPoints.value))
  dirty.value = false
}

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
