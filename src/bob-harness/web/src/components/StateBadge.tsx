import { cn } from '@/lib/utils'

export type Tone = 'ok' | 'error' | 'waiting' | 'neutral'

const OK = new Set(['DONE', 'OK', 'SUCCESS', 'SUCCEEDED', 'FIRED'])
const ERROR = new Set(['FAILED', 'ERROR', 'INTERRUPTED', 'TIMEOUT'])
const WAITING = new Set(['WAITING_INPUT', 'WAITING', 'SKIPPED', 'MISFIRE_SKIP'])

/** Colour only carries meaning: green = done/ok, red = failed/error,
 * amber = waiting, everything else neutral gray. */
export function stateTone(state: string | null | undefined): Tone {
  const key = (state ?? '').toUpperCase()
  if (OK.has(key)) return 'ok'
  if (ERROR.has(key)) return 'error'
  if (WAITING.has(key)) return 'waiting'
  return 'neutral'
}

const TONE_CLASS: Record<Tone, string> = {
  ok: 'border-emerald-600/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400',
  error: 'border-red-600/30 bg-red-500/10 text-red-700 dark:text-red-400',
  waiting: 'border-amber-600/30 bg-amber-500/10 text-amber-700 dark:text-amber-400',
  neutral: 'border-border bg-muted text-muted-foreground',
}

/** Small mono state pill shared by the Home, Tasks and Jobs pages. */
export function StateBadge({
  state,
  className,
}: {
  state: string | null | undefined
  className?: string
}) {
  const tone = stateTone(state)
  return (
    <span
      data-testid="state-badge"
      data-tone={tone}
      className={cn(
        'inline-flex h-5 items-center rounded-sm border px-1.5 font-mono text-[11px] leading-none whitespace-nowrap',
        TONE_CLASS[tone],
        className,
      )}
    >
      {state || 'n/a'}
    </span>
  )
}
