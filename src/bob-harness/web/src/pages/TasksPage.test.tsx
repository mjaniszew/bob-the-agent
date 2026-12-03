import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mockFetch } from '@/test/fetchMock'
import { TasksPage } from './TasksPage'
import type { TaskDetail, TaskRow } from './tasks'

const NOW = Date.parse('2026-12-03T12:00:00Z')

const ROWS: TaskRow[] = [
  { id: 'TASKDONE', state: 'DONE', title: 'Summarise sales', depth: 0, parent: null, updated: '2026-12-03T11:55:00Z' },
  { id: 'TASKWAIT', state: 'WAITING_INPUT', title: 'Book a table', depth: 1, parent: 'TASKDONE', updated: '2026-12-03T11:00:00Z' },
  { id: 'TASKFAIL', state: 'FAILED', title: 'Scrape prices', depth: 0, parent: null, updated: null },
  { id: 'TASKRUNS', state: 'RUNNING', title: '<img src=x onerror=alert(1)>', depth: 0, parent: null, updated: null },
]

function detail(id: string, state: string, extra: Partial<TaskDetail> = {}): TaskDetail {
  return {
    task_id: id,
    state,
    task: {
      description: `full description of ${id}`,
      origin: 'user',
      parent: null,
      depth: 0,
      depends_on: ['TASKAAAA'],
      oneway: false,
    },
    events: [
      { task_id: id, kind: 'transition', ts: '2026-12-03T11:50:00Z', data: { old: 'appeared', new: 'RUNNING' } },
      { task_id: id, kind: 'gate_opened', ts: '2026-12-03T11:51:00Z', data: { question_len: 12 } },
    ],
    result_md: false,
    result_md_bytes: null,
    ...extra,
  }
}

const DONE = detail('TASKDONE', 'DONE', { result_md: true, result_md_bytes: 2048 })
const WAIT = detail('TASKWAIT', 'WAITING_INPUT')

function routes(extra: Record<string, unknown> = {}) {
  return mockFetch({
    '/api/tasks': ROWS,
    '/api/task/TASKDONE': DONE,
    '/api/task/TASKWAIT': WAIT,
    ...extra,
  })
}

const rows = () => screen.getAllByTestId('task-row')
const rowFor = (id: string) => rows().find((row) => row.textContent?.includes(id))!

