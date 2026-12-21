<template>
  <div class="kb" :class="part">
    <div v-for="(row, ri) in rows" :key="ri" class="kb-row">
      <button v-for="(k, ki) in row" :key="ki" type="button" class="rm-key" tabindex="-1"
              :class="{ on: isOn(k), small: k.small, spacebar: k.sym === 'Space' }" :style="{ flex: k.w + ' 1 0' }"
              @pointerdown.prevent="down($event, k)" @pointerup="up($event)" @pointercancel="up($event)"
              @pointerleave="up($event)" @contextmenu.prevent>{{ label(k) }}</button>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount } from 'vue'
import { ALL, LEFT, RIGHT } from './keyboardLayout.js'

const props = defineProps({
  part: { type: String, default: 'all' },        // 'all' | 'left' | 'right'
  mods: { type: Object, required: true },        // Set : Shift / Control / Alt / Super actifs (collants)
  caps: Boolean,
  altgr: Boolean,
})
const emit = defineEmits(['press'])

const rows = computed(() => (props.part === 'left' ? LEFT : props.part === 'right' ? RIGHT : ALL))

const isLetter = (ch) => ch.toLowerCase() !== ch.toUpperCase()
function label(k) {
  if (k.t !== 'char') return k.label
  const shift = props.mods.has('Shift')
  if (props.altgr && k.alt) return k.alt
  if (isLetter(k.base)) return shift !== props.caps ? k.shift : k.base
  return shift ? k.shift : k.base
}
function isOn(k) {
  if (k.t !== 'mod') return false
  if (k.mod === 'Caps') return props.caps
  if (k.mod === 'AltGr') return props.altgr
  return props.mods.has(k.mod)
}

// Maintien d'une touche = répétition (flèches, effacer…), pas pour les modificateurs.
const timers = new Map()
function down(e, k) {
  e.currentTarget.setPointerCapture?.(e.pointerId)
  emit('press', k)
  if (k.t === 'mod') return
  const t = { delay: setTimeout(() => { t.iv = setInterval(() => emit('press', k, true), 70) }, 420) }
  timers.set(e.pointerId, t)
}
function up(e) {
  const t = timers.get(e.pointerId)
  if (!t) return
  clearTimeout(t.delay); clearInterval(t.iv)
  timers.delete(e.pointerId)
}
onBeforeUnmount(() => { for (const t of timers.values()) { clearTimeout(t.delay); clearInterval(t.iv) } timers.clear() })
</script>

<style scoped>
.kb { display: flex; flex-direction: column; gap: var(--kgap, 3px); width: 100%; user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; touch-action: none; }
.kb-row { display: flex; gap: var(--kgap, 3px); }
.rm-key {
  min-width: 0; height: var(--kh, 38px); padding: 0; border: 1px solid #3b4350; border-radius: 6px;
  background: #262c36; color: #e8ecf2; font: inherit; font-size: var(--kfs, 15px); line-height: 1; cursor: pointer;
  touch-action: none; -webkit-tap-highlight-color: transparent; overflow: hidden;
}
.rm-key.small { font-size: calc(var(--kfs, 15px) * .72); }
.rm-key.spacebar { font-size: 11px; }
.rm-key:active { background: #3d4757; }
.rm-key.on { background: var(--primary, #4c8dff); border-color: var(--primary, #4c8dff); color: #fff; }
/* touche posée par-dessus un écran distant : un peu transparente (posée sur le noir ou la page, elle reste opaque) */
.rm-key[data-over] { background: rgba(38, 44, 54, .5); border-color: rgba(120, 130, 150, .5); color: rgba(255, 255, 255, .92); }
.rm-key[data-over]:active { background: rgba(80, 95, 120, .65); }
.rm-key[data-over].on { background: color-mix(in srgb, var(--primary, #4c8dff) 70%, transparent); }
</style>
