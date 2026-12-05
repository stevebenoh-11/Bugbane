// Pure formatting helpers (no React), shared by every page and unit-tested.

const DASH = '—'

/** Seconds → "42s", "3m 05s", "1h 02m". null/undefined/NaN/negative → "—". */
export function fmtDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) return DASH
  const s = Math.round(seconds)
  if (s < 60) return `${s}s`
  if (s < 3600) {
    const m = Math.floor(s / 60)
    return `${m}m ${String(s % 60).padStart(2, '0')}s`
  }
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  return `${h}h ${String(m).padStart(2, '0')}m`
}

/** ISO timestamp relative to `now` (ms): "just now", "42s ago", "3m ago", "2h ago", "4d ago", "in 3m". */
export function fmtRelative(ts: string | null | undefined, now: number = Date.now()): string {
  if (!ts) return DASH
  const t = Date.parse(ts)
  if (Number.isNaN(t)) return DASH
  const diff = Math.round((now - t) / 1000)
  const abs = Math.abs(diff)
  let unit: string
  if (abs < 5) return 'just now'
  if (abs < 60) unit = `${abs}s`
  else if (abs < 3600) unit = `${Math.floor(abs / 60)}m`
  else if (abs < 86400) unit = `${Math.floor(abs / 3600)}h`
  else unit = `${Math.floor(abs / 86400)}d`
  return diff >= 0 ? `${unit} ago` : `in ${unit}`
}

/** ISO → local "2026-12-05 10:15:30" (for title attributes and tables). */
export function fmtAbsolute(ts: string | null | undefined): string {
  if (!ts) return DASH
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return DASH
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

/** Seconds until `ts` as "m:ss" (or "h:mm:ss"); "0:00" once passed. */
export function fmtCountdown(ts: string, now: number = Date.now()): string {
  const left = Math.max(0, Math.floor((Date.parse(ts) - now) / 1000))
  if (Number.isNaN(left)) return DASH
  const h = Math.floor(left / 3600)
  const m = Math.floor((left % 3600) / 60)
  const s = String(left % 60).padStart(2, '0')
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`
}

/** 0..1 → "86%". */
export function fmtPct(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return DASH
  return `${(value * 100).toFixed(digits)}%`
}

export function fmtUsd(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return DASH
  return value < 0.01 && value > 0 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`
}

export function fmtNum(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return DASH
  return Number.isInteger(value) ? String(value) : value.toFixed(digits)
}

/** "AWAITING_APPROVAL" → "awaiting approval"; "restart_service" stays as-is for code. */
export function humanize(value: string): string {
  return value.replaceAll('_', ' ').toLowerCase()
}

/** Mean of the finite numbers in `values`, or null when there are none. */
export function mean(values: readonly (number | null | undefined)[]): number | null {
  const nums = values.filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
  if (nums.length === 0) return null
  return nums.reduce((a, b) => a + b, 0) / nums.length
}
