import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Overview } from '@/lib/overview'
import { OverviewProvider } from '@/lib/OverviewContext'
import { mockFetch, OVERVIEW } from '@/test/fetchMock'
import { HomePage } from './HomePage'

const GB = 1024 ** 3

const FULL: Overview = {
  ...OVERVIEW,
  uptime_s: 3 * 3600 + 12 * 60 + 5,
  sessions: { total: 5, by_state: { idle: 4, agent_running: 1 }, active: 1 },
  tasks: { total: 3, by_state: { DONE: 1, FAILED: 1, WAITING_INPUT: 1 } },
  jobs: { total: 2, by_kind: { drop_task: 1, spawn_agent: 1 } },
  skills: { count: 3, names: ['Web search', 'PDF extract', 'S3 upload'] },
  agents: [
    { name: 'hermes', enabled: true, default_model: 'glm-5', default_profile: 'simple', profiles: ['simple'] },
    { name: 'opencode', enabled: false, default_model: null },
  ],
  router: { calls_today: 7, fallback_today: 2, model: 'qwen3:4b' },
  system: {
    load: [0.5, 0.75, 1.0],
    cpus: 4,
    memory: { used: 1 * GB, limit: 4 * GB },
    process_rss: 150 * 1024 ** 2,
    disk: { used: 20 * GB, total: 80 * GB },
  },
}

const NULLS: Overview = {
  ...FULL,
  jobs: null,
  system: { load: null, cpus: null, memory: null, process_rss: null, disk: null },
}

function renderHome() {
  return render(
    <MemoryRouter>
      <OverviewProvider>
        <HomePage />
      </OverviewProvider>
    </MemoryRouter>,
  )
}

const stat = (key: string) => screen.getByTestId(`stat-${key}`)
const value = (key: string) => within(stat(key)).getByTestId('stat-value').textContent

describe('HomePage', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  describe('with data', () => {
    beforeEach(() => {
      mockFetch({ '/api/overview': FULL })
    })

    it('has the home-page test id and shows skeletons while loading', () => {
      renderHome()
      expect(screen.getByTestId('home-page')).toBeInTheDocument()
      expect(screen.getAllByTestId('home-skeleton').length).toBeGreaterThan(0)
    })

    it('shows the stat cards', async () => {
      renderHome()
      await screen.findByTestId('stat-sessions')
      expect(value('sessions')).toBe('5')
      expect(stat('sessions')).toHaveTextContent('1 active')
      expect(value('tasks')).toBe('3')
      for (const state of ['DONE', 'FAILED', 'WAITING_INPUT']) {
        expect(within(stat('tasks')).getByText(state)).toBeInTheDocument()
      }
      expect(value('jobs')).toBe('2')
      expect(value('skills')).toBe('3')
    })

    it('shows the system card with progress bars, load, rss and uptime', async () => {
      renderHome()
      const card = await screen.findByTestId('system-card')
      expect(within(card).getByTestId('sys-memory')).toHaveTextContent('1.0 GB / 4.0 GB')
      expect(within(card).getByTestId('sys-memory')).toHaveTextContent('25%')
      expect(within(card).getByTestId('sys-disk')).toHaveTextContent('20.0 GB / 80.0 GB')
      expect(within(card).getByTestId('sys-disk')).toHaveTextContent('25%')
      expect(within(card).getAllByRole('progressbar')).toHaveLength(2)
      expect(within(card).getByTestId('sys-load')).toHaveTextContent('0.50 0.75 1.00')
      expect(within(card).getByTestId('sys-load')).toHaveTextContent('4 CPUs')
      expect(within(card).getByTestId('sys-rss')).toHaveTextContent('150.0 MB')
      expect(within(card).getByTestId('sys-uptime')).toHaveTextContent('3h 12m')
    })

    it('shows skills (with a view-all link), agents and router cards', async () => {
      renderHome()
      const skills = await screen.findByTestId('skills-card')
      expect(skills).toHaveTextContent('Web search')
      expect(skills).toHaveTextContent('S3 upload')
      expect(within(skills).getByTestId('skills-view-all')).toHaveAttribute('href', '/skills')
      const agents = screen.getByTestId('agents-card')
      expect(agents).toHaveTextContent('hermes')
      expect(agents).toHaveTextContent('glm-5')
      expect(agents).toHaveTextContent('opencode')
      expect(agents).toHaveTextContent('disabled')
      const router = screen.getByTestId('router-card')
      expect(router).toHaveTextContent('7')
      expect(router).toHaveTextContent('2')
      expect(router).toHaveTextContent('qwen3:4b')
    })
  })

  it('null fields show n/a, never NaN; null jobs shows n/a', async () => {
    mockFetch({ '/api/overview': NULLS })
    renderHome()
    const card = await screen.findByTestId('system-card')
    expect(card.textContent).not.toMatch(/NaN|undefined/)
    for (const key of ['memory', 'disk', 'load', 'rss']) {
      expect(within(card).getByTestId(`sys-${key}`)).toHaveTextContent('n/a')
    }
    expect(within(card).queryAllByRole('progressbar')).toHaveLength(0)
    expect(value('jobs')).toBe('n/a')
    expect(stat('jobs')).toHaveTextContent('scheduler not running')
    expect(screen.getByTestId('home-page').textContent).not.toMatch(/NaN/)
  })

  it('memory with a null limit shows the used bytes and n/a percent', async () => {
    mockFetch({
      '/api/overview': { ...FULL, system: { ...FULL.system, memory: { used: GB, limit: null } } },
    })
    renderHome()
    const mem = await screen.findByTestId('sys-memory')
    expect(mem).toHaveTextContent('1.0 GB / n/a')
    expect(mem.textContent).not.toMatch(/NaN/)
  })

  it('an error shows an error card with retry', async () => {
    let fail = true
    mockFetch({
      '/api/overview': () => (fail ? { status: 500, body: { detail: 'boom' } } : { body: FULL }),
    })
    const user = userEvent.setup()
    renderHome()
    const error = await screen.findByTestId('home-error')
    expect(error).toHaveTextContent('boom')
    fail = false
    await user.click(within(error).getByRole('button', { name: /retry/i }))
    await screen.findByTestId('stat-sessions')
    expect(screen.queryByTestId('home-error')).toBeNull()
  })

  it('a failed poll after good data keeps the data and shows a stale note', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let fail = false
    mockFetch({
      '/api/overview': () => (fail ? { status: 500, body: { detail: 'boom' } } : { body: FULL }),
    })
    renderHome()
    await screen.findByTestId('stat-sessions')
    expect(screen.queryByTestId('home-stale')).toBeNull()
    fail = true
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(await screen.findByTestId('home-stale')).toHaveTextContent('stale — last refresh failed')
    expect(screen.getByTestId('stat-sessions')).toBeInTheDocument()
  })

  it('duplicate skill names render without key collisions', async () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => {})
    mockFetch({ '/api/overview': { ...FULL, skills: { count: 2, names: ['Same', 'Same'] } } })
    renderHome()
    const card = await screen.findByTestId('skills-card')
    expect(within(card).getAllByText('Same')).toHaveLength(2)
    expect(errors.mock.calls.flat().join(' ')).not.toMatch(/same key/i)
    errors.mockRestore()
  })

  it('polls /api/overview every 10 s', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const fetchMock = mockFetch({ '/api/overview': FULL })
    renderHome()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })
})
