import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { resetRedirectForTests } from '@/lib/api'
import { mockFetch } from '@/test/fetchMock'
import { type InputIO, useChatSession } from './useChatSession'

class FakeEventSource {
  static instances: FakeEventSource[] = []
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSED = 2
  readonly url: string
  readyState = 0
  closed = false
  onerror: ((this: FakeEventSource, ev: Event) => void) | null = null
  private listeners = new Map<string, Array<(ev: MessageEvent) => void>>()

  constructor(url: string) {
    this.url = url
    FakeEventSource.instances.push(this)
  }

  addEventListener(name: string, fn: (ev: MessageEvent) => void) {
    this.listeners.set(name, [...(this.listeners.get(name) ?? []), fn])
  }

  close() {
    this.closed = true
    this.readyState = 2
  }

  emit(name: string, data: unknown) {
    const ev = new MessageEvent(name, { data: JSON.stringify(data) })
    for (const fn of this.listeners.get(name) ?? []) fn(ev)
  }

  onopen: ((this: FakeEventSource, ev: Event) => void) | null = null

  open() {
    this.readyState = 1
    this.onopen?.call(this, new Event('open'))
  }

  fail(readyState: number) {
    this.readyState = readyState
    this.onerror?.call(this, new Event('error'))
  }
}

const ROUTE = {
  session_id: 'AAAAAAAA',
  state: 'agent_running',
  route: { agent: 'hermes', task_title: 'Casual greeting' },
  fallback: false,
}

function io(initial = ''): InputIO & { value: string } {
  const box = {
    value: initial,
    get: () => box.value,
    set: (v: string) => {
      box.value = v
    },
  }
  return box
}

function lines(result: { current: ReturnType<typeof useChatSession> }): string[] {
  return result.current.state.blocks.map((b) => `${b.tag} ${b.body}`.trimEnd())
}

let assign: ReturnType<typeof vi.fn>

