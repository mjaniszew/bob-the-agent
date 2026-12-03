/// <reference types="node" />
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'

const css = readFileSync(path.resolve(import.meta.dirname, '../index.css'), 'utf8')

function block(selector: string): string {
  const start = css.indexOf(`${selector} {`)
  expect(start).toBeGreaterThanOrEqual(0)
  return css.slice(start, css.indexOf('}', start))
}

function hue(hex: string): { h: number; s: number } {
  const n = parseInt(hex.slice(1), 16)
  const [r, g, b] = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((v) => v / 255)
  const max = Math.max(r, g, b)
  const min = Math.min(r, g, b)
  const d = max - min
  if (d === 0) return { h: 0, s: 0 }
  const l = (max + min) / 2
  const s = d / (1 - Math.abs(2 * l - 1))
  let h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4
  h *= 60
  return { h: h < 0 ? h + 360 : h, s }
}

describe('gray palette (D5)', () => {
  it('dark uses the task-27 background and foreground', () => {
    const dark = block('.dark')
    expect(dark).toMatch(/--background: #1f2125;/)
    expect(dark).toMatch(/--foreground: #d6d7db;/)
    expect(dark).toMatch(/--sidebar: #25272c;/)
    expect(dark).toMatch(/--border: #34363c;/)
  })

  it('light is white with a near-black foreground', () => {
    const light = block(':root')
    expect(light).toMatch(/--background: #ffffff;/)
    expect(light).toMatch(/--foreground: #1b1b1f;/)
  })

  it('has no green hue outside the status-ok colour', () => {
    for (const sel of [':root', '.dark']) {
      for (const line of block(sel).split('\n')) {
        const m = line.match(/--([\w-]+):\s*(#[0-9a-f]{6})/i)
        if (!m || m[1] === 'status-ok') continue
        const { h, s } = hue(m[2])
        const green = s > 0.15 && h >= 75 && h <= 170
        expect(green, `${sel} --${m[1]} ${m[2]} is green`).toBe(false)
      }
    }
  })
})
