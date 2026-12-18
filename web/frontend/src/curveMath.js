// Ports the pure math from ../../../app/curves.py (FLOOR_*_POINTS / _smooth /
// floor_value / normalize_points / curve_value) so the editor can clamp live
// while dragging, exactly like gui.py's canvas does. This is a UX nicety only,
// NOT the safety boundary — the server's curves.evaluate() re-applies the same
// floor unconditionally on every tick, regardless of what a client ever sends,
// so a bug here can't let the fan actually run below the floor.
// Keep in sync with app/curves.py if MIN_TEMP/MAX_TEMP/FLOOR_*_POINTS/MAX_POINTS change.

export const MIN_TEMP = 40
export const MAX_TEMP = 90
export const MAX_PROFILES = 20
export const MAX_POINTS = 30

// Smooth floors (monotone cubic through these anchors): strict with CPU boost
// ON, lower with it OFF. Only 90 °C = 100 % is common to both.
export const FLOOR_ON_POINTS = [[40, 0], [62, 0], [70, 14], [80, 20], [83, 32], [85, 50], [87, 67], [89, 88], [90, 100]]
export const FLOOR_OFF_POINTS = [[40, 0], [62, 0], [70, 10], [80, 16], [84, 22], [86, 30], [88, 48], [89, 70], [90, 100]]
export const DEFAULT_CURVE = FLOOR_ON_POINTS.map((pt) => [...pt])

export function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v))
}

// Python's round() is banker's rounding on .5, Math.round is half-up; the
// inputs here are floats where an exact .5 is vanishingly rare, so Math.round
// is fine (and the server re-clamps anyway).

// Monotone cubic (Fritsch-Carlson PCHIP), flat outside the first/last point.
// `points` sorted with strictly increasing temperatures.
export function smooth(points, tempC) {
  const n = points.length
  if (tempC <= points[0][0]) return points[0][1]
  if (tempC >= points[n - 1][0]) return points[n - 1][1]
  if (n === 2) {
    const [t0, p0] = points[0]
    const [t1, p1] = points[1]
    return p0 + ((tempC - t0) / (t1 - t0)) * (p1 - p0)
  }
  const h = []
  const delta = []
  for (let i = 0; i < n - 1; i++) {
    h.push(points[i + 1][0] - points[i][0])
    delta.push((points[i + 1][1] - points[i][1]) / h[i])
  }
  const d = new Array(n).fill(0)
  for (let i = 1; i < n - 1; i++) {
    if (delta[i - 1] * delta[i] > 0) {
      const w1 = 2 * h[i] + h[i - 1]
      const w2 = h[i] + 2 * h[i - 1]
      d[i] = (w1 + w2) / (w1 / delta[i - 1] + w2 / delta[i])
    }
  }
  const edge = (h0, h1, d0, d1) => {
    const v = ((2 * h0 + h1) * d0 - h0 * d1) / (h0 + h1)
    if (v * d0 <= 0) return 0
    if (d0 * d1 <= 0 && Math.abs(v) > 3 * Math.abs(d0)) return 3 * d0
    return v
  }
  d[0] = edge(h[0], h[1], delta[0], delta[1])
  d[n - 1] = edge(h[n - 2], h[n - 3], delta[n - 2], delta[n - 3])
  let k = 0
  while (k < n - 2 && tempC > points[k + 1][0]) k++
  const x = (tempC - points[k][0]) / h[k]
  const x2 = x * x
  const x3 = x2 * x
  return (2 * x3 - 3 * x2 + 1) * points[k][1] + (x3 - 2 * x2 + x) * h[k] * d[k]
    + (-2 * x3 + 3 * x2) * points[k + 1][1] + (x3 - x2) * h[k] * d[k + 1]
}

// boost true -> strict floor, false -> lower floor, null -> the lowest of both.
export function floorValue(tempC, boost = true) {
  if (boost === null) {
    return Math.min(smooth(FLOOR_ON_POINTS, tempC), smooth(FLOOR_OFF_POINTS, tempC))
  }
  return smooth(boost ? FLOOR_ON_POINTS : FLOOR_OFF_POINTS, tempC)
}

export function minPercentForTemp(tempC, boost = true) {
  return Math.round(floorValue(tempC, boost))
}

// Sorted/deduped/clamped points, always reaching (MAX_TEMP, 100) and capped at
// MAX_POINTS — same contract as curves.normalize_points().
export function normalizePoints(points, boost = null) {
  const cleaned = new Map()
  for (const [t, p] of points) {
    const tt = clamp(Math.round(t), MIN_TEMP, MAX_TEMP)
    let pp = clamp(Math.round(p), 0, 100)
    pp = Math.max(pp, minPercentForTemp(tt, boost))
    cleaned.set(tt, pp)
  }
  cleaned.set(MAX_TEMP, 100)
  let ordered = [...cleaned.entries()].sort((a, b) => a[0] - b[0])
  if (ordered.length > MAX_POINTS) {
    ordered = [...ordered.slice(0, MAX_POINTS - 1), ordered[ordered.length - 1]]
  }
  return ordered.map(([t, p]) => [t, p])
}

// Unrounded percent the live control would prescribe at tempC (smooth curve,
// then floor clamp). `points` must be non-empty.
export function curveValue(points, tempC, boost = true) {
  if (tempC >= MAX_TEMP) return 100
  return Math.max(smooth(normalizePoints(points, boost), tempC), floorValue(tempC, boost))
}
