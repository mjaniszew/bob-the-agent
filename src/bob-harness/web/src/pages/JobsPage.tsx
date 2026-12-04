import { useState } from 'react'
import { Skeleton } from '@/components/ui/skeleton'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { ApiError, apiGet } from '@/lib/api'
import { na, relativeTime } from '@/lib/format'
import { usePolling } from '@/lib/usePolling'
import { JobDetailSheet } from './JobDetailSheet'
import type { JobRow } from './jobs'

const fetchJobs = () => apiGet<{ jobs: JobRow[] }>('/api/schedule').then((body) => body.jobs ?? [])

/** Jobs page (task 28 D10): the scheduler's jobs (polled every 10 s); a row
 * opens the detail sheet. Create/delete stay out of scope. */
export function JobsPage({ now }: { now?: number } = {}) {
  const { data, error, loading } = usePolling(fetchJobs, 10_000)
  const [selected, setSelected] = useState<string | null>(null)
  const unavailable = error instanceof ApiError && error.status === 503
  const rows = data ?? []

  return (
    <div data-testid="jobs-page" className="space-y-3 p-5">
      <p data-testid="jobs-count" className="font-mono text-xs text-muted-foreground">
        {data ? `${rows.length} jobs` : ' '}
      </p>

      {unavailable && (
        <p data-testid="jobs-unavailable" role="status" className="rounded-md border border-amber-600/30 bg-amber-500/5 px-3 py-2 font-mono text-xs text-amber-700 dark:text-amber-400">
          scheduler not running — no jobs can be listed
        </p>
      )}
      {error && !unavailable && (
        <p data-testid="jobs-error" role="alert" className="rounded-md border border-red-600/30 bg-red-500/5 px-3 py-2 font-mono text-xs text-red-700 dark:text-red-400">
          [error] {error.message}
        </p>
      )}

      <div className="rounded-md border">
        <Table className="text-xs">
          <TableHeader>
            <TableRow className="font-mono tracking-wider uppercase [&>th]:h-8 [&>th]:text-[11px] [&>th]:text-muted-foreground">
              <TableHead className="w-full">Id</TableHead>
              <TableHead>Kind</TableHead>
              <TableHead>Schedule</TableHead>
              <TableHead>Created</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {loading && !data && !error &&
              [0, 1].map((i) => (
                <TableRow key={i}>
                  <TableCell colSpan={4}>
                    <Skeleton className="h-4 w-full" />
                  </TableCell>
                </TableRow>
              ))}
            {data && rows.length === 0 && (
              <TableRow>
                <TableCell colSpan={4} className="py-8 text-center text-muted-foreground">
                  no recurring jobs scheduled
                </TableCell>
              </TableRow>
            )}
            {rows.map((row) => (
              <TableRow
                key={row.id}
                data-testid="job-row"
                aria-label={`Open job ${row.id}`}
                tabIndex={0}
                className="cursor-pointer"
                onClick={() => setSelected(row.id)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault()
                    setSelected(row.id)
                  }
                }}
              >
                <TableCell className="font-mono">{row.id}</TableCell>
                <TableCell className="font-mono text-muted-foreground">{row.kind}</TableCell>
                <TableCell className="font-mono">{row.schedule?.type ?? 'n/a'}</TableCell>
                <TableCell className="font-mono whitespace-nowrap text-muted-foreground">
                  {na(row.created_ts, (value) => relativeTime(value, now))}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>

      <JobDetailSheet jobId={selected} onClose={() => setSelected(null)} now={now} />
    </div>
  )
}
