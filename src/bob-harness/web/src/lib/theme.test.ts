import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { THEME_COOKIE, THEME_HEAD_SCRIPT, THEME_MODES } from './themeHeadScript'
import { getThemeMode, setThemeMode } from './theme'

type Listener = (event: { matches: boolean }) => void

function fakeMedia(initial: boolean) {
  const listeners: Listener[] = []
  const mq = {
    matches: initial,
    media: '(prefers-color-scheme: dark)',
    addEventListener: (_: string, fn: Listener) => listeners.push(fn),
    removeEventListener: vi.fn(),
    flip(next: boolean) {
      mq.matches = next
      listeners.forEach((fn) => fn({ matches: next }))
    },
  }
  window.matchMedia = vi.fn().mockReturnValue(mq) as unknown as typeof window.matchMedia
  return mq
}

function clearCookies() {
  for (const part of document.cookie.split(';')) {
    const name = part.split('=')[0].trim()
    if (name) document.cookie = `${name}=; Path=/; Max-Age=0`
  }
}

function runHeadScript() {
  // Same source that the Vite plugin inlines into index.html.
  new Function(THEME_HEAD_SCRIPT)()
}

const root = () => document.documentElement

describe('theme head script', () => {
  beforeEach(() => {
    clearCookies()
    root().removeAttribute('data-theme')
    root().removeAttribute('data-theme-mode')
    root().classList.remove('dark')
  })
  afterEach(() => {
    vi.restoreAllMocks()
    delete (window as { bobTheme?: unknown }).bobTheme
  })

  it('exports the task-27 cookie name and modes', () => {
    expect(THEME_COOKIE).toBe('bob_harness_theme')
    expect(THEME_MODES).toEqual(['system', 'light', 'dark'])
  })

  it('applies a dark cookie before paint', () => {
    fakeMedia(false)
    document.cookie = 'bob_harness_theme=dark; Path=/'
    runHeadScript()
    expect(root().dataset.theme).toBe('dark')
    expect(root().dataset.themeMode).toBe('dark')
    expect(root().classList.contains('dark')).toBe(true)
  })

  it('no cookie + OS dark -> system/dark', () => {
    fakeMedia(true)
    runHeadScript()
    expect(root().dataset.themeMode).toBe('system')
    expect(root().dataset.theme).toBe('dark')
    expect(root().classList.contains('dark')).toBe(true)
  })

  it('a light cookie wins over an OS dark preference', () => {
    fakeMedia(true)
    document.cookie = 'bob_harness_theme=light; Path=/'
    runHeadScript()
    expect(root().dataset.theme).toBe('light')
    expect(root().classList.contains('dark')).toBe(false)
  })

  it('an invalid cookie value means system', () => {
    fakeMedia(false)
    document.cookie = 'bob_harness_theme=purple; Path=/'
    runHeadScript()
    expect(root().dataset.themeMode).toBe('system')
    expect(root().dataset.theme).toBe('light')
  })

  it('bobTheme.set writes the cookie (not HttpOnly) and applies it', () => {
    fakeMedia(false)
    runHeadScript()
    const writes: string[] = []
    const desc = Object.getOwnPropertyDescriptor(Document.prototype, 'cookie')!
    vi.spyOn(document, 'cookie', 'set').mockImplementation((value: string) => {
      writes.push(value)
      desc.set!.call(document, value)
    })
    window.bobTheme!.set('light')
    expect(writes).toHaveLength(1)
    expect(writes[0]).toContain('bob_harness_theme=light')
    expect(writes[0]).toContain('Max-Age=31536000')
    expect(writes[0]).toContain('Path=/')
    expect(writes[0]).toContain('SameSite=Lax')
    expect(writes[0]).not.toMatch(/HttpOnly/i)
    expect(writes[0]).not.toContain('Secure')
    expect(window.bobTheme!.mode()).toBe('light')
    expect(root().dataset.themeMode).toBe('light')
    window.bobTheme!.set('dark')
    expect(root().classList.contains('dark')).toBe(true)
    expect(document.cookie).toContain('bob_harness_theme=dark')
  })

  it('adds ; Secure to the cookie on https', () => {
    fakeMedia(false)
    const script = THEME_HEAD_SCRIPT
    const writes: string[] = []
    vi.spyOn(document, 'cookie', 'set').mockImplementation((value: string) => {
      writes.push(value)
    })
    // Evaluate with a shadowed `location` whose protocol is https.
    new Function('location', script)({ protocol: 'https:' })
    window.bobTheme!.set('dark')
    expect(writes[0]).toMatch(/; Secure$/)
  })

  it('in system mode an OS flip re-applies live; not in a fixed mode', () => {
    const mq = fakeMedia(false)
    runHeadScript()
    expect(root().dataset.theme).toBe('light')
    mq.flip(true)
    expect(root().dataset.theme).toBe('dark')
    expect(root().classList.contains('dark')).toBe(true)
    window.bobTheme!.set('light')
    mq.flip(false)
    mq.flip(true)
    expect(root().dataset.theme).toBe('light')
  })

  it('re-reads the cookie on pageshow (bfcache / other tab)', () => {
    fakeMedia(false)
    runHeadScript()
    expect(root().dataset.theme).toBe('light')
    document.cookie = 'bob_harness_theme=dark; Path=/'
    window.dispatchEvent(new Event('pageshow'))
    expect(window.bobTheme!.mode()).toBe('dark')
    expect(root().dataset.theme).toBe('dark')
  })

  it('typed wrapper delegates to window.bobTheme', () => {
    fakeMedia(false)
    runHeadScript()
    setThemeMode('dark')
    expect(getThemeMode()).toBe('dark')
    expect(root().dataset.theme).toBe('dark')
  })

  it('typed wrapper falls back to system without the head script', () => {
    expect(getThemeMode()).toBe('system')
    expect(() => setThemeMode('light')).not.toThrow()
  })
})

describe('themeHeadPlugin (Vite transformIndexHtml)', () => {
  it('prepends the head script as an inline, non-module <script> in <head>', async () => {
    const { themeHeadPlugin } = await import('./themeHeadPlugin')
    const plugin = themeHeadPlugin()
    expect(plugin.name).toBe('bob-theme-head-script')
    const tags = plugin.transformIndexHtml.handler('<html><head></head></html>')
    expect(tags).toEqual([
      { tag: 'script', children: THEME_HEAD_SCRIPT, injectTo: 'head-prepend' },
    ])
  })
})