beforeEach(() => {
  sessionStorage.clear()
  FakeEventSource.instances = []
  vi.stubGlobal('EventSource', FakeEventSource)
  assign = vi.fn()
  vi.stubGlobal('location', { ...window.location, assign })
  resetRedirectForTests()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('useChatSession', () => {
  it('send clears the input, echoes [you] and POSTs {text, session_id}', async () => {
    const fetchFn = mockFetch({ 'POST /api/chat': ROUTE })
    const { result } = renderHook(() => useChatSession())
    const input = io('hi bob')
    await act(() => result.current.send('hi bob', input))
    expect(input.value).toBe('')
    const [url, init] = fetchFn.mock.calls[0]
    expect(url).toBe('/api/chat')
    expect(init?.method).toBe('POST')
    expect(JSON.parse(String(init?.body))).toEqual({ text: 'hi bob', session_id: null })
    expect(lines(result)).toEqual(['[you] hi bob', '[routed to hermes] Casual greeting'])
  })

  it('ignores empty input', async () => {
    const fetchFn = mockFetch({ 'POST /api/chat': ROUTE })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.send('   ', io('   ')))
    expect(fetchFn).not.toHaveBeenCalled()
    expect(result.current.state.blocks).toEqual([])
  })

  it('a new session id opens the stream, maps events, and the next send carries the id', async () => {
    const fetchFn = mockFetch({ 'POST /api/chat': ROUTE })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.send('hi', io()))
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    const es = FakeEventSource.instances[0]
    expect(es.url).toBe('/api/chat/stream?session_id=AAAAAAAA')
    act(() => es.emit('reply.chunk', { text: 'Yo', source: 'agent' }))
    expect(result.current.state.streamStatus).toBe('live')
    act(() => es.emit('reply.final', { text: 'Yo', meta: { response: 'Yo', info: 'f' } }))
    act(() => es.emit('session.status', { old: 'agent_running', new: 'idle' }))
    expect(result.current.state.sessionState).toBe('idle')
    act(() => es.emit('heartbeat', {}))
    expect(result.current.state.streamStatus).toBe('alive')
    act(() => es.fail(FakeEventSource.CONNECTING))
    expect(result.current.state.streamStatus).toBe('interrupted')
    act(() => es.fail(FakeEventSource.CLOSED))
    expect(result.current.state.streamStatus).toBe('closed')
    expect(lines(result).slice(2)).toEqual(['[response] Yo', '[info] f'])

    await act(() => result.current.send('again', io()))
    expect(JSON.parse(String(fetchFn.mock.calls[1][1]?.body))).toEqual({
      text: 'again',
      session_id: 'AAAAAAAA',
    })
    expect(FakeEventSource.instances).toHaveLength(1) // same session: no reopen
  })

  it('switching session closes the previous stream', async () => {
    let n = 0
    mockFetch({
      'POST /api/chat': () => ({ body: { ...ROUTE, session_id: n++ ? 'BBBBBBBB' : 'AAAAAAAA' } }),
    })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.send('a', io()))
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    await act(() => result.current.send('b', io()))
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(2))
    expect(FakeEventSource.instances[0].closed).toBe(true)
    expect(FakeEventSource.instances[1].url).toContain('BBBBBBBB')
  })

  it('a failed POST renders [error] and restores the text only into an empty input', async () => {
    mockFetch({ 'POST /api/chat': () => ({ status: 404, body: { detail: 'unknown session id' } }) })
    const { result } = renderHook(() => useChatSession())
    const empty = io('keep me')
    await act(() => result.current.send('keep me', empty))
    expect(empty.value).toBe('keep me')
    expect(lines(result)).toEqual(['[you] keep me', '[error] unknown session id'])

    const typed: InputIO & { value: string } = io('old')
    const send = result.current.send('old', typed)
    typed.value = 'new' // the user started typing while the request was pending
    await act(() => send)
    expect(typed.value).toBe('new')
  })

  it('a network error says "network"', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(new TypeError('Failed to fetch'))))
    const { result } = renderHook(() => useChatSession())
    const input = io('x')
    await act(() => result.current.send('x', input))
    expect(lines(result).at(-1)).toBe('[error] request failed: network')
    expect(input.value).toBe('x')
  })

  it('a 401 goes to /login', async () => {
    mockFetch({ 'POST /api/chat': () => ({ status: 401, body: { detail: 'no' } }) })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.send('x', io()))
    expect(assign).toHaveBeenCalledWith('/login')
  })

  it('continueSession sends /session "<id>" then replays /api/session/<id>?tail=500; send is blocked meanwhile', async () => {
    let release: (v: unknown) => void = () => {}
    const fetchFn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/chat') {
        const body = JSON.parse(String(init?.body))
        if (body.text.startsWith('/session')) {
          return Response.json({
            command: 'session',
            ok: true,
            text: 'resumed session BBBBBBBB — T (idle)\nmore',
            session_id: 'BBBBBBBB',
            new_session: false,
            data: { state: 'idle' },
          })
        }
        return Response.json(ROUTE)
      }
      if (url === '/api/session/BBBBBBBB?tail=500') {
        await new Promise((r) => {
          release = r
        })
        return Response.json({
          events: [{ kind: 'user', ts: '2026-12-01T08:00:00Z', data: { text: 'old q' } }],
        })
      }
      return Response.json({}, { status: 404 })
    })
    vi.stubGlobal('fetch', fetchFn)
    const { result } = renderHook(() => useChatSession())
    let done: Promise<void> = Promise.resolve()
    act(() => {
      done = result.current.continueSession('BBBBBBBB')
    })
    await waitFor(() => expect(result.current.state.replaying).toBe(true))
    expect(JSON.parse(String(fetchFn.mock.calls[0][1]?.body))).toEqual({
      text: '/session "BBBBBBBB"',
      session_id: null,
    })
    // blocked while replaying: nothing posted, input untouched
    const input = io('typed')
    await act(() => result.current.send('typed', input))
    expect(fetchFn.mock.calls.filter(([u]) => u === '/api/chat')).toHaveLength(1)
    expect(input.value).toBe('typed')
    await act(async () => {
      release(undefined)
      await done
    })
    expect(result.current.state.replaying).toBe(false)
    expect(lines(result)).toEqual(['[harness] resumed session BBBBBBBB — T (idle)', '[you] old q'])
    expect(result.current.state.sessionId).toBe('BBBBBBBB')
  })

  it('a failed history fetch shows the error and unlocks', async () => {
    mockFetch({
      'POST /api/chat': {
        command: 'session',
        ok: true,
        text: 'resumed session BBBBBBBB',
        session_id: 'BBBBBBBB',
        new_session: false,
        data: {},
      },
      '/api/session/BBBBBBBB?tail=500': () => ({ status: 500, body: { detail: 'boom' } }),
    })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.continueSession('BBBBBBBB'))
    expect(result.current.state.replaying).toBe(false)
    expect(lines(result).at(-1)).toBe('[error] history unavailable: boom')
  })

  it('a typed /session command also replays', async () => {
    const fetchFn = mockFetch({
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
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.send('/session BBBBBBBB', io()))
    expect(fetchFn.mock.calls.map(([u]) => u)).toContain('/api/session/BBBBBBBB?tail=500')
    expect(lines(result)).toEqual(['[harness] resumed session BBBBBBBB'])
  })

  it('newChat sends /new and unpins (stream closed)', async () => {
    let n = 0
    const fetchFn = mockFetch({
      'POST /api/chat': () =>
        n++ === 0
          ? { body: ROUTE }
          : {
              body: {
                command: 'new',
                ok: true,
                text: 'new conversation',
                session_id: null,
                new_session: true,
                data: {},
              },
            },
    })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.send('hi', io()))
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    await act(() => result.current.newChat())
    expect(JSON.parse(String(fetchFn.mock.calls[1][1]?.body))).toEqual({
      text: '/new',
      session_id: 'AAAAAAAA',
    })
    expect(result.current.state.sessionId).toBeNull()
    expect(result.current.state.streamStatus).toBe('off')
    expect(FakeEventSource.instances[0].closed).toBe(true)
    expect(lines(result).at(-1)).toBe('[harness] new conversation')
  })

  it('closes the stream on unmount', async () => {
    mockFetch({ 'POST /api/chat': ROUTE })
    const { result, unmount } = renderHook(() => useChatSession())
    await act(() => result.current.send('hi', io()))
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    unmount()
    expect(FakeEventSource.instances[0].closed).toBe(true)
  })

  it('locks sends while a /session POST is pending; no second POST', async () => {
    let answer: (r: Response) => void = () => {}
    const fetchFn = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/chat' && JSON.parse(String(init?.body)).text.startsWith('/session')) {
        return new Promise<Response>((r) => {
          answer = r
        })
      }
      if (url.startsWith('/api/session/')) return Promise.resolve(Response.json({ events: [] }))
      return Promise.resolve(Response.json(ROUTE))
    })
    vi.stubGlobal('fetch', fetchFn)
    const { result } = renderHook(() => useChatSession())
    let pending: Promise<void> = Promise.resolve()
    act(() => {
      pending = result.current.send('/session BBBBBBBB', io())
    })
    expect(result.current.locked).toBe(true)
    const input = io('hi')
    await act(() => result.current.send('hi', input))
    expect(fetchFn.mock.calls.filter(([u]) => u === '/api/chat')).toHaveLength(1)
    expect(input.value).toBe('hi')
    await act(async () => {
      answer(
        Response.json({
          command: 'session',
          ok: false,
          text: 'busy (agent_running)',
          session_id: null,
          new_session: false,
          data: {},
        }),
      )
      await pending
    })
    expect(result.current.locked).toBe(false)
    await act(() => result.current.send('hi', io()))
    expect(fetchFn.mock.calls.filter(([u]) => u === '/api/chat')).toHaveLength(2)
  })

  it('onopen marks the stream live', async () => {
    mockFetch({ 'POST /api/chat': ROUTE })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.send('hi', io()))
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    expect(result.current.state.streamStatus).toBe('connecting')
    act(() => FakeEventSource.instances[0].open())
    expect(result.current.state.streamStatus).toBe('live')
  })

  it('a switch closes the old stream at once and ignores its late events', async () => {
    let n = 0
    mockFetch({
      'POST /api/chat': () => ({ body: { ...ROUTE, session_id: n++ ? 'BBBBBBBB' : 'AAAAAAAA' } }),
    })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.send('a', io()))
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    const old = FakeEventSource.instances[0]
    await act(() => result.current.send('b', io()))
    expect(old.closed).toBe(true)
    const before = result.current.state.blocks.length
    act(() => old.emit('reply.final', { text: 'stale', meta: {} }))
    act(() => old.emit('session.status', { new: 'idle' }))
    expect(result.current.state.blocks).toHaveLength(before)
    expect(result.current.state.sessionState).toBe('agent_running')
  })
})

