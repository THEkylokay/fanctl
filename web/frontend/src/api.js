// Appels à l'API du serveur. Une erreur renvoie { error }.

export class ApiError extends Error {
  constructor(message, status = 0) {
    super(message)
    this.status = status
  }
}

async function request(method, url, body) {
  const options = { method, headers: { Accept: 'application/json' } }
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json'
    options.body = JSON.stringify(body)
  }
  let response
  try {
    response = await fetch(url, options)
  } catch {
    throw new ApiError('connection_lost')
  }
  let data = null
  try {
    data = await response.json()
  } catch {
    data = null
  }
  if (response.status === 401) {
    window.location.assign('/login')
    throw new ApiError('unauthorized', 401)
  }
  if (!response.ok) {
    throw new ApiError(data?.error || response.statusText, response.status)
  }
  return data
}

export const api = {
  state: () => request('GET', '/api/state'),
  setFan: (mode) => request('POST', '/api/fan', { mode }),
  setTurbo: (pct) => request('POST', '/api/turbo', { pct }),
  setCpuClock: (mhz) => request('POST', '/api/cpu-clock', { mhz }),
  setGpuClock: (mhz) => request('POST', '/api/gpu-clock', { mhz }),
  setPowerMode: (mode) => request('POST', '/api/power-mode', { mode }),
  createProfile: () => request('POST', '/api/profiles'),
  duplicateProfile: (id, points) => request('POST', `/api/profiles/${encodeURIComponent(id)}/duplicate`, points ? { points } : {}),
  selectProfile: (id) => request('POST', `/api/profiles/${encodeURIComponent(id)}/select`),
  updateProfile: (id, body) => request('PUT', `/api/profiles/${encodeURIComponent(id)}`, body),
  setDefaultProfile: (id) => request('PUT', '/api/default-profile', { id }),
  deleteProfile: (id) => request('DELETE', `/api/profiles/${encodeURIComponent(id)}`),
  logout: () => request('POST', '/api/auth/logout'),
  lockScreen: () => request('POST', '/api/system/lock'),
  unlockScreen: (password) => request('POST', '/api/system/unlock', { password }),
  setSleepBlocked: (blocked) => request('POST', '/api/system/sleep-block', { blocked }),
  setAutoLock: (enabled) => request('POST', '/api/system/auto-lock', { enabled }),
  unstickFan: () => request('POST', '/api/system/unstick-fan'),
  setNightMode: (active) => request('POST', '/api/system/night-mode', { active }),
  displays: () => request('GET', '/api/displays'),
  setDisplays: (enabled) => request('POST', '/api/displays', { enabled }),
  screens: (refresh = false) => request('GET', refresh ? '/api/screens?refresh=1' : '/api/screens'),
  windows: () => request('GET', '/api/windows'),
  setWindowRule: (rule) => request('PUT', '/api/windows/rule', rule),
  deleteWindowRule: (id) => request('POST', '/api/windows/delete', { id }),
  captureWindow: (id) => request('POST', '/api/windows/capture', { id }),
  applyWindows: (id) => request('POST', '/api/windows/apply', id ? { id } : {}),
  setWindowOptions: (o) => request('PUT', '/api/windows/options', o),
  equalizer: () => request('GET', '/api/screens/equalizer'),
  saveEqualizer: (key, lux_max, mid_pct, mid_lux) => request('PUT', '/api/screens/equalizer', { key, lux_max, mid_pct, mid_lux }),
  equalize: (pct, apply = false) => request('POST', '/api/screens/equalize', { pct, apply }),
  setVeilAll: (enabled) => request('POST', '/api/screens/veil-all', { enabled }),
  setScreenCeiling: (key, pct) => request('POST', '/api/screens/ceiling', { key, pct }),
  setScreenBrightness: (key, pct) => request('POST', '/api/screens/brightness', { key, pct }),
  setBrightness: (pct) => request('POST', '/api/brightness', { pct }),
  shutdownStart: (force = false) => request('POST', '/api/shutdown/start', { force }),
  shutdownCancel: () => request('POST', '/api/shutdown/cancel'),
  shutdownDismiss: () => request('POST', '/api/shutdown/dismiss'),
  shutdownSchedule: (at) => request('PUT', '/api/shutdown/schedule', { at }),
  shutdownUnschedule: () => request('DELETE', '/api/shutdown/schedule'),
  apps: () => request('GET', '/api/apps'),
  appStart: (id) => request('POST', `/api/apps/${encodeURIComponent(id)}/start`),
  appStop: (id) => request('POST', `/api/apps/${encodeURIComponent(id)}/stop`),
  remote: () => request('GET', '/api/remote'),
  setRemote: (enabled) => request('PUT', '/api/remote', { enabled }),
  setRemoteControls: (armed, password) => request('POST', '/api/remote/controls', { armed, password }),
  remoteMonitors: () => request('GET', '/api/remote/monitors'),
  remoteInput: (events) => request('POST', '/api/remote/input', { events }),
}

// Flux d'état en direct (SSE). onState est appelé à chaque mise à jour, y compris
// la toute première (envoyée dès la connexion). Se reconnecte automatiquement.
export function watchState(onState) {
  let source = null
  let closed = false

  function connect() {
    if (closed) return
    source = new EventSource('/api/events')
    source.addEventListener('state', (e) => {
      try {
        onState(JSON.parse(e.data))
      } catch {
        /* ignore a malformed frame, the next one will catch it up */
      }
    })
    source.onerror = () => {
      source.close()
      if (!closed) setTimeout(connect, 2000)
    }
  }
  connect()

  return () => {
    closed = true
    if (source) source.close()
  }
}
