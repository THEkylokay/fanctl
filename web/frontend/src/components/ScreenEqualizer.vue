<template>
  <section class="card eq-card">
    <h2>Égaliseur de luminosité</h2>
    <p class="help-text">
      Mesure chaque écran au luxmètre à 100 % (blanc plein écran, même distance), saisis les lux : fanctl calcule
      le réglage de chaque écran pour qu'ils éclairent pareil au niveau commun choisi. Rien n'est appliqué tant
      que tu n'appuies pas sur « Appliquer ». 100 % = tout le monde aussi lumineux que l'écran le plus faible.
    </p>

    <div v-for="r in rows" :key="r.key" class="eq-row">
      <div class="sensor-row">
        <span>{{ r.name }} <span class="screen-conn">{{ r.connector }}</span></span>
        <span class="screen-kind" v-if="r.gamma">γ {{ r.gamma }}</span>
      </div>
      <div class="slider-row">
        <input type="number" min="1" step="any" inputmode="decimal" placeholder="lux à 100 %" v-model.number="r.lux_max"
               @change="save(r)" style="flex:1; min-width:0;" />
        <span class="srow-label" style="min-width:0;">lux</span>
      </div>
      <details class="calib">
        <summary>Affiner (2ᵉ mesure à un niveau réduit)</summary>
        <div class="slider-row">
          <input type="number" min="1" max="99" step="any" inputmode="decimal" placeholder="% réglé" v-model.number="r.mid_pct"
                 @change="save(r)" style="flex:1; min-width:0;" />
          <input type="number" min="0.1" step="any" inputmode="decimal" placeholder="lux lus" v-model.number="r.mid_lux"
                 @change="save(r)" style="flex:1; min-width:0;" />
        </div>
        <p class="help-text">Sans ça : rétroéclairage réel (portable, DDC) = linéaire, voile = courbe 2,2. Avec : la courbe est ajustée sur ta mesure.</p>
      </details>
    </div>

    <div class="slider-row" style="margin-top:10px;">
      <span class="srow-label">Niveau</span>
      <input type="range" min="1" max="100" v-model.number="pct" @change="refreshPreview" />
      <span class="slider-readout">{{ pct }}%</span>
    </div>
    <p class="help-text" v-if="preview && preview.target_lux != null">
      ≈ {{ preview.target_lux }} lux sur chaque écran (le plus faible peut faire {{ preview.ref_lux }} lux).
    </p>

    <table class="eq-table" v-if="preview && Object.keys(preview.levels).length">
      <tr v-for="(l, key) in preview.levels" :key="key">
        <td>{{ l.connector }}</td>
        <td class="num">{{ l.pct }}%</td>
        <td class="num">≈ {{ l.lux }} lux</td>
        <td class="note">{{ l.clamped === 'min' ? 'trop sombre : minimum atteint' : l.clamped === 'max' ? 'maximum atteint' : '' }}</td>
      </tr>
    </table>
    <p class="status-line" v-if="preview && preview.skipped && preview.skipped.length">
      Sans mesure (ignorés) : {{ preview.skipped.map((x) => x.name).join(', ') }}
    </p>
    <p class="status-line danger" v-if="err">{{ err }}</p>

    <div class="btn-row">
      <button class="btn" :disabled="busy || !hasLevels" @click="apply">✅ Appliquer aux écrans</button>
      <button class="btn" :disabled="busy || !hasLevels || !profileName" @click="saveToProfile"
              :title="profileName ? 'Rattache ces luminosités au profil sélectionné : elles s\'appliquent quand il est activé' : 'Sélectionne un profil'">
        💾 Dans le profil{{ profileName ? ' « ' + profileName + ' »' : '' }}
      </button>
    </div>
  </section>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { api } from '../api.js'

const props = defineProps({ profileName: { type: String, default: '' } })
const emit = defineEmits(['error', 'applied', 'save-profile'])

const rows = ref([])
const pct = ref(Number(localStorage.getItem('fanctl.eq.pct')) || 25)
const preview = ref(null)
const busy = ref(false)
const err = ref('')
const hasLevels = computed(() => preview.value && Object.keys(preview.value.levels).length > 0)

function num(v) { return typeof v === 'number' && isFinite(v) && v > 0 ? v : null }

async function load() {
  try {
    rows.value = (await api.equalizer()).screens
    await refreshPreview()
  } catch (e) { err.value = e.message || String(e) }
}

async function refreshPreview() {
  localStorage.setItem('fanctl.eq.pct', String(pct.value))
  try {
    err.value = ''
    preview.value = await api.equalize(pct.value, false)
  } catch (e) { err.value = e.message || String(e) }
}

async function save(r) {
  try {
    err.value = ''
    const v = await api.saveEqualizer(r.key, num(r.lux_max), num(r.mid_pct), num(r.mid_lux))
    rows.value = v.screens
    await refreshPreview()
  } catch (e) {
    err.value = e.message || String(e)
    load()
  }
}

async function apply() {
  busy.value = true
  try {
    err.value = ''
    preview.value = await api.equalize(pct.value, true)
    emit('applied')
  } catch (e) { err.value = e.message || String(e) } finally { busy.value = false }
}

function saveToProfile() {
  const levels = {}
  for (const [k, l] of Object.entries(preview.value.levels)) levels[k] = l.pct
  emit('save-profile', levels)
}

onMounted(load)
</script>

<style scoped>
.eq-row { padding: 6px 0; border-bottom: 1px solid var(--border); }
.eq-table { width: 100%; border-collapse: collapse; margin: 6px 0; font-size: 14px; }
.eq-table td { padding: 3px 6px; }
.eq-table .num { text-align: right; font-variant-numeric: tabular-nums; }
.eq-table .note { color: var(--warn); font-size: 12px; }
</style>