describe('useChatSession — pinned session survives navigation', () => {
  const SESSION_ANSWER = {
    command: 'session',
    ok: true,
    text: 'resumed session BBBBBBBB — T (idle)',
    session_id: 'BBBBBBBB',
    new_session: false,
    data: { state: 'idle' },
  }

  it('a successful /session stores the pinned id in sessionStorage', async () => {
    mockFetch({ 'POST /api/chat': SESSION_ANSWER, '/api/session/BBBBBBBB?tail=500': { events: [] } })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.continueSession('BBBBBBBB'))
    expect(sessionStorage.getItem('bob.chatSession')).toBe('BBBBBBBB')
  })

  it('the first chat answer pinning a session stores it', async () => {
    mockFetch({ 'POST /api/chat': ROUTE })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.send('hi', io()))
    await waitFor(() => expect(sessionStorage.getItem('bob.chatSession')).toBe('AAAAAAAA'))
  })

  it('mounting with a stored id replays it and opens its stream without POSTing', async () => {
    sessionStorage.setItem('bob.chatSession', 'BBBBBBBB')
    const fetchFn = mockFetch({
      '/api/session/BBBBBBBB?tail=500': {
        session_id: 'BBBBBBBB',
        title: 'T',
        state: 'agent_running',
        events: [{ kind: 'user', ts: '2026-12-01T08:00:00Z', data: { text: 'old q' } }],
        pipeline: null,
        run: null,
      },
    })
    const { result } = renderHook(() => useChatSession())
    await waitFor(() => expect(result.current.state.sessionId).toBe('BBBBBBBB'))
    await waitFor(() => expect(result.current.locked).toBe(false))
    expect(result.current.state.sessionState).toBe('agent_running')
    expect(lines(result)).toEqual([
      '[harness] resumed session BBBBBBBB — T (agent_running)',
      '[you] old q',
    ])
    expect(fetchFn.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false)
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    expect(FakeEventSource.instances[0].url).toBe('/api/chat/stream?session_id=BBBBBBBB')
    expect(sessionStorage.getItem('bob.chatSession')).toBe('BBBBBBBB')
  })

  it('a 404 on restore forgets the stored id and pins nothing', async () => {
    sessionStorage.setItem('bob.chatSession', 'BBBBBBBB')
    const fetchFn = mockFetch({})
    const { result } = renderHook(() => useChatSession())
    await waitFor(() => expect(fetchFn).toHaveBeenCalled())
    await waitFor(() => expect(sessionStorage.getItem('bob.chatSession')).toBeNull())
    expect(result.current.state.sessionId).toBeNull()
    expect(result.current.state.blocks).toEqual([])
    expect(result.current.locked).toBe(false)
  })

  it('/new forgets the stored id', async () => {
    let n = 0
    mockFetch({
      'POST /api/chat': () =>
        n++ === 0
          ? { body: ROUTE }
          : { body: { command: 'new', ok: true, text: 'new conversation', session_id: null, new_session: true, data: {} } },
    })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.send('hi', io()))
    await waitFor(() => expect(sessionStorage.getItem('bob.chatSession')).toBe('AAAAAAAA'))
    await act(() => result.current.newChat())
    expect(sessionStorage.getItem('bob.chatSession')).toBeNull()
  })
})

