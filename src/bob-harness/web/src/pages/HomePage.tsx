import { RefreshCw } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'react-router'
import { DashCard } from '@/components/DashCard'
import { StateBadge } from '@/components/StateBadge'
import { Button } from '@/components/ui/button'
import { Progress } from '@/components/ui/progress'
import { Skeleton } from '@/components/ui/skeleton'
import { apiGet } from '@/lib/api'
import { formatBytes, formatDuration, percent } from '@/lib/format'
import type { Overview, SystemInfo } from '@/lib/overview'
import { usePolling } from '@/lib/usePolling'

const fetchOverview = () => apiGet<Overview>('/api/overview')

const NA = 'n/a'
const isNum = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value)
const bytes = (value: number | null | undefined) => (isNum(value) ? formatBytes(value) : NA)

function Stat({
  id,
  label,
  value,
  children,
}: {
  id: string
  label: string
  value: ReactNode
  children?: ReactNode
}) {
  return (
    <section data-testid={`stat-${id}`} className="rounded-md border bg-card px-4 py-3">
      <h2 className="font-mono text-[11px] font-medium tracking-widest text-muted-foreground uppercase">
        {label}
      </h2>
      <p data-testid="stat-value" className="mt-1 font-mono text-2xl font-semibold tabular-nums">
        {value}
      </p>
      <div className="mt-1 flex min-h-5 flex-wrap items-center gap-1 text-xs text-muted-foreground">
        {children}
      </div>
    </section>
  )
}

function Meter({
  id,
  label,
  used,
  total,
}: {
  id: string
  label: string
  used: number | null | undefined
  total: number | null | undefined
}) {
  const pct = isNum(used) && isNum(total) ? percent(used, total) : null
  const known = isNum(used) || isNum(total)
  return (
    <div data-testid={`sys-${id}`} className="space-y-1">
      <div className="flex items-baseline justify-between text-xs">
        <span className="font-mono tracking-wider text-muted-foreground uppercase">{label}</span>
        <span className="font-mono tabular-nums">
          {known ? `${bytes(used)} / ${bytes(total)}` : NA}
          <span className="ml-2 text-muted-foreground">{pct === null ? NA : `${pct}%`}</span>
        </span>
      </div>
      {pct !== null && <Progress value={Math.min(100, pct)} aria-label={`${label} usage`} />}
    </div>
  )
}

