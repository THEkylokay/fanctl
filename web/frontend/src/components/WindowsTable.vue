<!--
  Window placement table: one row per application (WM_CLASS). The target screen is chosen by its EDID
  identity, not by Mutter's per-boot number, so a window comes back on the same physical screen.
  x / y are relative to that screen's top-left corner. Rules live in the GNOME extension fanctl-windows.
-->
<template>
  <div class="wt">
    <div class="wt-head">
      <h2>Fenêtres</h2>
      <label class="chk"><input type="checkbox" :checked="opts.enabled" @change="setOpt('enabled', $event.target.checked)" /> Actif</label>
      <label class="chk"><input type="checkbox" :checked="opts.auto_create" @change="setOpt('auto_create', $event.target.checked)" /> Apprendre les nouvelles</label>
      <label class="chk"><input type="checkbox" :checked="opts.reapply_on_layout" @change="setOpt('reapply_on_layout', $event.target.checked)" /> Replacer au changement d'écrans</label>
      <span class="grow"></span>
      <select v-model="toAdd" @change="addOpen" :disabled="!addable.length" title="Ajouter une fenêtre ouverte">
        <option value="">＋ Ajouter une fenêtre ouverte…</option>
        <option v-for="id in addable" :key="id" :value="id">{{ id }}</option>
      </select>
      <button class="btn" :disabled="busy" @click="applyAll">▶ Tout appliquer</button>
      <button class="btn" title="Relire" @click="load">🔄</button>
    </div>

    <p class="status-line danger" v-if="problem">{{ problem }}</p>

    <div class="wgrid whead" v-if="rows.length">
      <span>Application</span><span>Écran</span><span>X</span><span>Y</span><span>Larg.</span><span>Haut.</span>
      <span>Max</span><span>Bureau</span><span>Suivi</span><span>Actif</span><span></span>
    </div>

    <div v-for="r in rows" :key="r.id" class="wgrid wrow" :class="{ off: !r.enabled, missing: !screenKnown(r), live: isOpen(r.id) }">
      <span class="app" :data-label="'Application'" :title="openTitles(r.id)">
        <span class="dot" :class="{ live: isOpen(r.id) }" :title="isOpen(r.id) ? 'ouverte' : 'fermée'"></span>{{ r.id }}
      </span>
      <span data-label="Écran">
        <select :value="r.screen || ''" @change="edit(r, { screen: $event.target.value || null })">
          <option v-if="!r.screen" value="">— aucun —</option>
          <option v-if="r.screen && !known.has(r.screen)" :value="r.screen">⚠ débranché : {{ pretty(r.screen) }}</option>
          <option v-for="s in layout" :key="s.key" :value="s.key">{{ s.connector }} · {{ pretty(s.key) }} ({{ s.w }}×{{ s.h }})</option>
        </select>
      </span>
      <span data-label="X"><input type="number" :value="r.x" :disabled="r.maximized" @change="edit(r, { x: num($event) })" /></span>
      <span data-label="Y"><input type="number" :value="r.y" :disabled="r.maximized" @change="edit(r, { y: num($event) })" /></span>
      <span data-label="Larg."><input type="number" min="120" :value="r.w" :disabled="r.maximized" @change="edit(r, { w: num($event) })" /></span>
      <span data-label="Haut."><input type="number" min="120" :value="r.h" :disabled="r.maximized" @change="edit(r, { h: num($event) })" /></span>
      <span data-label="Max"><input type="checkbox" :checked="r.maximized" @change="edit(r, { maximized: $event.target.checked })" /></span>
      <span data-label="Bureau"><input type="number" min="1" placeholder="—" :value="r.workspace === null ? '' : r.workspace + 1"
                                       @change="edit(r, { workspace: ws($event) })" /></span>
      <span data-label="Suivi" title="Mettre la règle à jour quand tu déplaces la fenêtre"><input type="checkbox" :checked="r.auto" @change="edit(r, { auto: $event.target.checked })" /></span>
      <span data-label="Actif"><input type="checkbox" :checked="r.enabled" @change="edit(r, { enabled: $event.target.checked })" /></span>
      <span class="acts">
        <button class="ib" title="Prendre la position actuelle de la fenêtre" :disabled="!isOpen(r.id)" @click="capture(r)">📥</button>
        <button class="ib" title="Appliquer maintenant" :disabled="!isOpen(r.id)" @click="applyOne(r)">▶</button>
        <button class="ib" title="Supprimer la règle" @click="remove(r)">✕</button>
      </span>
    </div>

    <p class="status-line" v-if="loaded && !rows.length && !problem">Aucune règle : ouvre une fenêtre puis « Ajouter une fenêtre ouverte ».</p>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api.js'

const emit = defineEmits(['error'])

const rules = ref({})
const layout = ref([])
const open = ref({})
const opts = ref({ enabled: true, auto_create: true, reapply_on_layout: true })
const problem = ref('')
const loaded = ref(false)
const busy = ref(false)
const toAdd = ref('')
let timer = null
let editing = 0   // while a request is in flight, a poll must not overwrite the row being edited

// Open windows first (the ones you care about), then the closed ones; alphabetical inside each group.
const rows = computed(() => Object.values(rules.value).sort((a, b) =>
  (isOpen(b.id) - isOpen(a.id)) || a.id.localeCompare(b.id)))
