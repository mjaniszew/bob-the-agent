import { useEffect, useState } from 'react'
import { DetailField, SheetSection } from '@/components/DetailField'
import { StateBadge } from '@/components/StateBadge'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { apiGet } from '@/lib/api'
import { formatTimestamp, untilTime } from '@/lib/format'
import { useLastNonNull } from '@/lib/useLastNonNull'
import type { JobDetail } from './jobs'

const NA = 'n/a'
const text = (value: unknown) =>
  value === null || value === undefined || value === '' ? NA : String(value)

function Schedule({ schedule }: { schedule: JobDetail['schedule'] }) {
  if (schedule.type === 'cron') {
    return (
      <span>
        <code className="rounded-sm bg-muted px-1.5 py-0.5 font-mono">{text(schedule.expr)}</code>
        <span className="mt-1 block text-[11px] text-muted-foreground">cron · sec min hour day month weekday</span>
      </span>
    )
  }
  if (schedule.type === 'interval') {
    return (
      <span className="font-mono">
        {typeof schedule.seconds === 'number' ? `every ${schedule.seconds} s` : NA}
        <span className="ml-2 text-muted-foreground">interval</span>
      </span>
    )
  }
  if (schedule.type === 'at') {
    return (
      <span className="font-mono">
        {formatTimestamp(schedule.at)}
        <span className="ml-2 text-muted-foreground">once</span>
      </span>
    )
  }
  return <span className="font-mono">{text(schedule.type)}</span>
}

function Payload({ kind, payload }: { kind: string; payload: Record<string, unknown> }) {
  const rows: Array<[string, string]> =
    kind === 'spawn_agent'
      ? [
          ['Agent', text(payload.agent)],
          ['Prompt', text(payload.prompt)],
        ]
      : kind === 'drop_task'
        ? [['Description', text(payload.description)]]
        : kind === 'run_script'
          ? [
              ['Script', text(payload.script)],
              ['Arg count', text(payload.args)],
              ['Timeout', typeof payload.timeout_s === 'number' ? `${payload.timeout_s} s` : NA],
            ]
          : []
  return (
    <dl data-testid="job-payload">
      {rows.length === 0 && <p className="text-xs text-muted-foreground">no payload summary</p>}
      {rows.map(([label, value]) => (
        <DetailField key={label} label={label}>
          <span className="font-mono whitespace-pre-wrap">{value}</span>
        </DetailField>
      ))}
    </dl>
  )
}

/** Right-side detail sheet for one scheduled job (`GET /api/schedule/{id}`). */
export function JobDetailSheet({
  jobId,
  onClose,
  now,
}: {
  jobId: string | null
  onClose(): void
  now?: number
}) {
  const title = useLastNonNull(jobId)
  const [detail, setDetail] = useState<JobDetail | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let alive = true
    setDetail(null)
    setError(null)
    if (jobId) {
      apiGet<JobDetail>(`/api/schedule/${encodeURIComponent(jobId)}`).then(
        (value) => alive && setDetail(value),
        (err: unknown) => alive && setError(err instanceof Error ? err.message : String(err)),
      )
    }
    return () => {
      alive = false
    }
  }, [jobId])

  const shown = detail && detail.id === jobId ? detail : null
  const runs = shown ? [...shown.runs].reverse() : []

  return (
    <Sheet open={jobId !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent data-testid="job-sheet" className="w-full gap-0 sm:max-w-xl">
        <SheetHeader className="border-b">
          <SheetTitle className="font-mono text-sm">{title}</SheetTitle>
          <SheetDescription className="text-xs">
            Scheduled job{shown ? ` · ${shown.kind}` : ''}
          </SheetDescription>
        </SheetHeader>
        <div className="flex-1 space-y-5 overflow-auto p-4">
          {error && (
            <p role="alert" className="font-mono text-xs text-red-700 dark:text-red-400">
              [error] {error}
            </p>
          )}
          {!shown && !error && <p className="text-xs text-muted-foreground">loading…</p>}
          {shown && (
            <>
              <SheetSection title="Schedule">
                <dl>
                  <DetailField label="Schedule" testId="job-field-schedule">
                    <Schedule schedule={shown.schedule} />
                  </DetailField>
                  <DetailField label="Next run" testId="job-field-next_run">
                    {shown.next_run ? (
                      <span className="font-mono">
                        {formatTimestamp(shown.next_run)}
                        <span className="ml-2 text-muted-foreground">{untilTime(shown.next_run, now)}</span>
                      </span>
                    ) : (
                      <span className="font-mono">{NA}</span>
                    )}
                  </DetailField>
                  <DetailField label="Kind" testId="job-field-kind">
                    <span className="font-mono">{shown.kind}</span>
                  </DetailField>
                  <DetailField label="Created" testId="job-field-created">
                    <span className="font-mono">{formatTimestamp(shown.created_ts)}</span>
                  </DetailField>
                </dl>
              </SheetSection>
              <SheetSection title="Payload">
                <Payload kind={shown.kind} payload={shown.payload ?? {}} />
              </SheetSection>
              <SheetSection title={`Last runs (${shown.runs.length})`}>
                {runs.length === 0 ? (
                  <p className="text-xs text-muted-foreground">no runs yet</p>
                ) : (
                  <Table data-testid="job-runs" className="text-xs">
                    <TableHeader>
                      <TableRow className="font-mono tracking-wider uppercase [&>th]:h-7 [&>th]:text-[11px] [&>th]:text-muted-foreground">
                        <TableHead>Time</TableHead>
                        <TableHead>Outcome</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {runs.map((run, index) => (
                        <TableRow key={index}>
                          <TableCell className="font-mono">{formatTimestamp(run.ts)}</TableCell>
                          <TableCell>
                            <StateBadge state={run.outcome} />
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                )}
              </SheetSection>
            </>
          )}
        </div>
      </SheetContent>
    </Sheet>
  )
}
