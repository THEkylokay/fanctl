<!--
  Canvas curve editor — ports gui.py's _on_canvas_press/_drag/_release/_double
  interaction model exactly (see app/gui.py for the reference):
    - click empty space: add a point there
    - click an existing point: drag it (the point with the lowest temperature
      is the pinned left anchor — it can only move vertically)
    - double-click an existing point: delete it (except the left anchor)
  Floor-clamping while dragging uses curveMath.js, a port of curves.py's pure
  functions — a UX nicety only; the server re-clamps unconditionally anyway.

  Sizing: the canvas's CSS box is whatever its parent gives it (full width,
  fixed aspect ratio) — the backing bitmap is resized to MATCH that box
  exactly (times devicePixelRatio, for crisp lines), via ResizeObserver.
  Earlier this set a fixed internal resolution while CSS forced a different
  on-screen size, which the browser then stretched non-uniformly: numbers
  clipped top/bottom and the whole plot looked smeared.
-->
<template>
  <div ref="wrapEl" class="curve-wrap">
    <canvas ref="canvasEl" class="curve"
            @pointerdown="onDown" @pointermove="onMove" @pointerup="onUp"
            @pointerleave="onUp" @dblclick="onDblClick"></canvas>
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { MIN_TEMP, MAX_TEMP, MAX_POINTS, clamp, minPercentForTemp, curveValue, floorValue } from '../curveMath.js'

const props = defineProps({
  points: { type: Array, required: true },   // [[temp, pct], ...] raw (unsorted ok)
  disabled: { type: Boolean, default: false },
  boost: { type: Boolean, default: true },   // live CPU boost: picks the strict or the lower floor
})
const emit = defineEmits(['update:points', 'commit'])

const ASPECT = 2.7        // width / height — shorter now that it shares the card with a side panel
const ML = 50
const MR = 16
const MT = 20
const MB = 30
const HIT_RADIUS = 14

const wrapEl = ref(null)
const canvasEl = ref(null)
let dragIdx = null
let dragXLocked = false
let dpr = window.devicePixelRatio || 1

// CSS-pixel logical size (NOT the backing bitmap size) — all draw/hit-test
// math is in this space, exactly like before, just recomputed on resize.
let W = 640
let H = W / ASPECT
let plotW = W - ML - MR
let plotH = H - MT - MB

function tempToX(t) { return ML + ((t - MIN_TEMP) / (MAX_TEMP - MIN_TEMP)) * plotW }
function pctToY(p) { return MT + ((100 - p) / 100) * plotH }
function xToTemp(x) {
  const frac = (x - ML) / plotW
  return clamp(Math.round(MIN_TEMP + frac * (MAX_TEMP - MIN_TEMP)), MIN_TEMP, MAX_TEMP - 1)
}
function yToPct(y) {
  const frac = (y - MT) / plotH
  return clamp(Math.round(100 - frac * 100), 0, 100)
}

function canvasPos(ev) {
  const rect = canvasEl.value.getBoundingClientRect()
  return {
    x: ((ev.clientX - rect.left) / rect.width) * W,
    y: ((ev.clientY - rect.top) / rect.height) * H,
  }
}

function hitTest(x, y) {
  let best = null
  let bestDist = HIT_RADIUS
  props.points.forEach((pt, i) => {
    const d = Math.hypot(tempToX(pt[0]) - x, pctToY(pt[1]) - y)
    if (d <= bestDist) { best = i; bestDist = d }
  })
  return best
}

function minTempIndex() {
  if (props.points.length === 0) return -1
  let idx = 0
  for (let i = 1; i < props.points.length; i++) {
    if (props.points[i][0] < props.points[idx][0]) idx = i
  }
  return idx
}

function onDown(ev) {
  if (props.disabled) return
  canvasEl.value.setPointerCapture(ev.pointerId)
  const { x, y } = canvasPos(ev)
  const idx = hitTest(x, y)
  if (idx !== null) {
    dragIdx = idx
    dragXLocked = minTempIndex() === idx
  } else {
    if (props.points.length >= MAX_POINTS - 1) return // 29 + the pinned 90°C point = 30 max
    const isFirst = props.points.length === 0
    const t = isFirst ? MIN_TEMP : xToTemp(x)
    let p = yToPct(y)
    p = Math.max(p, minPercentForTemp(t, props.boost))
    const next = [...props.points, [t, p]]
    emit('update:points', next)
    dragIdx = next.length - 1
    dragXLocked = isFirst
  }
  draw()
}

function onMove(ev) {
  if (dragIdx === null) return
  const { x, y } = canvasPos(ev)
  const t = dragXLocked ? MIN_TEMP : xToTemp(x)
  let p = yToPct(y)
  p = Math.max(p, minPercentForTemp(t, props.boost))
  const next = [...props.points]
  next[dragIdx] = [t, p]
  emit('update:points', next)
  draw()
}

function onUp() {
  if (dragIdx === null) return
  const sorted = [...props.points].sort((a, b) => a[0] - b[0])
  emit('update:points', sorted)
  dragIdx = null
  dragXLocked = false
  draw()
  emit('commit')
}

