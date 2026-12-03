/** Typed wrapper over `window.bobTheme` (installed by the head script). */
import { THEME_MODES, type ThemeMode } from './themeHeadScript'

export type { ThemeMode }
export { THEME_MODES }

declare global {
  interface Window {
    bobTheme?: { mode: () => string; set: (mode: string) => void }
  }
}

export function getThemeMode(): ThemeMode {
  const mode = window.bobTheme?.mode()
  return (THEME_MODES as readonly string[]).includes(mode ?? '') ? (mode as ThemeMode) : 'system'
}

export function setThemeMode(mode: ThemeMode): void {
  window.bobTheme?.set(mode)
}
