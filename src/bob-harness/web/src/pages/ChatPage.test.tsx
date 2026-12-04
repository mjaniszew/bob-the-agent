import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { resetRedirectForTests } from '@/lib/api'
import { OverviewProvider } from '@/lib/OverviewContext'
import { mockFetch, OVERVIEW } from '@/test/fetchMock'
import { ChatPage } from './ChatPage'

class FakeEventSource {
  static instances: FakeEventSource[] = []
  static readonly CLOSED = 2
  readyState = 0
  onerror: (() => void) | null = null
  private listeners = new Map<string, Array<(ev: MessageEvent) => void>>()
  readonly url: string
  constructor(url: string) {
    this.url = url
    FakeEventSource.instances.push(this)
  }
  addEventListener(name: string, fn: (ev: MessageEvent) => void) {
    this.listeners.set(name, [...(this.listeners.get(name) ?? []), fn])
  }
  close() {}
  emit(name: string, data: unknown) {
    for (const fn of this.listeners.get(name) ?? []) {
      fn(new MessageEvent(name, { data: JSON.stringify(data) }))
    }
  }
}

const OVERVIEW_WITH_AGENTS = {
  ...OVERVIEW,
  skills: { count: 3, names: ['a', 'b', 'c'] },
  agents: [
    { name: 'hermes', enabled: true, default_model: 'glm-5', default_profile: 'simple' },
    { name: 'opencode', enabled: false, default_model: null },
  ],
}

const ROUTE = {
  session_id: 'AAAAAAAA',
  state: 'agent_running',
  route: { agent: 'hermes', task_title: 'Casual greeting' },
  fallback: false,
}

const SESSIONS = [
  { session_id: 'AAAAAAAA', state: 'idle', title: 'one', created: null, updated: null, archived: false },
  { session_id: 'BBBBBBBB', state: 'idle', title: 'two', created: null, updated: null, archived: false },
]

function setup(chat: unknown = ROUTE) {
  return mockFetch({
    '/api/overview': OVERVIEW_WITH_AGENTS,
    '/api/sessions': SESSIONS,
    'POST /api/chat': chat,
  })
}

const prompt = () => screen.getByRole('textbox') as HTMLInputElement

