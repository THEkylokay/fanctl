<!--
  Arrêt propre : ferme OBS (en stoppant d'abord les enregistrements), Chrome et Brave, puis éteint le PC.
  Tout le travail est fait côté serveur (fanctl_web/shutdown.py) ; ici on affiche `state.shutdown` et on
  envoie les ordres. Une heure programmée est un évènement unique, au plus 5 jours à l'avance.
-->
<template>
  <section class="card shut-card" v-if="sd">
    <h2>⏻ Arrêt propre <span class="shut-badge" v-if="sd.dry_run" title="FANCTL_SHUTDOWN_DRY_RUN=1 : ferme les applis mais n'éteint pas le PC">mode test</span></h2>

    <!-- Applis qui tournent -->
    <div class="shut-apps">
      <span v-for="a in sd.apps" :key="a.id" class="shut-app" :class="{ on: a.running }"
            :title="a.running ? a.running + ' processus' : 'ne tourne pas'">
        <span class="dot" :class="{ live: a.running }"></span>{{ a.label }}
      </span>
    </div>

    <!-- Séquence en cours / terminée -->
    <template v-if="run.phase !== 'idle'">
      <ul class="shut-steps" v-if="run.steps.length">
        <li v-for="s in run.steps" :key="s.id" :class="s.status">
          <span class="ico">{{ icon(s.status) }}</span>
          <span class="lbl">{{ s.label }}</span>
          <span class="det" v-if="s.detail">{{ s.detail }}</span>
        </li>
      </ul>
      <p class="status-line" :class="{ danger: run.phase === 'error', ok: run.phase === 'done' }" v-if="headline">{{ headline }}</p>
      <div class="btn-row" style="margin-top:6px;">
        <button class="btn" v-if="cancellable" :disabled="busy" @click="call(api.shutdownCancel)">✋ Annuler</button>
        <button class="btn danger-outline" v-if="run.phase === 'error' && run.can_force" :disabled="busy"
                @click="startForced">⏻ Éteindre quand même</button>
        <button class="btn" v-if="finished" :disabled="busy" @click="call(api.shutdownDismiss)">OK</button>
      </div>
    </template>

    <!-- Repos : lancer maintenant / programmer -->
    <template v-else>
      <div class="btn-row">
        <button class="btn danger-outline" :disabled="busy" @click="startNow">⏻ Arrêt propre maintenant</button>
      </div>

      <div class="shut-sched" v-if="sd.schedule">
        <span>🕒 Extinction programmée : <b>{{ fmt(sd.schedule.at) }}</b> <span class="muted">({{ rel(sd.schedule.at) }})</span></span>
        <button class="btn" :disabled="busy" @click="call(api.shutdownUnschedule)">Annuler</button>
      </div>
      <div class="shut-sched" v-else>
        <label>🕒 Éteindre le
          <input type="datetime-local" v-model="when" :min="minLocal" :max="maxLocal" step="60" />
        </label>
        <button class="btn" :disabled="busy || !whenValid" @click="schedule">Programmer</button>
      </div>
      <p class="status-line">Un seul évènement à la fois, jusqu'à {{ sd.max_days }} jours à l'avance.</p>

      <p class="status-line" v-if="sd.last_event">{{ sd.last_event }}</p>
      <p class="status-line danger" v-if="!sd.obs_configured && obsRunning">
        OBS tourne mais <code>OBS_WS_PASSWORD</code> n'est pas défini (web/.env) : l'arrêt propre refusera de
        fermer OBS sans pouvoir stopper l'enregistrement proprement.
      </p>
    </template>

    <p class="status-line danger" v-if="problem">{{ problem }}</p>
  </section>
</template>

<script setup>
import { computed, ref } from 'vue'
import { api } from '../api.js'

const props = defineProps({ sd: { type: Object, default: null } })
const emit = defineEmits(['state'])

const busy = ref(false)
const problem = ref('')
const when = ref('')

const run = computed(() => props.sd.run)
const obsRunning = computed(() => (props.sd.apps.find((a) => a.id === 'obs') || {}).running > 0)
const cancellable = computed(() => ['running', 'countdown'].includes(run.value.phase))
const finished = computed(() => ['done', 'error', 'cancelled'].includes(run.value.phase))

const headline = computed(() => {
  const r = run.value
  if (r.phase === 'countdown') return `Extinction du PC dans ${r.countdown ?? '…'} s`
  if (r.phase === 'poweroff') return 'Extinction du PC…'
  if (r.phase === 'running') return r.source === 'scheduled' ? 'Arrêt programmé en cours…' : 'Arrêt propre en cours…'
  return r.message || ''
})

function icon(status) {
  return { pending: '·', running: '⏳', done: '✓', skipped: '–', error: '✗' }[status] || '·'
}

// datetime-local travaille en heure locale, sans fuseau : on formate à la main.
const pad = (n) => String(n).padStart(2, '0')
function toLocalInput(d) {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}
const minLocal = computed(() => toLocalInput(new Date(Date.now() + 60 * 1000)))
const maxLocal = computed(() => toLocalInput(new Date(Date.now() + props.sd.max_days * 86400 * 1000)))
const whenValid = computed(() => {
  if (!when.value) return false
  const t = new Date(when.value).getTime()
  return t >= Date.now() + 30 * 1000 && t <= Date.now() + props.sd.max_days * 86400 * 1000
})

function fmt(epoch) {
  return new Date(epoch * 1000).toLocaleString('fr-FR', { weekday: 'long', day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' })
}
function rel(epoch) {
  const s = Math.max(0, Math.round(epoch - Date.now() / 1000))
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60)
  if (d) return `dans ${d} j ${h} h`
  if (h) return `dans ${h} h ${pad(m)} min`
  return `dans ${Math.max(1, m)} min`
}

async function call(fn, ...args) {
  busy.value = true
  problem.value = ''
  try {
    emit('state', await fn(...args))
  } catch (e) {
    problem.value = e.message || String(e)
  } finally {
    busy.value = false
  }
}

function listPlan() {
  const names = props.sd.apps.filter((a) => a.running).map((a) => a.label)
  return names.length ? names.join(', ') : 'aucune appli ouverte'
}
function startNow() {
  const rec = obsRunning.value ? '\nOBS : les enregistrements en cours seront stoppés proprement (jusqu\'à 10 min d\'attente).' : ''
  if (!window.confirm(`Arrêt propre puis extinction du PC.\nOuvert : ${listPlan()}.${rec}\n\nContinuer ?`)) return
  call(api.shutdownStart, false)
}
function startForced() {
  if (!window.confirm('OBS sera coupé sans précaution (un enregistrement en cours peut être perdu), puis le PC s\'éteindra. Continuer ?')) return
  call(api.shutdownStart, true)
}
async function schedule() {
  const at = new Date(when.value).getTime() / 1000
  await call(api.shutdownSchedule, at)
  if (!problem.value) when.value = ''
}
</script>