function onDblClick(ev) {
  if (props.disabled) return
  const { x, y } = canvasPos(ev)
  const idx = hitTest(x, y)
  if (idx === null) return
  if (minTempIndex() === idx) return // left anchor can't be removed
  const next = props.points.filter((_, i) => i !== idx)
  emit('update:points', next)
  draw()
  emit('commit')
}

function resize() {
  const canvas = canvasEl.value
  const wrap = wrapEl.value
  if (!canvas || !wrap) return
  const cssWidth = wrap.clientWidth
  if (cssWidth <= 0) return
  W = cssWidth
  H = W / ASPECT
  plotW = W - ML - MR
  plotH = H - MT - MB
  dpr = window.devicePixelRatio || 1
  canvas.style.width = W + 'px'
  canvas.style.height = H + 'px'
  canvas.width = Math.round(W * dpr)
  canvas.height = Math.round(H * dpr)
  draw()
}

function draw() {
  const canvas = canvasEl.value
  if (!canvas) return
  const ctx = canvas.getContext('2d')
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0) // so all drawing below stays in CSS-pixel units
  const styles = getComputedStyle(document.documentElement)
  const surface = styles.getPropertyValue('--surface').trim() || '#fff'
  const grid = styles.getPropertyValue('--border').trim() || '#ccc'
  const muted = styles.getPropertyValue('--muted').trim() || '#888'
  const primary = styles.getPropertyValue('--primary').trim() || '#1b6ec2'
  const floor = styles.getPropertyValue('--warn').trim() || '#b97c00'

  ctx.clearRect(0, 0, W, H)
  ctx.fillStyle = surface
  ctx.fillRect(0, 0, W, H)

  // grid + axis labels
  ctx.strokeStyle = grid
  ctx.fillStyle = muted
  ctx.font = '11px system-ui, sans-serif'
  ctx.lineWidth = 1
  for (let t = MIN_TEMP; t <= MAX_TEMP; t += 10) {
    const x = tempToX(t)
    ctx.beginPath(); ctx.moveTo(x, MT); ctx.lineTo(x, H - MB); ctx.stroke()
    ctx.textAlign = 'center'
    ctx.fillText(`${t}°C`, x, H - MB + 18)
  }
  for (let p = 0; p <= 100; p += 25) {
    const y = pctToY(p)
    ctx.beginPath(); ctx.moveTo(ML, y); ctx.lineTo(W - MR, y); ctx.stroke()
    ctx.textAlign = 'right'
    ctx.fillText(`${p}%`, ML - 8, y + 4)
  }

  // safety floor (dashed, smooth; follows the live CPU boost state)
  ctx.strokeStyle = floor
  ctx.setLineDash([4, 4])
  ctx.beginPath()
  for (let t = MIN_TEMP; t <= MAX_TEMP + 1e-9; t += 0.25) {
    const x = tempToX(t)
    const y = pctToY(floorValue(t, props.boost))
    if (t === MIN_TEMP) ctx.moveTo(x, y)
    else ctx.lineTo(x, y)
  }
  ctx.stroke()
  ctx.setLineDash([])

  if (props.points.length === 0) {
    ctx.fillStyle = muted
    ctx.textAlign = 'center'
    ctx.fillText('Clique pour ajouter un point', W / 2, H / 2)
    return
  }

  // curve line: smooth monotone cubic + floor clamp, same maths as the live control
  const first = Math.min(...props.points.map((pt) => pt[0]))
  ctx.strokeStyle = primary
  ctx.lineWidth = 2.5
  ctx.lineJoin = 'round'
  ctx.beginPath()
  for (let t = first; t <= MAX_TEMP + 1e-9; t += 0.25) {
    const x = tempToX(t)
    const y = pctToY(curveValue(props.points, t, props.boost))
    if (t === first) ctx.moveTo(x, y)
    else ctx.lineTo(x, y)
  }
  ctx.stroke()

  // draggable points (raw, not normalized, so dragging feels direct)
  const anchorIdx = minTempIndex()
  props.points.forEach((pt, i) => {
    const x = tempToX(pt[0])
    const y = pctToY(pt[1])
    ctx.beginPath()
    ctx.arc(x, y, i === anchorIdx ? 6 : 5, 0, Math.PI * 2)
    ctx.fillStyle = i === anchorIdx ? floor : primary
    ctx.fill()
    ctx.lineWidth = 2
    ctx.strokeStyle = surface
    ctx.stroke()
  })

  // fixed 100%-at-90C anchor marker
  ctx.fillStyle = muted
  ctx.textAlign = 'right'
  ctx.font = '10px system-ui, sans-serif'
  ctx.fillText('100% (fixe)', tempToX(MAX_TEMP) - 10, pctToY(100) - 10)
}

let observer = null
onMounted(() => {
  resize()
  observer = new ResizeObserver(resize)
  if (wrapEl.value) observer.observe(wrapEl.value)
})
onBeforeUnmount(() => { if (observer) observer.disconnect() })
watch(() => props.points, draw, { deep: true })
watch(() => props.boost, draw)
</script>
