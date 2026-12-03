import { formatBytes, formatDuration, percent, relativeTime } from './format'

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
