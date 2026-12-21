<template>
  <div class="mouse" @contextmenu.prevent>
    <div class="mrow">
      <button v-for="b in BTNS" :key="b.id" type="button" class="rm-key mb" :class="{ down: down.has(b.id) }" tabindex="-1" :title="b.title"
              @pointerdown.prevent="bdown($event, b.id)" @pointerup="bup($event, b.id)" @pointercancel="bup($event, b.id)">
        <span class="mi">{{ b.icon }}</span><span class="ml">{{ b.label }}</span>
      </button>
    </div>
    <div class="mrow">
      <button type="button" class="rm-key mb" tabindex="-1" title="Double-clic gauche" @pointerdown.prevent="emit('dbl')">
        <span class="mi">⏩</span><span class="ml">Double</span>
      </button>
      <button type="button" class="rm-key mb" :class="{ on: dragMode }" tabindex="-1"
              title="Glisser = bouton gauche maintenu pendant que le doigt glisse sur l'écran (déplacer une fenêtre, sélectionner…)"
              @pointerdown.prevent="emit('toggle-drag')">
        <span class="mi">✋</span><span class="ml">Glisser</span>
      </button>
    </div>
    <div ref="joy" class="rm-key joy" title="Molette : pousse comme un joystick pour défiler (haut, bas, gauche, droite)"
         @pointerdown.prevent="jdown" @pointermove="jmove" @pointerup="jup" @pointercancel="jup">
      <span class="jl up">▲</span><span class="jl dn">▼</span><span class="jl lf">◀</span><span class="jl rt">▶</span>
      <div class="knob" :style="{ transform: `translate(${vec.x * 38}%, ${vec.y * 38}%)` }"></div>
    </div>
  </div>
</template>

<script setup>
import { onBeforeUnmount, reactive, ref } from 'vue'

defineProps({ dragMode: Boolean })
const emit = defineEmits(['btn', 'dbl', 'scroll', 'toggle-drag', 'refresh'])

const BTNS = [
  { id: 'left', icon: '◀', label: 'G', title: 'Clic gauche (maintenu = bouton enfoncé)' },
  { id: 'middle', icon: '●', label: 'M', title: 'Clic molette' },
  { id: 'right', icon: '▶', label: 'D', title: 'Clic droit' },
]
const down = reactive(new Set())
let keepalive = null
function bdown(e, id) {
  try { e.currentTarget.setPointerCapture?.(e.pointerId) } catch { /* pas de capture : tant pis */ }
  if (down.has(id)) return
  down.add(id)
  navigator.vibrate?.(8)
  emit('btn', id, 1)
  if (!keepalive) keepalive = setInterval(() => emit('refresh'), 3000)   // bouton tenu longtemps : empêche le relâchement de sécurité de l'hôte
}
function bup(e, id) {
  if (!down.delete(id)) return
  emit('btn', id, 0)
  if (!down.size) { clearInterval(keepalive); keepalive = null }
}

// Joystick de défilement : plus on pousse loin, plus ça défile vite (comme une molette inclinable).
const joy = ref(null)
const vec = reactive({ x: 0, y: 0 })
let pid = null, timer = null
function jdown(e) {
  pid = e.pointerId
  try { joy.value.setPointerCapture(pid) } catch { /* idem */ }
  jmove(e)
  timer = setInterval(tick, 33)
}
function jmove(e) {
  if (e.pointerId !== pid) return
  const r = joy.value.getBoundingClientRect(), R = r.width / 2
  let x = (e.clientX - r.left - R) / R, y = (e.clientY - r.top - R) / R
  const n = Math.hypot(x, y)
  if (n > 1) { x /= n; y /= n }
  vec.x = x; vec.y = y
}
function jup(e) {
  if (e.pointerId !== pid) return
  pid = null
  clearInterval(timer); timer = null
  vec.x = 0; vec.y = 0
}
function tick() {
  const n = Math.hypot(vec.x, vec.y)
  if (n < 0.15) return
  const k = (((n - 0.15) / 0.85) ** 1.6 * 30) / n
  emit('scroll', vec.x * k, vec.y * k)
}
onBeforeUnmount(() => { clearInterval(timer); clearInterval(keepalive); for (const id of [...down]) emit('btn', id, 0) })
</script>

<style scoped>
.mouse { display: flex; flex-direction: column; gap: var(--kgap, 3px); width: 100%; height: 100%; min-width: 0; touch-action: none; }
.mrow { display: flex; gap: var(--kgap, 3px); }
.mb { flex: 1 1 0; height: var(--kh, 32px); display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 1px; }
.mi { font-size: calc(var(--kfs, 14px) * 1.05); }
.ml { font-size: calc(var(--kfs, 14px) * .62); opacity: .75; }
.joy { position: relative; flex: 1 1 auto; min-height: calc(var(--kh, 32px) * 2.2); aspect-ratio: 1; align-self: center; width: min(100%, calc(var(--kh, 32px) * 3.2)); border-radius: 50%; }
.knob { position: absolute; left: 30%; top: 30%; width: 40%; height: 40%; border-radius: 50%; background: #6d7b92; border: 2px solid #aab6cb; pointer-events: none; }
.jl { position: absolute; font-size: 9px; opacity: .55; pointer-events: none; }
.jl.up { top: 3%; left: 50%; transform: translateX(-50%); }
.jl.dn { bottom: 3%; left: 50%; transform: translateX(-50%); }
.jl.lf { left: 6%; top: 50%; transform: translateY(-50%); }
.jl.rt { right: 6%; top: 50%; transform: translateY(-50%); }
</style>