async function send(text: string) {
  const user = userEvent.setup()
  await user.type(prompt(), `${text}{Enter}`)
  return user
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  FakeEventSource.instances = []
  vi.stubGlobal('EventSource', FakeEventSource)
  vi.stubGlobal('location', { ...window.location, assign: vi.fn() })
  resetRedirectForTests()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('ChatPage', () => {
  it('shows the banner with agents, skills count and /help while the log is empty', async () => {
    setup()
    render(<ChatPage />, { wrapper: OverviewProvider })
    const banner = screen.getByTestId('chat-banner')
    expect(within(banner).getByLabelText('BOB-HARNESS')).toBeInTheDocument()
    await waitFor(() => expect(banner).toHaveTextContent('hermes'))
    expect(banner).toHaveTextContent('glm-5')
    expect(banner).toHaveTextContent('3 skills')
    expect(banner).toHaveTextContent('/help for commands')
    await send('hi')
    expect(screen.queryByTestId('chat-banner')).toBeNull()
  })

  it('the log is a monospace role=log with #chat-log', () => {
    setup()
    render(<ChatPage />, { wrapper: OverviewProvider })
    const log = screen.getByRole('log')
    expect(log.id).toBe('chat-log')
    expect(log.className).toContain('font-mono')
  })

  it('renders typed blocks with .ts .tag .body as text only', async () => {
    setup({ ...ROUTE, route: { agent: 'hermes', task_title: '<script>alert(1)</script>' } })
    render(<ChatPage />, { wrapper: OverviewProvider })
    await send('<b>hi</b>')
    const blocks = await screen.findAllByTestId('msg')
    expect(blocks).toHaveLength(2)
    const [you, routed] = blocks
    expect(you).toHaveClass('msg', 'msg-user')
    expect(you.dataset.type).toBe('user')
    expect(you.querySelector('.ts')?.textContent).toMatch(/^\d\d:\d\d:\d\d$/)
    expect(you.querySelector('.tag')?.textContent).toBe('[you]')
    expect(you.querySelector('.body')?.textContent).toBe('<b>hi</b>')
    expect(you.querySelector('b')).toBeNull()
    expect(routed.querySelector('.body')?.textContent).toBe('<script>alert(1)</script>')
    expect(routed.querySelector('script')).toBeNull()
  })

  it('status line: ready, session label with state, stream state, session count', async () => {
    setup()
    render(<ChatPage />, { wrapper: OverviewProvider })
    const status = screen.getByTestId('status-line')
    expect(status).toHaveTextContent('ready')
    // the dim │ separators are decoration: hidden from assistive tech
    const seps = [...status.querySelectorAll('span')].filter((s) => s.textContent === '│')
    expect(seps.length).toBeGreaterThan(0)
    for (const sep of seps) expect(sep).toHaveAttribute('aria-hidden', 'true')
    expect(screen.getByTestId('session-label')).toHaveTextContent('no session yet')
    expect(status).toHaveTextContent('stream: off')
    await waitFor(() => expect(status).toHaveTextContent('2 sessions'))
    await send('hi')
    await waitFor(() =>
      expect(screen.getByTestId('session-label')).toHaveTextContent('session AAAAAAAA (agent_running)'),
    )
    expect(status).toHaveTextContent('stream: connecting')
    act(() => FakeEventSource.instances[0].emit('session.status', { new: 'idle' }))
    expect(screen.getByTestId('session-label')).toHaveTextContent('session AAAAAAAA (idle)')
  })

  it('prompt: ❯ prefix, Enter sends and clears, empty is ignored, ↑ recalls', async () => {
    const fetchFn = setup()
    render(<ChatPage />, { wrapper: OverviewProvider })
    expect(screen.getByTestId('prompt')).toHaveTextContent('❯')
    expect(prompt().id).toBe('chat-text')
    expect(prompt().placeholder).toMatch(/^Ask me anything/)
    const user = await send('   ')
    expect(fetchFn.mock.calls.filter(([u]) => u === '/api/chat')).toHaveLength(0)
    await user.clear(prompt())
    await send('first line')
    expect(prompt().value).toBe('')
    expect(fetchFn.mock.calls.filter(([u]) => u === '/api/chat')).toHaveLength(1)
    await user.type(prompt(), '{ArrowUp}')
    expect(prompt().value).toBe('first line')
  })

  it('fallback banner shows and its reset hides it', async () => {
    setup({ ...ROUTE, fallback: true })
    render(<ChatPage />, { wrapper: OverviewProvider })
    expect(screen.queryByTestId('fallback-banner')).toBeNull()
    const user = await send('hi')
    const banner = await screen.findByTestId('fallback-banner')
    expect(banner).toHaveTextContent('routed by fallback rules')
    await user.click(screen.getByRole('button', { name: /route this session normally again/ }))
    expect(screen.queryByTestId('fallback-banner')).toBeNull()
  })

  it('copy last response copies the newest [response] body', async () => {
    setup()
    const user = userEvent.setup()
    const writeText = vi.fn(async () => {})
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    render(<ChatPage />, { wrapper: OverviewProvider })
    const copy = screen.getByTestId('copy-last-response')
    expect(copy).toBeDisabled()
    await user.type(prompt(), 'hi{Enter}')
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    act(() => FakeEventSource.instances[0].emit('reply.final', { text: 'first', meta: {} }))
    act(() => FakeEventSource.instances[0].emit('reply.final', { text: 'second', meta: { response: 'second', info: 'f' } }))
    expect(copy).toBeEnabled()
    await user.click(copy)
    expect(writeText).toHaveBeenCalledWith('second')
    expect(copy).toHaveTextContent('copied')
  })

  it('auto-scrolls the log to the bottom on new blocks', async () => {
    setup()
    render(<ChatPage />, { wrapper: OverviewProvider })
    const log = screen.getByRole('log')
    Object.defineProperty(log, 'scrollHeight', { value: 1234, configurable: true })
    await send('hi')
    await waitFor(() => expect(log.scrollTop).toBe(1234))
  })

  it('the prompt is read-only while a /session replay runs', async () => {
    let release: () => void = () => {}
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        if (url === '/api/chat') {
          return Response.json({
            command: 'session',
            ok: true,
            text: 'resumed session BBBBBBBB',
            session_id: 'BBBBBBBB',
            new_session: false,
            data: {},
          })
        }
        if (url.startsWith('/api/session/')) {
          await new Promise<void>((r) => {
            release = r
          })
          return Response.json({ events: [] })
        }
        if (url === '/api/sessions') return Response.json(SESSIONS)
        return Response.json(OVERVIEW_WITH_AGENTS)
      }),
    )
    render(<ChatPage />, { wrapper: OverviewProvider })
    await send('/session BBBBBBBB')
    await waitFor(() => expect(prompt()).toHaveAttribute('readonly'))
    await act(async () => release())
    await waitFor(() => expect(prompt()).not.toHaveAttribute('readonly'))
  })

  it('refreshes the sessions panel when the pinned session changes state', async () => {
    const fetchFn = setup()
    render(<ChatPage />, { wrapper: OverviewProvider })
    const sessionCalls = () => fetchFn.mock.calls.filter(([u]) => u === '/api/sessions').length
    await send('hi')
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    const before = sessionCalls()
    act(() => FakeEventSource.instances[0].emit('session.status', { new: 'idle' }))
    await waitFor(() => expect(sessionCalls()).toBe(before + 1))
  })

  it('a11y: no aria-live on the log, banner outside it, aria-busy + hidden streaming block', async () => {
    setup()
    render(<ChatPage />, { wrapper: OverviewProvider })
    const log = screen.getByRole('log')
    expect(log).not.toHaveAttribute('aria-live')
    expect(log).not.toContainElement(screen.getByTestId('chat-banner'))
    await send('hi')
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    act(() => FakeEventSource.instances[0].emit('reply.chunk', { text: 'Yo', source: 'agent' }))
    const streaming = log.querySelector('.msg-streaming')
    expect(streaming).toHaveAttribute('aria-hidden', 'true')
    expect(log).toHaveAttribute('aria-busy', 'true')
    act(() => FakeEventSource.instances[0].emit('reply.final', { text: 'Yo', meta: {} }))
    expect(log).toHaveAttribute('aria-busy', 'false')
  })

  it('Continue in the sessions panel focuses the prompt', async () => {
    mockFetch({
      '/api/overview': OVERVIEW_WITH_AGENTS,
      '/api/sessions': SESSIONS,
      'POST /api/chat': {
        command: 'session',
        ok: true,
        text: 'resumed session BBBBBBBB',
        session_id: 'BBBBBBBB',
        new_session: false,
        data: {},
      },
      '/api/session/BBBBBBBB?tail=500': { events: [] },
    })
    const user = userEvent.setup()
    render(<ChatPage />, { wrapper: OverviewProvider })
    const rows = await screen.findAllByTestId('session-row')
    await user.click(rows[1])
    await user.click(await screen.findByTestId('continue-confirm'))
    await waitFor(() => expect(document.activeElement?.id).toBe('chat-text'))
  })

  it('the prompt is read-only while a /session POST is pending', async () => {
    let answer: (r: Response) => void = () => {}
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url === '/api/chat') {
          return new Promise<Response>((r) => {
            answer = r
          })
        }
        if (url === '/api/sessions') return Promise.resolve(Response.json(SESSIONS))
        return Promise.resolve(Response.json(OVERVIEW_WITH_AGENTS))
      }),
    )
    render(<ChatPage />, { wrapper: OverviewProvider })
    await send('/session BBBBBBBB')
    expect(prompt()).toHaveAttribute('readonly')
    await act(async () =>
      answer(Response.json({ command: 'session', ok: false, text: 'unknown session: BBBBBBBB', session_id: null, new_session: false, data: {} })),
    )
    await waitFor(() => expect(prompt()).not.toHaveAttribute('readonly'))
  })

  it('continue a busy session: history, run banner, usable prompt, queued notice, Stop', async () => {
    const RUN = {
      agent: 'opencode',
      pipeline: 'coding',
      surface: 'web',
      started_at: '2026-12-04T10:00:00Z',
      elapsed_s: 240,
      last_status: '[status] step 2/5',
      queued: 0,
      owned: true,
    }
    const posted: string[] = []
    const fetchFn = mockFetch({
      '/api/overview': OVERVIEW_WITH_AGENTS,
      '/api/sessions': [
        { ...SESSIONS[0], state: 'agent_running', running: true, stoppable: true },
        SESSIONS[1],
      ],
      'POST /api/chat': (init?: RequestInit) => {
        const text = JSON.parse(String(init?.body)).text as string
        posted.push(text)
        if (text.startsWith('/session')) {
          return {
            body: {
              command: 'session',
              ok: true,
              text: 'resumed session AAAAAAAA — one (agent_running)\nagent running: opencode for 4m',
              session_id: 'AAAAAAAA',
              new_session: false,
              data: { state: 'agent_running', run: RUN },
            },
          }
        }
        if (text === '/stop') {
          return {
            body: {
              command: 'stop',
              ok: true,
              text: 'stopped the running agent in session AAAAAAAA',
              session_id: 'AAAAAAAA',
              new_session: false,
              data: {},
            },
          }
        }
        return { body: { queued: true, position: 1, session_id: 'AAAAAAAA' } }
      },
      '/api/session/AAAAAAAA?tail=500': {
        events: [{ kind: 'user', ts: '2026-12-04T10:00:00Z', data: { text: 'build the thing' } }],
      },
    })
    const user = userEvent.setup()
    render(<ChatPage />, { wrapper: OverviewProvider })
    const rows = await screen.findAllByTestId('session-row')
    expect(within(rows[0]).getByTestId('session-running')).toHaveTextContent('running')
    await user.click(rows[0])
    await user.click(await screen.findByTestId('continue-confirm'))
    const banner = await screen.findByTestId('run-banner')
    expect(banner).toHaveTextContent('agent running: opencode (pipeline coding) · 4m')
    expect(banner).toHaveTextContent('last: [status] step 2/5')
    await waitFor(() => expect(screen.getByRole('log')).toHaveTextContent('build the thing'))
    expect(screen.getByRole('log')).not.toHaveTextContent('[error]')
    await waitFor(() => expect(prompt()).not.toHaveAttribute('readonly'))

    await user.type(prompt(), 'also add tests{Enter}')
    await waitFor(() =>
      expect(screen.getByRole('log')).toHaveTextContent(
        '[harness] queued (1) — runs when the current agent run finishes',
      ),
    )
    expect(posted).toContain('also add tests')

    await user.click(screen.getByTestId('run-stop'))
    await user.click(await screen.findByTestId('stop-confirm'))
    await waitFor(() => expect(posted.at(-1)).toBe('/stop'))
    const stopCall = fetchFn.mock.calls.filter(([u]) => u === '/api/chat').at(-1)
    expect(JSON.parse(String(stopCall?.[1]?.body)).session_id).toBe('AAAAAAAA')
    act(() =>
      FakeEventSource.instances.at(-1)?.emit('reply.final', {
        text: '[stopped] stopped by user',
        meta: { failed: true, stopped: true },
      }),
    )
    await waitFor(() => expect(screen.queryByTestId('run-banner')).toBeNull())
  })

  it('a 409 shows the server detail', async () => {
    setup(() => ({ status: 409, body: { detail: 'session busy: agent_running (run owned by the task loop/scheduler)' } }))
    render(<ChatPage />, { wrapper: OverviewProvider })
    await send('hi')
    await waitFor(() =>
      expect(screen.getByRole('log')).toHaveTextContent('session busy: agent_running (run owned by the task loop/scheduler)'),
    )
    expect(screen.getByRole('log')).not.toHaveTextContent('request failed')
  })

  it('refreshes the shared overview when the session enters and leaves a run', async () => {
    const fetchFn = setup()
    render(<ChatPage />, { wrapper: OverviewProvider })
    const overviewCalls = () => fetchFn.mock.calls.filter(([u]) => u === '/api/overview').length
    await waitFor(() => expect(overviewCalls()).toBe(1)) // the provider's own first poll only
    await send('hi')
    await waitFor(() => expect(overviewCalls()).toBe(2)) // entered agent_running
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    act(() => FakeEventSource.instances[0].emit('session.status', { new: 'relaying' }))
    await new Promise((r) => setTimeout(r, 20))
    expect(overviewCalls()).toBe(2) // still busy: no refresh
    act(() => FakeEventSource.instances[0].emit('session.status', { new: 'idle' }))
    await waitFor(() => expect(overviewCalls()).toBe(3))
  })

  it('the stopped final is a neutral [stopped] block, not an error', async () => {
    setup()
    render(<ChatPage />, { wrapper: OverviewProvider })
    await send('hi')
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    act(() =>
      FakeEventSource.instances[0].emit('reply.final', {
        text: '[stopped] stopped by user',
        meta: { failed: true, stopped: true },
      }),
    )
    const block = screen.getAllByTestId('msg').at(-1)
    expect(block?.dataset.type).toBe('stopped')
    expect(block).toHaveTextContent('[stopped] stopped by user')
    expect(screen.getByRole('log').querySelector('.msg-error')).toBeNull()
  })

  it('clears the copied-state timer on unmount', async () => {
    setup()
    const user = userEvent.setup()
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: vi.fn(async () => {}) }, configurable: true })
    const { unmount } = render(<ChatPage />, { wrapper: OverviewProvider })
    await user.type(prompt(), 'hi{Enter}')
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    act(() => FakeEventSource.instances[0].emit('reply.final', { text: 'x', meta: {} }))
    await user.click(screen.getByTestId('copy-last-response'))
    const clear = vi.spyOn(globalThis, 'clearTimeout')
    unmount()
    expect(clear).toHaveBeenCalled()
    clear.mockRestore()
  })

  it('has the chat column and the sessions panel side by side', () => {
    setup()
    render(<ChatPage />, { wrapper: OverviewProvider })
    const column = screen.getByTestId('chat-column')
    expect(column.className).toContain('flex-1')
    expect(column.className).toContain('min-w-0')
    expect(screen.getByTestId('sessions-panel')).toBeInTheDocument()
    expect(screen.getByTestId('chat-page')).toContainElement(column)
  })
})