function Row({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return (
    <div data-testid={`sys-${id}`} className="flex items-baseline justify-between text-xs">
      <span className="font-mono tracking-wider text-muted-foreground uppercase">{label}</span>
      <span className="font-mono tabular-nums">{children}</span>
    </div>
  )
}

function SystemCard({ system, uptime }: { system: Partial<SystemInfo>; uptime: number }) {
  const load = Array.isArray(system.load) && system.load.every(isNum) ? system.load : null
  const cpus = isNum(system.cpus) ? system.cpus : null
  return (
    <DashCard title="System" data-testid="system-card">
      <div className="space-y-3">
        <Meter id="memory" label="Memory" used={system.memory?.used} total={system.memory?.limit} />
        <Meter id="disk" label="Disk" used={system.disk?.used} total={system.disk?.total} />
        <Row id="load" label="Load">
          {load ? load.map((n) => n.toFixed(2)).join(' ') : NA}
          <span className="ml-2 text-muted-foreground">{cpus === null ? `${NA} CPUs` : `${cpus} CPUs`}</span>
        </Row>
        <Row id="rss" label="Process RSS">
          {bytes(system.process_rss)}
        </Row>
        <Row id="uptime" label="Uptime">
          {formatDuration(uptime)}
        </Row>
      </div>
    </DashCard>
  )
}

function Dashboard({ data }: { data: Overview }) {
  const taskStates = Object.entries(data.tasks.by_state)
  return (
    <>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat id="sessions" label="Sessions" value={data.sessions.total}>
          <span className="font-mono">{data.sessions.active} active</span>
        </Stat>
        <Stat id="tasks" label="Tasks" value={data.tasks.total}>
          {taskStates.length === 0 && <span>no tasks yet</span>}
          {taskStates.map(([state, count]) => (
            <span key={state} className="inline-flex items-center gap-1">
              <StateBadge state={state} />
              <span className="font-mono">{count}</span>
            </span>
          ))}
        </Stat>
        <Stat id="jobs" label="Jobs" value={data.jobs ? data.jobs.total : NA}>
          {data.jobs ? (
            <span className="font-mono">
              {Object.entries(data.jobs.by_kind)
                .map(([kind, count]) => `${kind} ${count}`)
                .join(' · ') || 'no jobs'}
            </span>
          ) : (
            <span>scheduler not running</span>
          )}
        </Stat>
        <Stat id="skills" label="Skills" value={data.skills.count}>
          <span>loaded</span>
        </Stat>
      </div>

      <div className="grid gap-3 lg:grid-cols-3">
        <SystemCard system={data.system ?? {}} uptime={data.uptime_s} />

        <DashCard
          title="Skills loaded"
          data-testid="skills-card"
          action={
            <Link
              to="/skills"
              data-testid="skills-view-all"
              className="font-mono text-[11px] text-muted-foreground hover:text-foreground hover:underline"
            >
              view all →
            </Link>
          }
        >
          {data.skills.names.length === 0 ? (
            <p className="text-xs text-muted-foreground">no skills yet</p>
          ) : (
            <ul className="space-y-1 font-mono text-xs">
              {data.skills.names.map((name, index) => (
                <li key={`${index}-${name}`} className="truncate">
                  <span className="text-muted-foreground">▸ </span>
                  {name}
                </li>
              ))}
              {data.skills.count > data.skills.names.length && (
                <li className="text-muted-foreground">
                  +{data.skills.count - data.skills.names.length} more
                </li>
              )}
            </ul>
          )}
        </DashCard>

        <div className="flex flex-col gap-3">
          <DashCard title="Agents" data-testid="agents-card">
            <ul className="space-y-2 text-xs">
              {data.agents.length === 0 && <li className="text-muted-foreground">no agents</li>}
              {data.agents.map((agent) => (
                <li key={agent.name} className="flex items-baseline justify-between gap-2">
                  <span className="font-mono font-medium">{agent.name}</span>
                  <span className="truncate font-mono text-muted-foreground">
                    {agent.enabled === false
                      ? 'disabled'
                      : [agent.default_model ?? 'default model', agent.default_profile ?? agent.default_agent]
                          .filter(Boolean)
                          .join(' · ')}
                  </span>
                </li>
              ))}
            </ul>
          </DashCard>
          <DashCard title="Router" data-testid="router-card">
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
              <dt className="font-mono tracking-wider text-muted-foreground uppercase">Calls today</dt>
              <dd className="text-right font-mono tabular-nums">{data.router.calls_today}</dd>
              <dt className="font-mono tracking-wider text-muted-foreground uppercase">Fallback today</dt>
              <dd className="text-right font-mono tabular-nums">{data.router.fallback_today}</dd>
              <dt className="font-mono tracking-wider text-muted-foreground uppercase">Model</dt>
              <dd className="truncate text-right font-mono">{data.router.model || NA}</dd>
            </dl>
          </DashCard>
        </div>
      </div>
    </>
  )
}

function Loading() {
  return (
    <>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {[0, 1, 2, 3].map((i) => (
          <Skeleton key={i} data-testid="home-skeleton" className="h-[88px] rounded-md" />
        ))}
      </div>
      <div className="grid gap-3 lg:grid-cols-3">
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} data-testid="home-skeleton" className="h-48 rounded-md" />
        ))}
      </div>
    </>
  )
}

/** Home dashboard (task 28): counts, system usage, skills, agents, router —
 * `GET /api/overview` polled every 10 s. */
export function HomePage() {
  const { data, error, refresh } = usePolling(fetchOverview, 10_000)
  return (
    <div data-testid="home-page" className="space-y-3 p-5">
      {error && !data && (
        <div
          data-testid="home-error"
          role="alert"
          className="flex items-center justify-between rounded-md border border-red-600/30 bg-red-500/5 px-4 py-3 text-sm"
        >
          <span>
            <span className="font-mono text-red-700 dark:text-red-400">[error]</span> could not load
            the overview: {error.message}
          </span>
          <Button variant="outline" size="sm" onClick={() => void refresh()}>
            <RefreshCw /> Retry
          </Button>
        </div>
      )}
      {error && data && (
        <p data-testid="home-stale" role="status" className="font-mono text-[11px] text-amber-700 dark:text-amber-400">
          stale — last refresh failed ({error.message})
        </p>
      )}
      {data ? <Dashboard data={data} /> : !error && <Loading />}
    </div>
  )
}
