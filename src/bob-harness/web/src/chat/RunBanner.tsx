import { Square } from 'lucide-react'
import { useEffect, useState } from 'react'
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
import { formatDuration } from '@/lib/format'
import type { RunSnapshot } from './chatReducer'

export interface RunBannerProps {
  run: RunSnapshot | null
  /** `clock()` value when `run` was received. */
  receivedAt: number
  onStop(): void
  /** Monotonic ms clock (default `performance.now`; tests). */
  clock?: () => number
}

const defaultClock = () => performance.now()

/** `agent running: <agent> (pipeline <p>)`; a task-loop/scheduler run has no details. */
function agentText(run: RunSnapshot): string {
  if (run.owned === false) return 'agent running (task loop/scheduler)'
  let what = `agent running: ${run.agent ?? 'routing…'}`
  if (run.agent && run.pipeline) what += ` (pipeline ${run.pipeline})`
  return what
}

/**
 * The pinned session's live agent run (fix-blocked-sessions R12): the
 * elapsed time is the snapshot's `elapsed_s` plus the local monotonic time
 * since it arrived, re-rendered every second. Stop (confirmed) interrupts the
 * run. A run owned by the task loop/scheduler is read-only (no Stop, no
 * elapsed time — its start is unknown); so is any snapshot without
 * `elapsed_s`.
 */
export function RunBanner({ run, receivedAt, onStop, clock = defaultClock }: RunBannerProps) {
  const [now, setNow] = useState(clock)
  const [confirming, setConfirming] = useState(false)
  // A new snapshot re-reads the clock at once (no stale `now` until the tick).
  const [seenAt, setSeenAt] = useState(receivedAt)
  if (seenAt !== receivedAt) {
    setSeenAt(receivedAt)
    setNow(clock())
  }
  const live = run !== null
  useEffect(() => {
    if (!live) return
    const timer = setInterval(() => setNow(clock()), 1000)
    return () => clearInterval(timer)
  }, [live, clock])

  if (!run) return null
  const owned = run.owned !== false
  const elapsed =
    owned && run.elapsed_s !== null ? run.elapsed_s + Math.max(0, now - receivedAt) / 1000 : null
  return (
    <div
      data-testid="run-banner"
      className="flex items-center gap-3 rounded-sm border border-status-warn/60 px-3 py-1.5 text-xs text-foreground/90"
    >
      <span aria-hidden className="animate-pulse text-status-warn">
        ●
      </span>
      {/* Announced: agent + last status; the ticking elapsed time is not live. */}
      <span data-testid="run-banner-text" role="status" className="min-w-0 flex-1 truncate">
        {agentText(run)}
        {elapsed !== null && (
          <>
            {' · '}
            <span data-testid="run-elapsed" aria-live="off">
              {formatDuration(elapsed)}
            </span>
          </>
        )}
        {owned && run.last_status ? ` · last: ${run.last_status}` : ''}
      </span>
      {owned && (
        <button
          type="button"
          data-testid="run-stop"
          className="inline-flex shrink-0 items-center gap-1.5 rounded-sm border border-status-error/70 px-2 py-0.5 text-status-error hover:bg-accent"
          onClick={() => setConfirming(true)}
        >
          <Square className="size-3" />
          Stop
        </button>
      )}
      <AlertDialog open={confirming} onOpenChange={setConfirming}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Stop the running agent?</AlertDialogTitle>
            <AlertDialogDescription>
              The agent's process is interrupted and messages queued for this session are dropped.
              The session stays and accepts your next message.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel data-testid="stop-cancel">Cancel</AlertDialogCancel>
            <AlertDialogAction
              data-testid="stop-confirm"
              onClick={() => {
                setConfirming(false)
                onStop()
              }}
            >
              Stop
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}
