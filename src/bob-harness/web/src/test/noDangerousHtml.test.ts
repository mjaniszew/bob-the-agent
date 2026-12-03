/// <reference types="node" />
// R10 XSS guard: no component may render raw HTML.
import { readdirSync, readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'

const SRC = path.resolve(import.meta.dirname, '..')
const SELF = path.resolve(import.meta.dirname, 'noDangerousHtml.test.ts')
const FORBIDDEN = ['dangerously', 'SetInnerHTML'].join('')

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) return sources(full)
    return /\.(ts|tsx|js|jsx)$/.test(entry.name) ? [full] : []
  })
}

describe('XSS guard (R10)', () => {
  it('scans the whole src tree', () => {
    expect(sources(SRC).length).toBeGreaterThan(10)
  })

  it(`no file under src/ uses ${FORBIDDEN}`, () => {
    const offenders = sources(SRC).filter(
      (file) => file !== SELF && readFileSync(file, 'utf8').includes(FORBIDDEN),
    )
    expect(offenders).toEqual([])
  })
})