const known = computed(() => new Set(layout.value.map((s) => s.key)))
const addable = computed(() => Object.keys(open.value).filter((id) => id && !rules.value[id]).sort())

const isOpen = (id) => !!open.value[id]
const openTitles = (id) => (open.value[id] || []).join('\n')
const screenKnown = (r) => !r.screen || known.value.has(r.screen)
function pretty(key) {
  const [vendor, product, serial] = key.split('|')
  const base = product && !product.startsWith('0x') ? product : vendor
  return base
}
const num = (ev) => (ev.target.value === '' ? null : Number(ev.target.value))
const ws = (ev) => (ev.target.value === '' ? null : Math.max(0, Number(ev.target.value) - 1))

function absorb(v) {
  rules.value = v.rules || {}
  layout.value = v.layout || []
  open.value = v.open || {}
  opts.value = { ...opts.value, ...(v.options || {}) }
}

async function load() {
  if (editing) return
  try {
    absorb(await api.windows())
    problem.value = ''
  } catch (e) {
    problem.value = e.message || String(e)
  } finally {
    loaded.value = true
  }
}

async function run(fn) {
  editing++
  try {
    return await fn()
  } catch (e) {
    emit('error', e.message || String(e))
  } finally {
    editing--
  }
}

async function edit(r, patch) {
  const next = { ...r, ...patch }
  rules.value = { ...rules.value, [r.id]: next }
  await run(async () => {
    const saved = await api.setWindowRule(next)
    rules.value = { ...rules.value, [r.id]: saved }
  })
}

async function capture(r) {
  await run(async () => {
    const saved = await api.captureWindow(r.id)
    rules.value = { ...rules.value, [r.id]: saved }
  })
}

async function applyOne(r) {
  await run(() => api.applyWindows(r.id))
}

async function applyAll() {
  busy.value = true
  await run(() => api.applyWindows())
  busy.value = false
}

async function remove(r) {
  if (!window.confirm(`Supprimer la règle « ${r.id} » ?`)) return
  await run(async () => {
    await api.deleteWindowRule(r.id)
    const { [r.id]: _gone, ...rest } = rules.value
    rules.value = rest
  })
}

async function addOpen() {
  const id = toAdd.value
  toAdd.value = ''
  if (!id) return
  await run(async () => {
    const saved = await api.captureWindow(id)
    rules.value = { ...rules.value, [id]: saved }
  })
}

async function setOpt(k, v) {
  opts.value = { ...opts.value, [k]: v }
  await run(async () => absorb(await api.setWindowOptions({ [k]: v })))
}

onMounted(() => {
  load()
  timer = setInterval(() => {
    if (document.visibilityState === 'visible') load()
  }, 8000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>

<style scoped>
.wt-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 14px; margin-bottom: 8px; }
.wt-head h2 { margin: 0; }
.grow { flex: 1 1 auto; }
.chk { display: inline-flex; align-items: center; gap: 5px; font-size: 12.5px; cursor: pointer; }
select, input[type=number] {
  padding: 3px 6px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface);
  color: inherit; font: inherit; font-size: 12.5px; min-width: 0;
}
input[type=number] { width: 100%; }
select { width: 100%; }
.wt-head select { width: auto; max-width: 260px; }

.wgrid {
  display: grid; align-items: center; gap: 6px 8px; padding: 4px 2px;
  grid-template-columns: minmax(130px, 1.1fr) minmax(210px, 1.8fr) repeat(4, 62px) 40px 62px 44px 44px 96px;
}
.whead { color: var(--muted); font-size: 11.5px; font-weight: 700; text-transform: uppercase; letter-spacing: .03em;
  border-bottom: 1px solid var(--border); }
.wrow { border-bottom: 1px solid color-mix(in srgb, var(--border) 60%, transparent); font-size: 13px; }
.wrow.off { opacity: .55; }
.wrow.live { background: color-mix(in srgb, var(--ok) 6%, transparent); }
.wrow.missing select { border-color: var(--warn); }
.wrow > span { min-width: 0; text-align: center; }
.wrow > .app { text-align: left; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 600; }
.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; background: var(--border); }
.dot.live { background: var(--ok); }
.acts { display: flex; gap: 2px; justify-content: flex-end; }
.ib { border: 1px solid var(--border); background: var(--surface-2); color: var(--text); border-radius: 6px;
  cursor: pointer; padding: 2px 7px; font-size: 12.5px; }
.ib:hover:not(:disabled) { background: var(--border); }
.ib:disabled { opacity: .4; cursor: not-allowed; }

/* Narrow screens: each rule becomes a small labelled card instead of a table row. */
@media (max-width: 1000px) {
  .whead { display: none; }
  .wrow { grid-template-columns: repeat(4, minmax(0, 1fr)); padding: 8px 2px; gap: 6px; }
  .wrow > .app { grid-column: 1 / -1; }
  .wrow > span:nth-child(2) { grid-column: 1 / -1; }
  .wrow > span[data-label]:not(.app)::before {
    content: attr(data-label); display: block; font-size: 10.5px; color: var(--muted); text-transform: uppercase; text-align: left;
  }
  .wrow > .acts { grid-column: 1 / -1; justify-content: flex-start; }
}
</style>
