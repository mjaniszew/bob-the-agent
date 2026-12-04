import { formatBytes, formatDuration, formatTimestamp, na, percent, relativeTime, untilTime } from './format'

describe('relativeTime', () => {
  const now = Date.parse('2026-12-03T12:00:00Z')

  it('formats seconds, minutes, hours and days ago', () => {
    expect(relativeTime(now - 90_000, now)).toBe('1m ago')
    expect(relativeTime(now - 5_000, now)).toBe('just now')
    expect(relativeTime(now - 45_000, now)).toBe('45s ago')
    expect(relativeTime(now - 2 * 3600_000, now)).toBe('2h ago')
    expect(relativeTime(now - 3 * 86400_000, now)).toBe('3d ago')
  })

  it('accepts ISO strings and epoch seconds', () => {
    expect(relativeTime('2026-12-03T11:58:30Z', now)).toBe('1m ago')
    expect(relativeTime(now / 1000 - 90, now)).toBe('1m ago')
  })

  it('returns an em dash for missing or invalid input', () => {
    expect(relativeTime(null, now)).toBe('—')
    expect(relativeTime('nope', now)).toBe('—')
  })
})

describe('formatBytes', () => {
  it('scales to binary units with one decimal', () => {
    expect(formatBytes(1536)).toBe('1.5 KB')
    expect(formatBytes(512)).toBe('512 B')
    expect(formatBytes(3 * 1024 ** 3)).toBe('3.0 GB')
  })

  it('returns an em dash for null', () => {
    expect(formatBytes(null)).toBe('—')
  })
})

describe('percent', () => {
  it('returns a rounded percentage', () => {
    expect(percent(1, 4)).toBe(25)
    expect(percent(1, 3)).toBe(33)
  })

  it('returns null when the total is missing or zero', () => {
    expect(percent(1, 0)).toBeNull()
    expect(percent(null, 4)).toBeNull()
  })
})

describe('formatDuration', () => {
  it('formats seconds as the two largest units', () => {
    expect(formatDuration(45)).toBe('45s')
    expect(formatDuration(125)).toBe('2m 5s')
    expect(formatDuration(3 * 3600 + 12 * 60 + 7)).toBe('3h 12m')
    expect(formatDuration(90061)).toBe('1d 1h')
  })

  it('returns n/a for missing or invalid input', () => {
    expect(formatDuration(null)).toBe('n/a')
    expect(formatDuration(undefined)).toBe('n/a')
    expect(formatDuration(Number.NaN)).toBe('n/a')
  })
})

describe('untilTime', () => {
  const now = Date.parse('2026-12-03T12:00:00Z')
  it('formats a future time as "in …"', () => {
    expect(untilTime('2026-12-03T15:00:00Z', now)).toBe('in 3h')
    expect(untilTime('2026-12-03T12:05:30Z', now)).toBe('in 5m')
    expect(untilTime('2026-12-05T12:00:00Z', now)).toBe('in 2d')
    expect(untilTime('2026-12-03T12:00:20Z', now)).toBe('in 20s')
  })
  it('falls back to relativeTime for the past and n/a for missing', () => {
    expect(untilTime('2026-12-03T11:00:00Z', now)).toBe('1h ago')
    expect(untilTime(null, now)).toBe('n/a')
    expect(untilTime('garbage', now)).toBe('n/a')
  })
})

describe('formatTimestamp', () => {
  it('renders an ISO time as UTC "YYYY-MM-DD HH:MM:SS UTC"', () => {
    expect(formatTimestamp('2026-12-03T15:04:05+00:00')).toBe('2026-12-03 15:04:05 UTC')
    expect(formatTimestamp('2026-12-03T17:04:05+02:00')).toBe('2026-12-03 15:04:05 UTC')
  })
  it('returns n/a for missing or invalid input', () => {
    expect(formatTimestamp(null)).toBe('n/a')
    expect(formatTimestamp('nope')).toBe('n/a')
  })
})

describe('na', () => {
  it('maps null/undefined/non-finite/empty and the dash fallback to n/a', () => {
    expect(na(null)).toBe('n/a')
    expect(na(undefined)).toBe('n/a')
    expect(na(Number.NaN)).toBe('n/a')
    expect(na('')).toBe('n/a')
    expect(na('—')).toBe('n/a')
    expect(na(0)).toBe('0')
    expect(na('x')).toBe('x')
  })
  it('applies a formatter to present values only', () => {
    expect(na(2048, formatBytes)).toBe('2.0 KB')
    expect(na(null, formatBytes)).toBe('n/a')
    expect(na('garbage', (v) => relativeTime(v))).toBe('n/a')
  })
})
