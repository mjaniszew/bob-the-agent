import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { mockFetch } from '@/test/fetchMock'
import { JobsPage } from './JobsPage'
import type { JobDetail, JobRow } from './jobs'

const NOW = Date.parse('2026-12-03T12:00:00Z')

const JOBS: JobRow[] = [
  { id: 'daily-report', kind: 'spawn_agent', created_ts: '2026-12-01T12:00:00+00:00', schedule: { type: 'cron' } },
  { id: 'AAAAAAAA', kind: 'drop_task', created_ts: '2026-12-03T09:00:00+00:00', schedule: { type: 'interval' } },
  { id: 'BBBBBBBB', kind: 'run_script', created_ts: null, schedule: { type: 'at' } },
]

const CRON: JobDetail = {
  id: 'daily-report',
  kind: 'spawn_agent',
  created_ts: '2026-12-01T12:00:00+00:00',
  schedule: { type: 'cron', expr: '0 0 9 * * *' },
  next_run: '2026-12-03T15:00:00+00:00',
  payload: { agent: 'hermes', prompt: 'write the daily report' },
  runs: [
    { ts: '2026-12-01T09:00:00+00:00', outcome: 'fired' },
    { ts: '2026-12-02T09:00:00+00:00', outcome: 'error' },
  ],
}
const INTERVAL: JobDetail = {
  id: 'AAAAAAAA',
  kind: 'drop_task',
  created_ts: '2026-12-03T09:00:00+00:00',
  schedule: { type: 'interval', seconds: 3600 },
  next_run: null,
  payload: { description: 'hourly tick' },
  runs: [],
}
const SCRIPT: JobDetail = {
  id: 'BBBBBBBB',
  kind: 'run_script',
  created_ts: null,
  schedule: { type: 'at', at: '2026-12-24T18:00:00+00:00' },
  next_run: '2026-12-24T18:00:00+00:00',
  payload: { script: 'backup.sh', args: 2, timeout_s: 600 },
  runs: [],
}

function routes(extra: Record<string, unknown> = {}) {
  return mockFetch({
    '/api/schedule': { jobs: JOBS },
    '/api/schedule/daily-report': CRON,
    '/api/schedule/AAAAAAAA': INTERVAL,
    '/api/schedule/BBBBBBBB': SCRIPT,
    ...extra,
  })
}

const rows = () => screen.getAllByTestId('job-row')
const rowFor = (id: string) => rows().find((row) => row.textContent?.includes(id))!

async function openSheet(id: string) {
  const user = userEvent.setup()
  render(<JobsPage now={NOW} />)
  await waitFor(() => expect(rows()).toHaveLength(3))
  await user.click(rowFor(id))
  const sheet = await screen.findByTestId('job-sheet')
  await within(sheet).findByTestId('job-field-schedule')
  return sheet
}

describe('JobsPage', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('renders rows: id, kind, schedule type, created relative', async () => {
    routes()
    render(<JobsPage now={NOW} />)
    expect(screen.getByTestId('jobs-page')).toBeInTheDocument()
    await waitFor(() => expect(rows()).toHaveLength(3))
    const daily = rowFor('daily-report')
    expect(within(daily).getByText('daily-report')).toHaveClass('font-mono')
    expect(daily).toHaveTextContent('spawn_agent')
    expect(daily).toHaveTextContent('cron')
    expect(daily).toHaveTextContent('2d ago')
    expect(rowFor('AAAAAAAA')).toHaveTextContent('3h ago')
    expect(rowFor('BBBBBBBB')).toHaveTextContent('n/a')
    expect(screen.getByTestId('jobs-count')).toHaveTextContent('3 jobs')
  })

  it('503 shows "scheduler not running"', async () => {
    mockFetch({ '/api/schedule': () => ({ status: 503, body: { detail: 'scheduler not wired' } }) })
    render(<JobsPage now={NOW} />)
    expect(await screen.findByTestId('jobs-unavailable')).toHaveTextContent('scheduler not running')
    expect(screen.queryByTestId('jobs-error')).toBeNull()
  })

  it('other errors show the error detail', async () => {
    mockFetch({ '/api/schedule': () => ({ status: 500, body: { detail: 'kaput' } }) })
    render(<JobsPage now={NOW} />)
    expect(await screen.findByTestId('jobs-error')).toHaveTextContent('kaput')
  })

  it('empty list shows "no recurring jobs scheduled"', async () => {
    mockFetch({ '/api/schedule': { jobs: [] } })
    render(<JobsPage now={NOW} />)
    expect(await screen.findByText('no recurring jobs scheduled')).toBeInTheDocument()
  })

  it('cron detail: expression verbatim, next run absolute + relative, payload, runs', async () => {
    routes()
    const sheet = await openSheet('daily-report')
    const schedule = within(sheet).getByTestId('job-field-schedule')
    expect(schedule).toHaveTextContent('0 0 9 * * *')
    expect(schedule).toHaveTextContent('cron')
    const next = within(sheet).getByTestId('job-field-next_run')
    expect(next).toHaveTextContent('2026-12-03 15:00:00 UTC')
    expect(next).toHaveTextContent('in 3h')
    const payload = within(sheet).getByTestId('job-payload')
    expect(payload).toHaveTextContent('hermes')
    expect(payload).toHaveTextContent('write the daily report')
    const runs = within(sheet).getByTestId('job-runs')
    const runRows = within(runs).getAllByRole('row').slice(1)
    expect(runRows).toHaveLength(2)
    // newest first
    expect(runRows[0]).toHaveTextContent('2026-12-02 09:00:00 UTC')
    expect(within(runRows[0]).getByTestId('state-badge').dataset.tone).toBe('error')
    expect(within(runRows[1]).getByTestId('state-badge').dataset.tone).toBe('ok')
  })

  it('interval detail: every N s, no runs yet, next run n/a', async () => {
    routes()
    const sheet = await openSheet('AAAAAAAA')
    expect(within(sheet).getByTestId('job-field-schedule')).toHaveTextContent('every 3600 s')
    expect(within(sheet).getByTestId('job-field-next_run')).toHaveTextContent('n/a')
    expect(within(sheet).getByTestId('job-payload')).toHaveTextContent('hourly tick')
    expect(sheet).toHaveTextContent('no runs yet')
    expect(sheet.textContent).not.toMatch(/NaN|undefined/)
  })

  it('run_script detail: script basename, arg count, timeout; at schedule', async () => {
    routes()
    const sheet = await openSheet('BBBBBBBB')
    expect(within(sheet).getByTestId('job-field-schedule')).toHaveTextContent('2026-12-24 18:00:00 UTC')
    const payload = within(sheet).getByTestId('job-payload')
    expect(payload).toHaveTextContent('backup.sh')
    expect(payload).toHaveTextContent('2')
    expect(payload).toHaveTextContent('600 s')
    expect(within(payload).getByText('Arg count')).toBeInTheDocument()
  })

  it('rows are labelled and open on Enter', async () => {
    routes()
    const user = userEvent.setup()
    render(<JobsPage now={NOW} />)
    await waitFor(() => expect(rows()).toHaveLength(3))
    screen.getByRole('row', { name: 'Open job daily-report' }).focus()
    await user.keyboard('{Enter}')
    const sheet = await screen.findByTestId('job-sheet')
    await within(sheet).findByTestId('job-field-schedule')
  })

  it('polls /api/schedule every 10 s', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const fetchMock = routes()
    render(<JobsPage now={NOW} />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    const count = () => fetchMock.mock.calls.filter(([url]) => url === '/api/schedule').length
    expect(count()).toBe(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(count()).toBe(2)
  })
})
