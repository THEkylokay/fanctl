<!--
  Applications à la demande : une carte par appli du catalogue de l'hôte (web/apps-helper/). L'icône ouvre
  l'appli, mais seulement quand elle est démarrée ET saine (healthcheck OK) ; dessous, l'interrupteur
  arrêtée → démarrage (roue jusqu'au healthcheck) → en marche → arrêt → erreur (extrait du journal).
  Tout passe par /api/apps → service hôte à liste blanche : l'interface n'a aucun accès direct à Docker.
-->
<template>
  <div class="apps-wrap">
    <div v-if="loadError" class="error-banner">{{ loadError }}</div>
    <div v-if="data && data.invalid && data.invalid.length" class="warn-banner">
      ⚠ Catalogue : {{ data.invalid.map((i) => `${i.id} — ${i.error}`).join(' ; ') }}
    </div>
    <div v-if="!data && !loadError" class="card">Chargement des applications…</div>

    <section class="card" v-for="g in groups" :key="g.name">
      <h2>{{ g.name }}</h2>
      <div class="app-grid">
        <div class="app-card" v-for="a in g.apps" :key="a.id" :class="'st-' + a.state" :data-app="a.id">
          <component :is="a.state === 'running' && a.url ? 'a' : 'div'" class="app-icon"
                     :class="{ off: a.state !== 'running' }" :href="a.state === 'running' ? openUrl(a) : undefined"
                     :target="a.state === 'running' ? '_blank' : undefined" rel="noopener noreferrer"
                     :aria-disabled="a.state !== 'running'" :title="iconTitle(a)">
            <span class="emoji">{{ a.icon }}</span>
            <span class="spin" v-if="a.state === 'starting' || a.state === 'stopping'"></span>
          </component>
          <div class="app-name">{{ a.name }}<span v-if="a.gpu" class="gpu-tag" title="Utilise le GPU : une seule appli GPU à la fois">GPU</span></div>
          <div class="app-state" :class="a.state">{{ label(a.state) }}</div>
          <label class="switch" :class="{ locked: !a.control || busy[a.id] || a.state === 'starting' || a.state === 'stopping' }"
                 :title="a.control ? '' : 'Cette appli n\'est pas pilotable depuis fanctl'">
            <input type="checkbox" role="switch" :aria-label="'Démarrer ' + a.name"
                   :checked="a.state === 'starting' || a.state === 'running'"
                   :disabled="!a.control || busy[a.id] || a.state === 'starting' || a.state === 'stopping'"
                   @change="toggle(a, $event)" />
            <span class="track"><span class="knob"></span></span>
          </label>
          <div class="app-desc" v-if="a.description">{{ a.description }}</div>
          <div v-if="a.state === 'error'" class="app-error">
            <div class="msg">{{ a.error }}</div>
            <pre v-if="a.log">{{ a.log }}</pre>
            <div class="btn-row"><button class="btn" :disabled="busy[a.id]" @click="act(a, 'stop')">Remettre à l'arrêt</button></div>
          </div>
        </div>
      </div>
    </section>
    <p class="status-line" v-if="data && !data.apps.length">Aucune appli dans le catalogue (~/.config/fanctl-apps/catalogue.json).</p>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { api } from '../api.js'

const emit = defineEmits(['error'])
const data = ref(null)
const loadError = ref('')
const busy = reactive({})
let timer = null
let alive = true

const groups = computed(() => {
  const by = new Map()
  for (const a of data.value?.apps || []) {
    if (!by.has(a.group)) by.set(a.group, [])
    by.get(a.group).push(a)
  }
  return [...by].map(([name, apps]) => ({ name, apps }))
})
const transitional = computed(() => (data.value?.apps || []).some((a) => a.state === 'starting' || a.state === 'stopping'))

const LABELS = { stopped: 'Arrêtée', starting: 'Démarrage…', running: 'En marche', stopping: 'Arrêt…', error: 'Erreur' }
const label = (s) => LABELS[s] || s
// Ouvert par un nom du homelab (fanctl.lab.internal) → l'adresse par nom de l'appli (HTTPS via le proxy) ; sinon (par IP) → son secours IP:port.
const sameZone = (nameUrl) => {
  try {
    const z = new URL(nameUrl).hostname.split('.').slice(1).join('.')
    return !!z && window.location.hostname.endsWith('.' + z)
  } catch { return false }
}
const openUrl = (a) => (a.url_name && sameZone(a.url_name) ? a.url_name : (a.url || '').replace('{host}', window.location.hostname))
function iconTitle(a) {
  if (a.state === 'running') return `Ouvrir ${a.name}`
  if (a.state === 'starting') return `${a.name} démarre, en attente du healthcheck…`
  return `${a.name} n'est pas démarrée`
}

async function refresh() {
  try {
    data.value = await api.apps()
    loadError.value = ''
  } catch (e) {
    loadError.value = e.message === 'connection_lost' ? 'Connexion au serveur perdue…' : e.message
  }
  if (alive) timer = setTimeout(refresh, transitional.value ? 1500 : 7000)
}

async function act(a, op) {
  busy[a.id] = true
  try {
    const r = await (op === 'start' ? api.appStart(a.id) : api.appStop(a.id))
    const i = data.value.apps.findIndex((x) => x.id === a.id)
    if (i >= 0 && r && r.state) data.value.apps[i] = r
    clearTimeout(timer)
    refresh()
  } catch (e) {
    emit('error', `${a.name} : ${e.message}`)
    await refresh()
  } finally {
    busy[a.id] = false
  }
}

function toggle(a, ev) {
  const want = ev.target.checked
  ev.target.checked = !want            // l'état affiché ne change qu'avec la réponse du serveur
  act(a, want ? 'start' : 'stop')
}

onMounted(refresh)
onBeforeUnmount(() => { alive = false; clearTimeout(timer) })
</script>

<style scoped>
.apps-wrap { display: flex; flex-direction: column; gap: 8px; max-width: 1100px; }
.app-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 10px; }
.app-card {
  display: flex; flex-direction: column; align-items: center; gap: 4px; text-align: center;
  padding: 10px 8px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--surface-2);
}
.app-card.st-error { border-color: var(--err); grid-column: 1 / -1; align-items: stretch; }
.app-card.st-error > :not(.app-error) { align-self: center; }
.app-icon {
  position: relative; width: 76px; height: 76px; border-radius: 18px; display: flex; align-items: center; justify-content: center;
  background: var(--surface); border: 1px solid var(--border); text-decoration: none; color: inherit; font-size: 38px;
  box-shadow: var(--shadow);
}
a.app-icon { cursor: pointer; }
a.app-icon:hover { border-color: var(--primary); }
.app-icon.off { filter: grayscale(1); opacity: .45; cursor: not-allowed; box-shadow: none; }
.app-icon .spin {
  position: absolute; inset: -4px; border-radius: 22px; border: 3px solid transparent; border-top-color: var(--primary);
  animation: appspin 0.9s linear infinite;
}
@keyframes appspin { to { transform: rotate(360deg); } }
.app-name { font-weight: 600; }
.gpu-tag { margin-left: 5px; font-size: 10px; padding: 1px 5px; border-radius: 6px; background: var(--warn); color: #000; vertical-align: middle; }
.app-state { font-size: 12px; color: var(--muted); }
.app-state.running { color: var(--ok); }
.app-state.error { color: var(--err); font-weight: 600; }
.app-desc { font-size: 11.5px; color: var(--muted); }
.switch { position: relative; display: inline-block; cursor: pointer; margin-top: 2px; }
.switch.locked { cursor: default; opacity: .6; }
.switch input { position: absolute; opacity: 0; inset: 0; width: 100%; height: 100%; margin: 0; cursor: inherit; }
.switch .track { display: block; width: 46px; height: 26px; border-radius: 13px; background: var(--border); transition: background .15s; position: relative; }
.switch .knob { position: absolute; top: 3px; left: 3px; width: 20px; height: 20px; border-radius: 50%; background: #fff; transition: transform .15s; box-shadow: 0 1px 3px rgba(0,0,0,.3); }
.switch input:checked + .track { background: var(--ok); }
.switch input:checked + .track .knob { transform: translateX(20px); }
.switch input:focus-visible + .track { outline: 2px solid var(--primary); outline-offset: 2px; }
.app-error { margin-top: 6px; text-align: left; }
.app-error .msg { color: var(--err); font-weight: 600; margin-bottom: 4px; }
.app-error pre {
  margin: 0 0 6px; max-height: 180px; overflow: auto; padding: 6px 8px; font-size: 11.5px; white-space: pre-wrap; word-break: break-word;
  background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
}
</style>
