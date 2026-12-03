/** Small display helpers shared by the dashboard pages. */

const DASH = '—'

/** Accepts epoch ms, epoch seconds (values below 1e11) or an ISO string. */
function toMillis(value: number | string | null | undefined): number | null {
  if (value === null || value === undefined) return null
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return null
    return value < 1e11 ? value * 1000 : value
  }
  const parsed = Date.parse(value)
  return Number.isNaN(parsed) ? null : parsed
}

export function relativeTime(
  value: number | string | null | undefined,
  now: number = Date.now(),
): string {
  const ms = toMillis(value)
  if (ms === null) return DASH
  const secs = Math.max(0, Math.floor((now - ms) / 1000))
  if (secs < 10) return 'just now'
  if (secs < 60) return `${secs}s ago`
  const mins = Math.floor(secs / 60)
  if (mins < 60) return `${mins}m ago`
  const hours = Math.floor(mins / 60)
  if (hours < 24) return `${hours}h ago`
  return `${Math.floor(hours / 24)}d ago`
}

const UNITS = ['KB', 'MB', 'GB', 'TB']

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return DASH
  if (bytes < 1024) return `${bytes} B`
  let value = bytes / 1024
  let unit = 0
  while (value >= 1024 && unit < UNITS.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value.toFixed(1)} ${UNITS[unit]}`
}

export function percent(
  part: number | null | undefined,
  total: number | null | undefined,
): number | null {
  if (part === null || part === undefined || !total) return null
  return Math.round((part / total) * 100)
}

/** Seconds as the two largest units: "45s", "2m 5s", "3h 12m", "1d 1h". */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return 'n/a'
  const total = Math.max(0, Math.floor(seconds))
  const units: Array<[string, number]> = [
    ['d', Math.floor(total / 86400)],
    ['h', Math.floor((total % 86400) / 3600)],
    ['m', Math.floor((total % 3600) / 60)],
    ['s', total % 60],
  ]
  const first = units.findIndex(([, n]) => n > 0)
  if (first === -1) return '0s'
  return units
    .slice(first, first + 2)
    .filter(([, n], i) => i === 0 || n > 0)
    .map(([unit, n]) => `${n}${unit}`)
    .join(' ')
}

/** A future time as "in 3h" (past times fall back to relativeTime). */
export function untilTime(
  value: number | string | null | undefined,
  now: number = Date.now(),
): string {
  const ms = toMillis(value)
  if (ms === null) return 'n/a'
  if (ms <= now) return relativeTime(ms, now)
  const secs = Math.floor((ms - now) / 1000)
  if (secs < 60) return `in ${secs}s`
  const mins = Math.floor(secs / 60)
  if (mins < 60) return `in ${mins}m`
  const hours = Math.floor(mins / 60)
  if (hours < 24) return `in ${hours}h`
  return `in ${Math.floor(hours / 24)}d`
}

/** An absolute time as "YYYY-MM-DD HH:MM:SS UTC". */
export function formatTimestamp(value: number | string | null | undefined): string {
  const ms = toMillis(value)
  if (ms === null) return 'n/a'
  return `${new Date(ms).toISOString().slice(0, 19).replace('T', ' ')} UTC`
}

/** Shared "n/a" rule: null/undefined/non-finite/empty values (and a
 * formatter's dash fallback) render as "n/a"; `fmt` formats present values. */
export function na<T>(value: T | null | undefined, fmt?: (value: T) => string): string {
  if (value === null || value === undefined || value === '') return 'n/a'
  if (typeof value === 'number' && !Number.isFinite(value)) return 'n/a'
  const out = fmt ? fmt(value) : String(value)
  return out === DASH || out === '' ? 'n/a' : out
}
