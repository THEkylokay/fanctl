<!--
  Map of the monitors laid out the way the desktop has them (positions and
  sizes come from the system, not invented here). Click a monitor to toggle
  whether it should be ON; nothing is applied until the parent confirms.
  Plain absolutely-positioned HTML instead of SVG so labels keep a readable
  pixel size on a phone instead of shrinking with the whole drawing.
-->
<template>
  <div v-if="monitors.length" class="dmap" :style="{ aspectRatio: bounds.w + ' / ' + bounds.h }">
    <button v-for="m in monitors" :key="m.connector" type="button" class="dmon"
            :class="{ on: selected.has(m.connector), was: m.enabled, changed: selected.has(m.connector) !== m.enabled }"
            :style="boxStyle(m)" :title="m.vendor + ' ' + m.name" @click="$emit('toggle', m.connector)">
      <span class="dmon-name">{{ m.builtin ? '💻' : '🖥️' }} {{ m.connector }}</span>
      <span class="dmon-sub">{{ m.name }}</span>
      <span class="dmon-sub">{{ m.res }}<template v-if="m.refresh"> · {{ m.refresh }} Hz</template></span>
      <span class="dmon-state">{{ selected.has(m.connector) ? 'allumé' : 'éteint' }}<template v-if="m.primary"> · principal</template></span>
    </button>
  </div>
  <p v-else class="help-text">Aucun écran détecté (configuration d'affichage injoignable).</p>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  monitors: { type: Array, required: true },
  selected: { type: Object, required: true }, // Set of connector names that should be ON
})
defineEmits(['toggle'])

const bounds = computed(() => {
  const ms = props.monitors
  if (!ms.length) return { x: 0, y: 0, w: 1, h: 1 }
  const x = Math.min(...ms.map((m) => m.x))
  const y = Math.min(...ms.map((m) => m.y))
  const w = Math.max(...ms.map((m) => m.x + m.w)) - x
  const h = Math.max(...ms.map((m) => m.y + m.h)) - y
  return { x, y, w, h }
})

function boxStyle(m) {
  const b = bounds.value
  return {
    left: ((m.x - b.x) / b.w) * 100 + '%',
    top: ((m.y - b.y) / b.h) * 100 + '%',
    width: (m.w / b.w) * 100 + '%',
    height: (m.h / b.h) * 100 + '%',
  }
}
</script>
