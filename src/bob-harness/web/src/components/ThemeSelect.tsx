import { useEffect, useState } from 'react'
import { SunMoon } from 'lucide-react'
import { cn } from 'cn'
import { getThemeMode, setThemeMode, type ThemeMode } from '@/lib/theme'

const LABELS: Record<ThemeMode, string> = { system: 'System', light: 'Light', dark: 'Dark' }

/** Dark / light / system switch over the cookie-backed head script. */
export function ThemeSelect({ className }: { className?: string }) {
  const [mode, setMode] = useState<ThemeMode>(getThemeMode)
  // bfcache restore / another tab may have changed the cookie: the head
  // script re-reads it on pageshow; follow it here too.
  useEffect(() => {
    const sync = () => setMode(getThemeMode())
    window.addEventListener('pageshow', sync)
    return () => window.removeEventListener('pageshow', sync)
  }, [])
  return (
    <label className={cn('flex items-center gap-2 text-xs', className)}>
      <SunMoon aria-hidden className="size-4 shrink-0" />
      <span className="sr-only">Colour theme</span>
      <select
        data-testid="theme-select"
        aria-label="colour theme"
        autoComplete="off"
        value={mode}
        onChange={(event) => {
          const next = event.target.value as ThemeMode
          setThemeMode(next)
          setMode(next)
        }}
        className="h-7 min-w-0 flex-1 rounded-md border border-sidebar-border bg-sidebar px-1.5 text-xs uppercase tracking-wide text-sidebar-foreground outline-none focus-visible:ring-2 focus-visible:ring-sidebar-ring"
      >
        {(Object.keys(LABELS) as ThemeMode[]).map((value) => (
          <option key={value} value={value}>
            {LABELS[value]}
          </option>
        ))}
      </select>
    </label>
  )
}
