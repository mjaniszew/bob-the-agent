import { useMemo, useState } from 'react'
import { StateBadge } from '@/components/StateBadge'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { apiGet } from '@/lib/api'
import { na, relativeTime } from '@/lib/format'
import { usePolling } from '@/lib/usePolling'
import { TaskDetailSheet } from './TaskDetailSheet'
import type { TaskRow } from './tasks'

const fetchTasks = () => apiGet<TaskRow[]>('/api/tasks')
const ALL = '__all__'

/** Tasks page (task 28 D10): table polled every 5 s, a state filter, a row
 * click opens the detail sheet (answer form for WAITING_INPUT). */
export function TasksPage({ now }: { now?: number } = {}) {
  const { data, error, loading, refresh } = usePolling(fetchTasks, 5000)
  const [filter, setFilter] = useState(ALL)
  const [selected, setSelected] = useState<string | null>(null)
  const rows = useMemo(() => data ?? [], [data])
  // The active filter always stays an option, even once no row has it.
  const states = useMemo(
    () =>
      [...new Set([...rows.map((row) => row.state ?? 'n/a'), ...(filter === ALL ? [] : [filter])])].sort(),
    [rows, filter],
  )
  const shown = filter === ALL ? rows : rows.filter((row) => (row.state ?? 'n/a') === filter)

  return (
    <div data-testid="tasks-page" className="space-y-3 p-5">
      <div className="flex items-center justify-between gap-3">
        <p data-testid="tasks-count" className="font-mono text-xs text-muted-foreground">
          {filter === ALL ? `${rows.length} tasks` : `${shown.length} / ${rows.length} tasks`}
        </p>
        <Select value={filter} onValueChange={setFilter}>
          <SelectTrigger data-testid="task-filter" size="sm" aria-label="Filter by state" className="min-w-40 font-mono text-xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>all states</SelectItem>
            {states.map((state) => (
              <SelectItem key={state} value={state} className="font-mono text-xs">
                {state}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {error && (
        <p data-testid="tasks-error" role="alert" className="rounded-md border border-red-600/30 bg-red-500/5 px-3 py-2 font-mono text-xs text-red-700 dark:text-red-400">
          [error] {error.message}
        </p>
      )}

      <div className="rounded-md border">
        <Table className="text-xs">
          <TableHeader>
            <TableRow className="font-mono tracking-wider uppercase [&>th]:h-8 [&>th]:text-[11px] [&>th]:text-muted-foreground">
              <TableHead>Id</TableHead>
              <TableHead>State</TableHead>
              <TableHead className="w-full">Title</TableHead>
              <TableHead>Depth / parent</TableHead>
              <TableHead>Updated</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {loading && !data &&
              [0, 1, 2].map((i) => (
                <TableRow key={i}>
                  <TableCell colSpan={5}>
                    <Skeleton className="h-4 w-full" />
                  </TableCell>
                </TableRow>
              ))}
            {data && rows.length === 0 && (
              <TableRow>
                <TableCell colSpan={5} className="py-8 text-center text-muted-foreground">
                  no tasks yet
                </TableCell>
              </TableRow>
            )}
            {data && rows.length > 0 && shown.length === 0 && (
              <TableRow>
                <TableCell colSpan={5} className="py-8 text-center text-muted-foreground">
                  no tasks in state {filter}
                </TableCell>
              </TableRow>
            )}
            {shown.map((row) => (
              <TableRow
                key={row.id}
                data-testid="task-row"
                aria-label={`Open task ${row.id}`}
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
                <TableCell>
                  <StateBadge state={row.state} />
                </TableCell>
                <TableCell className="max-w-0 truncate" title={row.title}>
                  {row.title || 'n/a'}
                </TableCell>
                <TableCell className="font-mono text-muted-foreground">
                  {row.depth ?? 'n/a'}
                  {row.parent ? ` · ${row.parent}` : ''}
                </TableCell>
                <TableCell className="font-mono text-muted-foreground">
                  {na(row.updated, (value) => relativeTime(value, now))}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>

      <TaskDetailSheet
        taskId={selected}
        refreshKey={data}
        onClose={() => setSelected(null)}
        onAnswered={() => void refresh()}
      />
    </div>
  )
}