describe('TasksPage', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  describe('list', () => {
    beforeEach(() => {
      routes()
    })

    it('renders rows: mono id, state badge, title, depth/parent, updated', async () => {
      render(<TasksPage now={NOW} />)
      expect(screen.getByTestId('tasks-page')).toBeInTheDocument()
      await waitFor(() => expect(rows()).toHaveLength(4))
      const done = rowFor('TASKDONE')
      expect(within(done).getByText('TASKDONE')).toHaveClass('font-mono')
      expect(within(done).getByTestId('state-badge')).toHaveTextContent('DONE')
      expect(within(done).getByTestId('state-badge').dataset.tone).toBe('ok')
      expect(done).toHaveTextContent('Summarise sales')
      expect(done).toHaveTextContent('5m ago')
      expect(rowFor('TASKWAIT')).toHaveTextContent('TASKDONE')
      expect(within(rowFor('TASKWAIT')).getByTestId('state-badge').dataset.tone).toBe('waiting')
      expect(within(rowFor('TASKFAIL')).getByTestId('state-badge').dataset.tone).toBe('error')
      expect(within(rowFor('TASKRUNS')).getByTestId('state-badge').dataset.tone).toBe('neutral')
    })

    it('renders titles as literal text (no HTML)', async () => {
      render(<TasksPage now={NOW} />)
      await waitFor(() => expect(rows()).toHaveLength(4))
      expect(rowFor('TASKRUNS')).toHaveTextContent('<img src=x onerror=alert(1)>')
      expect(rowFor('TASKRUNS').querySelector('img')).toBeNull()
    })

    it('filters by state', async () => {
      const user = userEvent.setup()
      render(<TasksPage now={NOW} />)
      await waitFor(() => expect(rows()).toHaveLength(4))
      await user.click(screen.getByTestId('task-filter'))
      await user.click(await screen.findByRole('option', { name: 'FAILED' }))
      await waitFor(() => expect(rows()).toHaveLength(1))
      expect(rows()[0]).toHaveTextContent('TASKFAIL')
      expect(screen.getByTestId('tasks-count')).toHaveTextContent('1 / 4')
    })
  })

  it('keeps the active filter as an option and says when it matches nothing', async () => {
    let list: TaskRow[] = ROWS
    mockFetch({ '/api/tasks': () => ({ body: list }) })
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    render(<TasksPage now={NOW} />)
    await waitFor(() => expect(rows()).toHaveLength(4))
    await user.click(screen.getByTestId('task-filter'))
    await user.click(await screen.findByRole('option', { name: 'FAILED' }))
    await waitFor(() => expect(rows()).toHaveLength(1))
    list = ROWS.filter((row) => row.state !== 'FAILED')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    await waitFor(() => expect(screen.queryAllByTestId('task-row')).toHaveLength(0))
    expect(screen.getByText('no tasks in state FAILED')).toBeInTheDocument()
    expect(screen.getByTestId('task-filter')).toHaveTextContent('FAILED')
    await user.click(screen.getByTestId('task-filter'))
    expect(await screen.findByRole('option', { name: 'FAILED' })).toBeInTheDocument()
  })

  it('rows are labelled and open on Enter', async () => {
    routes()
    const user = userEvent.setup()
    render(<TasksPage now={NOW} />)
    await waitFor(() => expect(rows()).toHaveLength(4))
    const row = screen.getByRole('row', { name: 'Open task TASKDONE' })
    row.focus()
    await user.keyboard('{Enter}')
    const sheet = await screen.findByTestId('task-sheet')
    await within(sheet).findByText('full description of TASKDONE')
  })

  it('refreshes the open task sheet on each list poll', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const fetchMock = routes()
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    render(<TasksPage now={NOW} />)
    await waitFor(() => expect(rows()).toHaveLength(4))
    await user.click(rowFor('TASKDONE'))
    await within(await screen.findByTestId('task-sheet')).findByText('full description of TASKDONE')
    const detailCalls = () => fetchMock.mock.calls.filter(([url]) => url === '/api/task/TASKDONE').length
    const before = detailCalls()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    await waitFor(() => expect(detailCalls()).toBe(before + 1))
  })

  it('shows "no tasks yet" for an empty list', async () => {
    mockFetch({ '/api/tasks': [] })
    render(<TasksPage now={NOW} />)
    expect(await screen.findByText('no tasks yet')).toBeInTheDocument()
  })

  it('shows a list error', async () => {
    mockFetch({ '/api/tasks': () => ({ status: 500, body: { detail: 'disk gone' } }) })
    render(<TasksPage now={NOW} />)
    expect(await screen.findByTestId('tasks-error')).toHaveTextContent('disk gone')
  })

  it('row click opens the detail sheet', async () => {
    routes()
    const user = userEvent.setup()
    render(<TasksPage now={NOW} />)
    await waitFor(() => expect(rows()).toHaveLength(4))
    await user.click(rowFor('TASKDONE'))
    const sheet = await screen.findByTestId('task-sheet')
    await within(sheet).findByText('full description of TASKDONE')
    expect(sheet).toHaveTextContent('user') // origin
    expect(within(sheet).getByTestId('task-field-parent')).toHaveTextContent('n/a')
    expect(within(sheet).getByTestId('task-field-depth')).toHaveTextContent('0')
    expect(within(sheet).getByTestId('task-field-depends_on')).toHaveTextContent('TASKAAAA')
    expect(within(sheet).getByTestId('task-field-oneway')).toHaveTextContent('no')
    expect(within(sheet).getByTestId('task-field-result')).toHaveTextContent('result.md')
    expect(within(sheet).getByTestId('task-field-result')).toHaveTextContent('2.0 KB')
    const events = within(sheet).getByTestId('task-events')
    expect(within(events).getAllByRole('listitem')).toHaveLength(2)
    expect(events).toHaveTextContent('transition')
    expect(events).toHaveClass('font-mono')
    expect(within(sheet).queryByTestId('answer-input')).toBeNull()
  })

  it('missing result.md shows "none"', async () => {
    routes()
    const user = userEvent.setup()
    render(<TasksPage now={NOW} />)
    await waitFor(() => expect(rows()).toHaveLength(4))
    await user.click(rowFor('TASKWAIT'))
    const sheet = await screen.findByTestId('task-sheet')
    await within(sheet).findByText('full description of TASKWAIT')
    expect(within(sheet).getByTestId('task-field-result')).toHaveTextContent('none')
  })

  it('answers a WAITING_INPUT task and refreshes', async () => {
    let answered = false
    const fetchMock = routes({
      '/api/task/TASKWAIT': () => ({ body: answered ? detail('TASKWAIT', 'RUNNING') : WAIT }),
      'POST /api/tasks/answer/TASKWAIT': () => {
        answered = true
        return { body: { ok: true, task_id: 'TASKWAIT', state: 'RUNNING' } }
      },
    })
    const user = userEvent.setup()
    render(<TasksPage now={NOW} />)
    await waitFor(() => expect(rows()).toHaveLength(4))
    await user.click(rowFor('TASKWAIT'))
    const sheet = await screen.findByTestId('task-sheet')
    const input = await within(sheet).findByTestId('answer-input')
    expect(within(sheet).getByTestId('answer-submit')).toBeDisabled()
    await user.type(input, 'Friday 7pm')
    await user.click(within(sheet).getByTestId('answer-submit'))
    expect(await within(sheet).findByTestId('answer-status')).toHaveTextContent('answer sent')
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST')!
    expect(post[0]).toBe('/api/tasks/answer/TASKWAIT')
    expect(JSON.parse(String(post[1]!.body))).toEqual({ text: 'Friday 7pm' })
    await waitFor(() =>
      expect(within(sheet).getByTestId('state-badge')).toHaveTextContent('RUNNING'),
    )
    const listCalls = fetchMock.mock.calls.filter(([url]) => url === '/api/tasks')
    expect(listCalls.length).toBeGreaterThanOrEqual(2)
  })

  it('shows a 409 answer refusal inline', async () => {
    routes({
      'POST /api/tasks/answer/TASKWAIT': () => ({
        status: 409,
        body: { detail: 'task TASKWAIT: no live gate' },
      }),
    })
    const user = userEvent.setup()
    render(<TasksPage now={NOW} />)
    await waitFor(() => expect(rows()).toHaveLength(4))
    await user.click(rowFor('TASKWAIT'))
    const sheet = await screen.findByTestId('task-sheet')
    await user.type(await within(sheet).findByTestId('answer-input'), 'x')
    await user.click(within(sheet).getByTestId('answer-submit'))
    const status = await within(sheet).findByTestId('answer-status')
    expect(status).toHaveTextContent('task TASKWAIT: no live gate')
    expect(status.dataset.ok).toBe('false')
  })

  it('polls /api/tasks every 5 s', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const fetchMock = routes()
    render(<TasksPage now={NOW} />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    const count = () => fetchMock.mock.calls.filter(([url]) => url === '/api/tasks').length
    expect(count()).toBe(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(count()).toBe(2)
  })
})