describe('useChatSession — running sessions', () => {
  const RUN = {
    agent: 'opencode',
    pipeline: 'coding',
    surface: 'web',
    started_at: '2026-12-04T10:00:00Z',
    elapsed_s: 240,
    last_status: null,
    queued: 0,
    owned: true,
  }
  const BUSY_ANSWER = {
    command: 'session',
    ok: true,
    text: 'resumed session BBBBBBBB — T (agent_running)\nagent running: opencode for 4m',
    session_id: 'BBBBBBBB',
    new_session: false,
    data: { state: 'agent_running', run: RUN },
  }

  afterEach(() => {
    vi.useRealTimers()
  })

  it('a 409 shows the server detail, not "request failed: 409"', async () => {
    mockFetch({
      'POST /api/chat': () => ({
        status: 409,
        body: { detail: 'session busy: agent_running (run owned by the task loop/scheduler)' },
      }),
    })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.send('x', io()))
    expect(lines(result).at(-1)).toBe('[error] session busy: agent_running (run owned by the task loop/scheduler)')
  })

  it('resuming a running session keeps its run and the prompt stays usable', async () => {
    mockFetch({
      'POST /api/chat': BUSY_ANSWER,
      '/api/session/BBBBBBBB?tail=500': { events: [{ kind: 'user', data: { text: 'build it' } }] },
    })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.continueSession('BBBBBBBB'))
    expect(result.current.state.run).toMatchObject({ agent: 'opencode', elapsed_s: 240 })
    expect(result.current.locked).toBe(false)
    expect(lines(result)).toEqual([
      '[harness] resumed session BBBBBBBB — T (agent_running)',
      '[you] build it',
    ])
  })

  it('a message to the running session shows the queued notice', async () => {
    let n = 0
    mockFetch({
      'POST /api/chat': () =>
        n++ === 0 ? { body: BUSY_ANSWER } : { body: { queued: true, position: 1, session_id: 'BBBBBBBB' } },
      '/api/session/BBBBBBBB?tail=500': { events: [] },
    })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.continueSession('BBBBBBBB'))
    await act(() => result.current.send('also add tests', io()))
    expect(lines(result).slice(-2)).toEqual([
      '[you] also add tests',
      '[harness] queued (1) — runs when the current agent run finishes',
    ])
  })

  it('stop() posts /stop for the pinned session without echoing it', async () => {
    let n = 0
    const fetchFn = mockFetch({
      'POST /api/chat': () =>
        n++ === 0
          ? { body: BUSY_ANSWER }
          : {
              body: {
                command: 'stop',
                ok: true,
                text: 'stopped the running agent in session BBBBBBBB',
                session_id: 'BBBBBBBB',
                new_session: false,
                data: {},
              },
            },
      '/api/session/BBBBBBBB?tail=500': { events: [] },
    })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.continueSession('BBBBBBBB'))
    await act(() => result.current.stop())
    expect(JSON.parse(String(fetchFn.mock.calls.at(-1)?.[1]?.body))).toEqual({
      text: '/stop',
      session_id: 'BBBBBBBB',
    })
    expect(lines(result).at(-1)).toBe('[harness] stopped the running agent in session BBBBBBBB')
    expect(lines(result)).not.toContain('[you] /stop')
  })

  it('the mount restore carries the run snapshot', async () => {
    sessionStorage.setItem('bob.chatSession', 'BBBBBBBB')
    mockFetch({
      '/api/session/BBBBBBBB?tail=500': { session_id: 'BBBBBBBB', title: 'T', state: 'agent_running', events: [], run: RUN },
    })
    const { result } = renderHook(() => useChatSession())
    await waitFor(() => expect(result.current.state.run).toMatchObject({ agent: 'opencode' }))
  })

  it('polls /api/session/<id>?tail=1 every 15s while the run has no status, until it ends', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    let state = 'agent_running'
    let lastStatus: string | null = null
    const fetchFn = mockFetch({
      'POST /api/chat': BUSY_ANSWER,
      '/api/session/BBBBBBBB?tail=500': { events: [] },
      '/api/session/BBBBBBBB?tail=1': () => ({
        body: {
          session_id: 'BBBBBBBB',
          state,
          events: [],
          run: state === 'idle' ? null : { ...RUN, elapsed_s: 600, last_status: lastStatus },
        },
      }),
    })
    const polls = () => fetchFn.mock.calls.filter(([u]) => u === '/api/session/BBBBBBBB?tail=1').length
    const { result, unmount } = renderHook(() => useChatSession())
    await act(() => result.current.continueSession('BBBBBBBB'))
    expect(polls()).toBe(0)
    await act(async () => {
      vi.advanceTimersByTime(15_000)
    })
    await waitFor(() => expect(polls()).toBe(1))
    await waitFor(() => expect(result.current.state.run?.elapsed_s).toBe(600))
    state = 'idle'
    await act(async () => {
      vi.advanceTimersByTime(15_000)
    })
    await waitFor(() => expect(result.current.state.run).toBeNull())
    expect(result.current.state.sessionState).toBe('idle')
    await act(async () => {
      vi.advanceTimersByTime(60_000)
    })
    expect(polls()).toBe(2) // stopped once idle
    lastStatus = 'x'
    unmount()
  })

  it('a session that turns busy without a known run fetches its snapshot right away', async () => {
    const fetchFn = mockFetch({
      'POST /api/chat': ROUTE,
      '/api/session/AAAAAAAA?tail=1': {
        session_id: 'AAAAAAAA',
        state: 'routing',
        events: [],
        run: { ...RUN, agent: null, pipeline: null, elapsed_s: 1 },
      },
    })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.send('hi', io()))
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    const es = FakeEventSource.instances[0]
    act(() => es.emit('session.status', { new: 'idle' }))
    expect(result.current.state.run).toBeNull()
    act(() => es.emit('session.status', { new: 'routing' })) // a queued follow-up turn starts
    await waitFor(() =>
      expect(fetchFn.mock.calls.some(([u]) => u === '/api/session/AAAAAAAA?tail=1')).toBe(true),
    )
    await waitFor(() => expect(result.current.state.run).toMatchObject({ agent: null, elapsed_s: 1 }))
  })
})

