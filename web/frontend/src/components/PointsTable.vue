<!--
  Editable table of the curve's points, kept in sync with the graph (same
  v-model:points). 3 columns: # (left to right), temperature, fan %.
    - rows are always shown sorted by temperature and numbered 1..N
    - the leftmost point is pinned at 40°C (only its % can change)
    - the last row, 90°C = 100 %, is fixed (non-negotiable ceiling) and always counts
    - at most MAX_POINTS points in total, that fixed one included
    - a % under the safety floor is raised to it (the floor depends on the CPU boost)
  Edits are applied on change (blur / Enter), not on every keystroke, because a
  half-typed temperature would otherwise re-sort the rows under the cursor.
-->
<template>
  <div class="points-table">
    <table>
      <thead>
        <tr><th>#</th><th>Température</th><th>Ventilateurs</th></tr>
      </thead>
      <tbody>
        <tr v-for="(pt, i) in rows" :key="i">
          <td class="idx">{{ i + 1 }}</td>
          <td>
            <input type="number" :value="pt[0]" :min="MIN_TEMP" :max="MAX_TEMP - 1" step="1"
                   :disabled="disabled || i === 0" :title="i === 0 ? 'Le premier point reste à 40°C' : ''"
                   @change="onTemp(i, $event)" />
            <span class="unit">°C</span>
          </td>
          <td>
            <input type="number" :value="pt[1]" min="0" max="100" step="1" :disabled="disabled"
                   @change="onPct(i, $event)" />
            <span class="unit">%</span>
            <button v-if="i > 0" type="button" class="x" title="Supprimer ce point" :disabled="disabled"
                    @click="remove(i)">✕</button>
          </td>
        </tr>
        <tr class="fixed">
          <td class="idx">{{ rows.length + 1 }}</td>
          <td>{{ MAX_TEMP }} <span class="unit">°C</span></td>
          <td>100 <span class="unit">% (fixe)</span></td>
        </tr>
      </tbody>
    </table>
    <div class="foot">
      <button type="button" class="btn" :disabled="disabled || rows.length + 1 >= MAX_POINTS" @click="add">
        + Ajouter un point
      </button>
      <span class="count" :class="{ full: rows.length + 1 >= MAX_POINTS }">
        {{ rows.length + 1 }} / {{ MAX_POINTS }} points
      </span>
      <span class="msg" v-if="message">{{ message }}</span>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { MIN_TEMP, MAX_TEMP, MAX_POINTS, clamp, minPercentForTemp, curveValue } from '../curveMath.js'

const props = defineProps({
  points: { type: Array, required: true },
  disabled: { type: Boolean, default: false },
  boost: { type: Boolean, default: true },
})
const emit = defineEmits(['update:points', 'commit'])

const message = ref('')
let messageTimer = null
function say(text) {
  message.value = text
  clearTimeout(messageTimer)
  messageTimer = setTimeout(() => { message.value = '' }, 4000)
}

// Editable rows: sorted by temperature, the fixed 90°C point left out (shown as the last row).
const rows = computed(() =>
  props.points.filter((pt) => pt[0] < MAX_TEMP).map((pt) => [pt[0], pt[1]]).sort((a, b) => a[0] - b[0]))

function publish(next) {
  emit('update:points', next.sort((a, b) => a[0] - b[0]))
  emit('commit')
}

function onTemp(i, ev) {
  const raw = Number(ev.target.value)
  const t = clamp(Math.round(raw), MIN_TEMP + 1, MAX_TEMP - 1)
  const next = rows.value.map((pt) => [...pt])
  if (!Number.isFinite(raw) || next.some((pt, j) => j !== i && pt[0] === t)) {
    ev.target.value = next[i][0]
    say(`Il y a déjà un point à ${t}°C.`)
    return
  }
  next[i][0] = t
  const floor = minPercentForTemp(t, props.boost)
  if (next[i][1] < floor) next[i][1] = floor
  ev.target.value = t
  publish(next)
}

function onPct(i, ev) {
  const raw = Number(ev.target.value)
  const next = rows.value.map((pt) => [...pt])
  if (!Number.isFinite(raw)) { ev.target.value = next[i][1]; return }
  const floor = minPercentForTemp(next[i][0], props.boost)
  const pct = clamp(Math.round(raw), floor, 100)
  if (pct !== Math.round(raw) && Math.round(raw) < floor) say(`Minimum ${floor}% à ${next[i][0]}°C (plancher de sécurité).`)
  next[i][1] = pct
  ev.target.value = pct
  publish(next)
}

function remove(i) {
  const next = rows.value.map((pt) => [...pt])
  next.splice(i, 1)
  publish(next)
}

// New point in the middle of the widest gap, exactly on the current curve so
// adding it changes nothing until it is edited.
function add() {
  const list = rows.value.map((pt) => [...pt])
  if (list.length + 1 >= MAX_POINTS) return
  if (list.length === 0) { publish([[MIN_TEMP, minPercentForTemp(MIN_TEMP, props.boost)]]); return }
  const xs = [...list.map((pt) => pt[0]), MAX_TEMP]
  let best = -1
  let gap = 1
  for (let k = 0; k < xs.length - 1; k++) {
    if (xs[k + 1] - xs[k] > gap) { gap = xs[k + 1] - xs[k]; best = k }
  }
  if (best < 0) { say('Plus de place : un point par degré maximum.'); return }
  const t = xs[best] + Math.floor(gap / 2)
  const p = Math.round(curveValue(list, t, props.boost))
  list.push([t, p])
  publish(list)
}
</script>

<style scoped>
.points-table { margin-top: 14px; }
table { border-collapse: collapse; width: 100%; max-width: 460px; }
th, td { padding: 4px 8px; text-align: left; border-bottom: 1px solid var(--border); font-variant-numeric: tabular-nums; }
th { color: var(--muted); font-weight: 600; font-size: 0.85em; }
td.idx { color: var(--muted); width: 2.5em; }
input[type=number] {
  width: 4.5em; padding: 3px 6px; border: 1px solid var(--border); border-radius: 6px;
  background: var(--surface); color: inherit; font: inherit;
}
input[disabled] { opacity: 0.6; }
.unit { color: var(--muted); margin: 0 6px 0 3px; }
tr.fixed td { color: var(--muted); }
.x { border: 0; background: transparent; color: var(--muted); cursor: pointer; font-size: 1em; }
.x:hover { color: var(--danger, #c0392b); }
.foot { display: flex; align-items: center; gap: 12px; margin-top: 8px; flex-wrap: wrap; }
.count { color: var(--muted); font-size: 0.9em; }
.count.full { color: var(--warn); }
.msg { color: var(--warn); font-size: 0.9em; }
</style>
