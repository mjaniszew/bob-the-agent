import { MessageSquarePlus, PanelRightClose, PanelRightOpen, RefreshCw } from 'lucide-react'
import { useMemo, useRef, useState } from 'react'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { relativeTime } from '@/lib/format'
import { useLocalStorageBool } from '@/lib/useLocalStorageBool'
import { cn } from '@/lib/utils'

/** `GET /api/sessions` row (meta only). */
export interface SessionRow {
  session_id: string
  state: string | null
  title: string | null
  created: string | null
  updated: string | null
  archived: boolean
  /** The session is mid-run (state routing/agent_running/relaying). */
  running?: boolean
  /** Its run is owned by the gateway (`/stop` works). */
  stoppable?: boolean
}

export interface SessionsPanelProps {
  rows: SessionRow[] | undefined
  error?: Error
  currentId: string | null
  onRefresh(): void
  onNewChat(): void
  onContinue(id: string): void
  /** Where focus goes after Continue (default: Radix returns it to the row). */
  onContinueFocus?(): void
  /** The chat is busy restoring/switching: Continue is disabled. */
  locked?: boolean
  /** Clock override (tests). */
  now?: number
}

const label = (row: SessionRow) => row.title || row.session_id
const time = (value: string | null) => (value ? Date.parse(value) || 0 : 0)

const ICON_BUTTON =
  'inline-flex size-7 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground'

/**
 * Right panel of the chat (task 28 D7): New chat, refresh, the session rows
 * (newest first). A row opens a "Continue session ‹title›?" dialog; collapse
 * hides everything except one expand icon (persisted in
 * `localStorage["bob.sessionsPanel"]`). Titles are rendered as text only.
 */
export function SessionsPanel({
  rows,
  error,
  currentId,
  onRefresh,
  onNewChat,
  onContinue,
  onContinueFocus,
  locked = false,
  now,
}: SessionsPanelProps) {
  const continued = useRef(false)
  const [open, setOpen] = useLocalStorageBool('bob.sessionsPanel', true)
  const [pending, setPending] = useState<SessionRow | null>(null)
  const sorted = useMemo(
    () => [...(rows ?? [])].sort((a, b) => time(b.updated) - time(a.updated)),
    [rows],
  )

  if (!open) {
    return (
      <aside
        data-testid="sessions-panel"
        data-state="collapsed"
        className="flex w-10 shrink-0 flex-col items-center border-l bg-sidebar pt-2"
      >
        <button
          type="button"
          data-testid="sessions-expand"
          aria-label="Show sessions"
          title="Show sessions"
          className={ICON_BUTTON}
          onClick={() => setOpen(true)}
        >
          <PanelRightOpen className="size-4" />
        </button>
      </aside>
    )
  }

  return (
    <aside
      data-testid="sessions-panel"
      data-state="expanded"
      className="flex w-72 shrink-0 flex-col border-l bg-sidebar font-mono text-xs"
    >
      <div className="flex items-center gap-1 px-3 pt-2 pb-1">
        <h2 className="flex-1 text-[11px] font-semibold tracking-widest text-muted-foreground uppercase">
          Sessions
        </h2>
        <button
          type="button"
          data-testid="sessions-refresh"
          aria-label="Refresh sessions"
          title="Refresh"
          className={ICON_BUTTON}
          onClick={onRefresh}
        >
          <RefreshCw className="size-3.5" />
        </button>
        <button
          type="button"
          data-testid="sessions-collapse"
          aria-label="Hide sessions"
          title="Hide sessions"
          className={ICON_BUTTON}
          onClick={() => setOpen(false)}
        >
          <PanelRightClose className="size-4" />
        </button>
      </div>
      <div className="px-3 pb-2">
        <button
          type="button"
          data-testid="sessions-new"
          className="flex w-full items-center justify-center gap-2 rounded-md border border-foreground/40 py-1.5 font-semibold hover:bg-accent"
          onClick={onNewChat}
        >
          <MessageSquarePlus className="size-3.5" />
          New chat
        </button>
      </div>
      {error && <p className="px-3 pb-1 text-status-error">sessions unavailable: {error.message}</p>}
      <ul className="min-h-0 flex-1 overflow-y-auto px-1 pb-2">
        {rows !== undefined && sorted.length === 0 && (
          <li className="px-2 py-1 text-muted-foreground">no sessions yet</li>
        )}
        {sorted.map((row) => {
          const current = row.session_id === currentId
          return (
            <li key={row.session_id}>
              <button
                type="button"
                data-testid="session-row"
                data-session-id={row.session_id}
                data-current={current ? 'true' : 'false'}
                aria-current={current ? 'true' : undefined}
                className={cn(
                  'w-full rounded-md px-2 py-1.5 text-left hover:bg-accent',
                  current && 'bg-accent text-foreground',
                )}
                onClick={() => setPending(row)}
              >
                <span className="flex items-center gap-2">
                  <span data-testid="session-title" className="min-w-0 flex-1 truncate text-foreground/90">
                    {label(row)}
                  </span>
                  {row.running && (
                    <span
                      data-testid="session-running"
                      className="inline-flex h-4 shrink-0 items-center gap-1 rounded-sm border border-status-warn/60 px-1 text-[10px] leading-none text-status-warn"
                    >
                      <span aria-hidden className="animate-pulse">
                        ●
                      </span>
                      running
                    </span>
                  )}
                </span>
                <span className="block truncate text-[11px] text-muted-foreground">
                  {relativeTime(row.updated, now)} · {row.state ?? 'unknown'}
                </span>
              </button>
            </li>
          )
        })}
      </ul>
      <AlertDialog open={pending !== null} onOpenChange={(next) => !next && setPending(null)}>
        <AlertDialogContent
          onCloseAutoFocus={(event) => {
            if (continued.current && onContinueFocus) {
              event.preventDefault()
              onContinueFocus()
            }
            continued.current = false
          }}
        >
          <AlertDialogHeader>
            <AlertDialogTitle className="break-all">
              Continue session ‹{pending ? label(pending) : ''}›?
            </AlertDialogTitle>
            <AlertDialogDescription>
              The chat shows this session's history and your next message continues it.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel data-testid="continue-cancel">Cancel</AlertDialogCancel>
            <AlertDialogAction
              data-testid="continue-confirm"
              disabled={locked}
              onClick={() => {
                if (locked) return
                continued.current = true
                if (pending) onContinue(pending.session_id)
                setPending(null)
              }}
            >
              Continue
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </aside>
  )
}