describe('useChatSession — run snapshot refresh', () => {
  const RUN = {
    agent: 'opencode', pipeline: null, surface: 'web', started_at: null,
    elapsed_s: 5, last_status: '[status] step 1', queued: 0, owned: true,
  }
  const ANSWER = {
    command: 'session', ok: true, text: 'resumed session BBBBBBBB — T (agent_running)',
    session_id: 'BBBBBBBB', new_session: false, data: { state: 'agent_running', run: RUN },
  }

  afterEach(() => {
    vi.useRealTimers()
  })

  it('keeps polling while running even after a status line (a lost final cannot leave the banner up)', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    const fetchFn = mockFetch({
      'POST /api/chat': ANSWER,
      '/api/session/BBBBBBBB?tail=500': { events: [] },
      '/api/session/BBBBBBBB?tail=1': { session_id: 'BBBBBBBB', state: 'idle', events: [], run: null },
    })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.continueSession('BBBBBBBB'))
    expect(result.current.state.run?.last_status).toBe('[status] step 1')
    await act(async () => {
      vi.advanceTimersByTime(15_000)
    })
    await waitFor(() => expect(result.current.state.run).toBeNull())
    expect(fetchFn.mock.calls.some(([u]) => u === '/api/session/BBBBBBBB?tail=1')).toBe(true)
  })

  it('a synthetic task-loop run is polled on the interval only (no refresh loop)', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    const SYNTH = {
      agent: null, pipeline: null, surface: null, started_at: null,
      elapsed_s: null, last_status: null, queued: 0, owned: false,
    }
    const fetchFn = mockFetch({
      'POST /api/chat': { ...ANSWER, data: { state: 'agent_running', run: null } },
      '/api/session/BBBBBBBB?tail=500': { events: [] },
      '/api/session/BBBBBBBB?tail=1': { session_id: 'BBBBBBBB', state: 'agent_running', events: [], run: SYNTH },
    })
    const polls = () => fetchFn.mock.calls.filter(([u]) => u === '/api/session/BBBBBBBB?tail=1').length
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.continueSession('BBBBBBBB'))
    // busy without a snapshot: one immediate fetch, which brings the synthetic run
    await waitFor(() => expect(result.current.state.run).toEqual(SYNTH))
    expect(polls()).toBe(1)
    await act(async () => {
      await Promise.resolve()
    })
    expect(polls()).toBe(1)
    await act(async () => {
      vi.advanceTimersByTime(15_000)
    })
    await waitFor(() => expect(polls()).toBe(2))
    expect(result.current.state.run).toEqual(SYNTH)
  })

  it('refreshes the snapshot when the stream reconnects', async () => {
    const fetchFn = mockFetch({
      'POST /api/chat': ANSWER,
      '/api/session/BBBBBBBB?tail=500': { events: [] },
      '/api/session/BBBBBBBB?tail=1': { session_id: 'BBBBBBBB', state: 'idle', events: [], run: null },
    })
    const { result } = renderHook(() => useChatSession())
    await act(() => result.current.continueSession('BBBBBBBB'))
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    const es = FakeEventSource.instances[0]
    const polls = () => fetchFn.mock.calls.filter(([u]) => u === '/api/session/BBBBBBBB?tail=1').length
    act(() => es.open())
    expect(polls()).toBe(0) // the first open is not a reconnect
    act(() => es.fail(FakeEventSource.CONNECTING))
    act(() => es.open())
    await waitFor(() => expect(polls()).toBe(1))
    await waitFor(() => expect(result.current.state.run).toBeNull())
  })
})
