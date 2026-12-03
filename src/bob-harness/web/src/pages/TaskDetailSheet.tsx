import { type FormEvent, useCallback, useEffect, useRef, useState } from 'react'
import { DetailField, SheetSection } from '@/components/DetailField'
import { StateBadge } from '@/components/StateBadge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import { apiGet, apiPost } from '@/lib/api'
import { formatBytes, na } from '@/lib/format'
import { useLastNonNull } from '@/lib/useLastNonNull'
import type { AnswerResult, TaskDetail, TaskEvent } from './tasks'

const NA = 'n/a'

function eventSummary(event: TaskEvent): string {
  const data = event.data
  if (data && typeof data === 'object' && !Array.isArray(data)) {
    const record = data as Record<string, unknown>
    if ('old' in record || 'new' in record) return `${String(record.old ?? '?')} → ${String(record.new ?? '?')}`
    return Object.entries(record)
      .map(([key, value]) => `${key}=${typeof value === 'object' ? JSON.stringify(value) : String(value)}`)
      .join(' ')
  }
  return data === null || data === undefined ? '' : String(data)
}

function timeOf(ts: string | null | undefined): string {
  const parsed = ts ? Date.parse(ts) : Number.NaN
  return Number.isNaN(parsed) ? NA : new Date(parsed).toISOString().slice(11, 19)
}

interface AnswerStatus {
  ok: boolean
  text: string
}

function StatusLine({ status }: { status: AnswerStatus }) {
  return (
    <p
      data-testid="answer-status"
      data-ok={String(status.ok)}
      role="status"
      className={
        status.ok
          ? 'font-mono text-xs text-emerald-700 dark:text-emerald-400'
          : 'font-mono text-xs text-red-700 dark:text-red-400'
      }
    >
      {status.ok ? status.text : `[error] ${status.text}`}
    </p>
  )
}

function AnswerForm({
  taskId,
  onAnswered,
  setStatus,
}: {
  taskId: string
  onAnswered(): void
  setStatus(status: AnswerStatus | null): void
}) {
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!text.trim() || busy) return
    setBusy(true)
    setStatus(null)
    try {
      const result = await apiPost<AnswerResult>(`/api/tasks/answer/${encodeURIComponent(taskId)}`, { text })
      setStatus({ ok: true, text: `answer sent (state ${result?.state ?? NA})` })
      setText('')
      onAnswered()
    } catch (err) {
      setStatus({ ok: false, text: err instanceof Error ? err.message : String(err) })
    } finally {
      setBusy(false)
    }
  }

  return (
    <SheetSection title="Answer">
      <p className="text-xs text-muted-foreground">
        This task is waiting for input. Your answer resumes it.
      </p>
      <form onSubmit={submit} className="flex gap-2">
        <Input
          data-testid="answer-input"
          aria-label="Answer"
          value={text}
          onChange={(event) => setText(event.target.value)}
          placeholder="Type the answer…"
          className="font-mono text-xs"
        />
        <Button data-testid="answer-submit" type="submit" size="sm" disabled={busy || !text.trim()}>
          Send
        </Button>
      </form>
    </SheetSection>
  )
}

/** Right-side detail sheet for one task (`GET /api/task/{id}`); a
 * WAITING_INPUT task gets an answer form. */
export function TaskDetailSheet({
  taskId,
  refreshKey,
  onClose,
  onAnswered,
}: {
  taskId: string | null
  /** A new value reloads the open task (the list poll passes its data). */
  refreshKey?: unknown
  onClose(): void
  onAnswered(): void
}) {
  // Only the CURRENT id may write state: a slower answer for a previously
  // opened task (or its post-answer reload) is dropped.
  const currentId = useRef<string | null>(taskId)
  currentId.current = taskId
  const title = useLastNonNull(taskId)
  const [detail, setDetail] = useState<TaskDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [status, setStatus] = useState<AnswerStatus | null>(null)

  const load = useCallback(async (id: string) => {
    try {
      const value = await apiGet<TaskDetail>(`/api/task/${encodeURIComponent(id)}`)
      if (currentId.current !== id) return
      setDetail(value)
      setError(null)
    } catch (err) {
      if (currentId.current !== id) return
      setError(err instanceof Error ? err.message : String(err))
    }
  }, [])

  useEffect(() => {
    setDetail(null)
    setError(null)
    setStatus(null)
    if (taskId) void load(taskId)
  }, [taskId, load])

  const firstKey = useRef(true)
  useEffect(() => {
    if (firstKey.current) {
      firstKey.current = false
      return
    }
    if (currentId.current) void load(currentId.current)
  }, [refreshKey, load])

  const shown = detail && detail.task_id === taskId ? detail : null
  const task = shown?.task

  return (
    <Sheet open={taskId !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent data-testid="task-sheet" className="w-full gap-0 sm:max-w-xl">
        <SheetHeader className="border-b">
          <SheetTitle className="flex items-center gap-2 font-mono text-sm">
            {title}
            {shown && <StateBadge state={shown.state} />}
          </SheetTitle>
          <SheetDescription className="text-xs">Task detail</SheetDescription>
        </SheetHeader>
        <div className="flex-1 space-y-5 overflow-auto p-4">
          {error && (
            <p role="alert" className="font-mono text-xs text-red-700 dark:text-red-400">
              [error] {error}
            </p>
          )}
          {!shown && !error && <p className="text-xs text-muted-foreground">loading…</p>}
          {shown && task && (
            <>
              <SheetSection title="Description">
                <p className="text-sm whitespace-pre-wrap">{task.description ?? NA}</p>
              </SheetSection>
              <SheetSection title="Details">
                <dl>
                  <DetailField label="Origin" testId="task-field-origin">
                    <span className="font-mono">{task.origin ?? NA}</span>
                  </DetailField>
                  <DetailField label="Parent" testId="task-field-parent">
                    <span className="font-mono">{task.parent ?? NA}</span>
                  </DetailField>
                  <DetailField label="Depth" testId="task-field-depth">
                    <span className="font-mono">{task.depth ?? NA}</span>
                  </DetailField>
                  <DetailField label="Depends on" testId="task-field-depends_on">
                    <span className="font-mono">
                      {task.depends_on.length ? task.depends_on.join(', ') : 'none'}
                    </span>
                  </DetailField>
                  <DetailField label="One-way" testId="task-field-oneway">
                    <span className="font-mono">{task.oneway ? 'yes' : 'no'}</span>
                  </DetailField>
                  <DetailField label="Result" testId="task-field-result">
                    <span className="font-mono">
                      {shown.result_md ? `result.md · ${na(shown.result_md_bytes, formatBytes)}` : 'none'}
                    </span>
                  </DetailField>
                </dl>
              </SheetSection>
              {shown.state === 'WAITING_INPUT' && taskId && (
                <AnswerForm
                  taskId={taskId}
                  setStatus={setStatus}
                  onAnswered={() => {
                    void load(taskId)
                    onAnswered()
                  }}
                />
              )}
              {status && <StatusLine status={status} />}
              <SheetSection title={`Events (${shown.events.length})`}>
                {shown.events.length === 0 ? (
                  <p className="text-xs text-muted-foreground">no events</p>
                ) : (
                  <ol data-testid="task-events" className="space-y-0.5 font-mono text-[11px] leading-relaxed">
                    {shown.events.map((event, index) => (
                      <li key={index} className="flex gap-2">
                        <span className="shrink-0 text-muted-foreground">{timeOf(event.ts)}</span>
                        <span className="shrink-0 font-medium">{event.kind}</span>
                        <span className="min-w-0 truncate text-muted-foreground">{eventSummary(event)}</span>
                      </li>
                    ))}
                  </ol>
                )}
              </SheetSection>
            </>
          )}
        </div>
      </SheetContent>
    </Sheet>
  )
}
