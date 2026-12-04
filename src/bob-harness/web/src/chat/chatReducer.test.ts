import { describe, expect, it } from 'vitest'
import {
  type ChatAction,
  type ChatState,
  STREAM_INTERRUPTED,
  chatReducer,
  initialChatState,
} from './chatReducer'

const TS = '2026-12-03T10:11:12Z'

function run(actions: ChatAction[], state: ChatState = initialChatState): ChatState {
  return actions.reduce(chatReducer, state)
}

/** `[tag] body` per block, in order. */
function lines(state: ChatState): string[] {
  return state.blocks.map((b) => `${b.tag} ${b.body}`.trimEnd())
}

function types(state: ChatState): string[] {
  return state.blocks.map((b) => b.type)
}

const route = (extra: Record<string, unknown> = {}) => ({
  type: 'chatAnswered' as const,
  json: {
    session_id: 'AAAAAAAA',
    state: 'agent_running',
    route: { agent: 'hermes', task_title: 'Casual greeting' },
    fallback: false,
    ...extra,
  },
})
const chunk = (text: string, source = 'agent'): ChatAction => ({
  type: 'chunk',
  payload: { text, source },
})
const final = (text: string, meta: Record<string, unknown> = {}): ChatAction => ({
  type: 'final',
  payload: { text, meta },
})
const command = (json: Record<string, unknown>): ChatAction => ({
  type: 'chatAnswered',
  json: { ok: true, session_id: null, new_session: false, data: {}, ...json },
})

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

describe('chatReducer — user turns', () => {
  it('a send renders a [you] block with the text and timestamp', () => {
    const s = run([{ type: 'userSent', text: 'hi bob', ts: TS }])
    expect(s.blocks).toHaveLength(1)
    expect(s.blocks[0]).toMatchObject({ type: 'user', tag: '[you]', body: 'hi bob', ts: TS })
  })

  it('a non-command send retires a non-empty streaming block into a [harness] notice', () => {
    const s = run([
      { type: 'userSent', text: 'one' },
      route(),
      chunk('partial'),
      { type: 'sessionStatus', state: 'idle' }, // the run ended, its final was lost
      { type: 'userSent', text: 'two' },
    ])
    expect(types(s)).toEqual(['user', 'router', 'harness', 'user'])
    expect(s.blocks[2].body).toBe(STREAM_INTERRUPTED)
    expect(STREAM_INTERRUPTED).toBe(
      '(stream interrupted — reply not received; see /session history)',
    )
  })

  it('a send removes an empty streaming block', () => {
    const s = run([
      { type: 'userSent', text: 'one' },
      route(),
      chunk(''),
      chunk(''),
      { type: 'sessionStatus', state: 'idle' },
    ])
    // an empty chunk still feeds the block ("\n"): build an empty one directly
    const empty: ChatState = {
      ...s,
      blocks: s.blocks.map((b) => (b.type === 'streaming' ? { ...b, body: '' } : b)),
    }
    expect(types(chatReducer(empty, { type: 'userSent', text: 'two' }))).toEqual([
      'user',
      'router',
      'user',
    ])
  })

  it('a / command does not retire the streaming block', () => {
    const s = run([
      { type: 'userSent', text: 'one' },
      route(),
      chunk('partial'),
      { type: 'userSent', text: '/sessions' },
    ])
    expect(types(s)).toEqual(['user', 'router', 'streaming', 'user'])
  })
})

describe('chatReducer — route answer', () => {
  it('pins the session, opens the stream and renders [routed to hermes] <title>', () => {
    const s = run([{ type: 'userSent', text: 'hi' }, route()])
    expect(lines(s)).toEqual(['[you] hi', '[routed to hermes] Casual greeting'])
    expect(s.sessionId).toBe('AAAAAAAA')
    expect(s.sessionState).toBe('agent_running')
    expect(s.streamStatus).toBe('connecting')
  })

  it('goes right after its own [you] block even when SSE blocks arrived first', () => {
    const s = run([
      { type: 'userSent', text: 'one' },
      route(),
      final('first'),
      { type: 'userSent', text: 'two' },
      chunk('[tool] search'),
      final('second'),
      route({ route: { agent: 'hermes', task_title: 'Second' } }),
    ])
    expect(lines(s)).toEqual([
      '[you] one',
      '[routed to hermes] Casual greeting',
      '[response] first',
      '[you] two',
      '[routed to hermes] Second',
      '[tool] search',
      '[response] second',
    ])
  })

  it('appends a pipeline suffix', () => {
    const s = run([
      { type: 'userSent', text: 'x' },
      route({ route: { agent: 'opencode', task_title: 'Build', pipeline: 'coding' } }),
    ])
    expect(lines(s)[1]).toBe('[routed to opencode] Build [pipeline coding]')
  })

  it('a non-string command field is still a route answer', () => {
    const s = run([{ type: 'userSent', text: 'x' }, route({ command: undefined })])
    expect(lines(s)[1]).toBe('[routed to hermes] Casual greeting')
    expect(s.sessionId).toBe('AAAAAAAA')
  })

  it('unknown agent renders as ?', () => {
    const s = run([{ type: 'userSent', text: 'x' }, route({ route: { task_title: 'T' } })])
    expect(s.blocks[1].tag).toBe('[routed to ?]')
  })

  it('fallback shows the banner and a notice right after the route line', () => {
    const s = run([
      { type: 'userSent', text: 'one' },
      final('early'),
      route({ fallback: true }),
    ])
    expect(s.fallbackBanner).toBe(true)
    expect(lines(s)).toEqual([
      '[you] one',
      '[routed to hermes] Casual greeting',
      '[harness] routed by fallback rules',
      '[response] early',
    ])
    expect(chatReducer(s, { type: 'bannerDismissed' }).fallbackBanner).toBe(false)
  })

  it('a new session id retires the old streaming block; the same id does not', () => {
    const base = run([{ type: 'userSent', text: 'a' }, route(), chunk('x')])
    const same = chatReducer(base, { type: 'chatAnswered', json: route().json })
    expect(types(same)).toContain('streaming')
    const other = chatReducer(base, {
      type: 'chatAnswered',
      json: { ...route().json, session_id: 'BBBBBBBB' },
    })
    expect(types(other)).not.toContain('streaming')
    expect(other.sessionId).toBe('BBBBBBBB')
  })
})

describe('chatReducer — stream chunks', () => {
  const base = run([{ type: 'userSent', text: 'hi' }, route()])

  it('ignores router chunks', () => {
    expect(chatReducer(base, chunk('[routed to hermes] x', 'router')).blocks).toEqual(base.blocks)
  })

  it('system chunks only show the banner', () => {
    const s = chatReducer(base, chunk('routed by fallback rules', 'system'))
    expect(s.blocks).toEqual(base.blocks)
    expect(s.fallbackBanner).toBe(true)
  })

  it('status chunks become [status] blocks without the prefix', () => {
    const s = chatReducer(base, chunk('[status] phase plan finished in 5s', 'status'))
    expect(s.blocks.at(-1)).toMatchObject({
      type: 'status',
      tag: '[status]',
      body: 'phase plan finished in 5s',
    })
  })

  it('[tool] lines become [tool] blocks', () => {
    const s = chatReducer(base, chunk('[tool] web_search'))
    expect(lines(s).at(-1)).toBe('[tool] web_search')
  })

  it('other text accumulates in ONE streaming block', () => {
    const s = run([chunk('a'), chunk('b')], base)
    const streaming = s.blocks.filter((b) => b.type === 'streaming')
    expect(streaming).toHaveLength(1)
    expect(streaming[0]).toMatchObject({ tag: '[…]', body: 'a\nb\n' })
    expect(s.streamStatus).toBe('live')
  })
})

describe('chatReducer — finals', () => {
  const base = run([{ type: 'userSent', text: 'hi' }, route(), chunk('Yo')])

  it('replaces the streaming block with [tool]s, [response] and [info]', () => {
    const s = chatReducer(
      base,
      final('Yo\nfooter', { activity: ['t1', 't2'], response: 'Yo', info: 'footer' }),
    )
    expect(lines(s).slice(2)).toEqual(['[tool] t1', '[tool] t2', '[response] Yo', '[info] footer'])
  })

  it('uses the text when meta.response is absent', () => {
    expect(lines(chatReducer(base, final('plain'))).at(-1)).toBe('[response] plain')
  })

  it('an empty reply is visible', () => {
    expect(lines(chatReducer(base, final(''))).at(-1)).toBe('[response] (empty reply)')
    expect(lines(chatReducer(base, final('', { response: '' }))).at(-1)).toBe(
      '[response] (empty reply)',
    )
  })

  it('info only: no empty-reply block', () => {
    expect(lines(chatReducer(base, final('', { response: '', info: 'f' }))).slice(2)).toEqual([
      '[info] f',
    ])
  })

  it('a failed run is an [error]', () => {
    const s = chatReducer(base, final('boom', { failed: true }))
    expect(lines(s).slice(2)).toEqual(['[error] boom'])
  })
})

describe('chatReducer — harness commands', () => {
  it('ok → [harness], !ok → [error], session unchanged', () => {
    const s = run([
      { type: 'userSent', text: '/help' },
      command({ command: 'help', text: 'commands:\n/help' }),
      { type: 'userSent', text: '/foo' },
      command({ command: 'foo', ok: false, text: 'unknown command /foo' }),
    ])
    expect(lines(s)).toEqual([
      '[you] /help',
      '[harness] commands:\n/help',
      '[you] /foo',
      '[error] unknown command /foo',
    ])
    expect(s.sessionId).toBeNull()
  })

  it('new_session unpins and retires the streaming block', () => {
    const s = run([
      { type: 'userSent', text: 'hi' },
      route(),
      chunk('partial'),
      { type: 'userSent', text: '/new' },
      command({ command: 'new', text: 'new conversation', new_session: true }),
    ])
    expect(s.sessionId).toBeNull()
    expect(s.sessionState).toBeNull()
    expect(s.streamStatus).toBe('off')
    expect(types(s)).not.toContain('streaming')
    expect(lines(s)).toContain(`[harness] ${STREAM_INTERRUPTED}`)
    expect(lines(s).at(-1)).toBe('[harness] new conversation')
  })

  it('a /session switch clears the log, shows the first line and starts a replay', () => {
    const s = run([
      { type: 'userSent', text: 'old' },
      route(),
      { type: 'userSent', text: '/session BBBBBBBB' },
      command({
        command: 'session',
        text: 'resumed session BBBBBBBB — T (idle)\nmore',
        session_id: 'BBBBBBBB',
      }),
    ])
    expect(lines(s)).toEqual(['[harness] resumed session BBBBBBBB — T (idle)'])
    expect(s.replaying).toBe(true)
    expect(s.sessionId).toBe('BBBBBBBB')
    expect(s.streamStatus).toBe('connecting')
  })

  it('a refused /session is an [error] and changes nothing', () => {
    const s = run([
      command({ command: 'session', ok: false, text: 'unknown session: BBBBBBBB', session_id: null }),
    ])
    expect(lines(s)).toEqual(['[error] unknown session: BBBBBBBB'])
    expect(s.replaying).toBe(false)
    expect(s.run).toBeNull()
  })

  it('resuming a busy session pins it and keeps its run snapshot', () => {
    const s = run([
      command({
        command: 'session',
        text: 'resumed session BBBBBBBB — T (agent_running)\nagent running: opencode for 4m',
        session_id: 'BBBBBBBB',
        data: { state: 'agent_running', run: RUN },
      }),
    ])
    expect(lines(s)).toEqual(['[harness] resumed session BBBBBBBB — T (agent_running)'])
    expect(s.sessionId).toBe('BBBBBBBB')
    expect(s.sessionState).toBe('agent_running')
    expect(s.run).toEqual(RUN)
  })

  it('replayLoaded inserts typed history after the header, before live blocks', () => {
    const switched = run([
      command({ command: 'session', text: 'resumed session BBBBBBBB', session_id: 'BBBBBBBB' }),
      { type: 'userSent', text: 'live' },
    ])
    const s = chatReducer(switched, {
      type: 'replayLoaded',
      events: [
        { kind: 'user', ts: '2026-12-01T08:00:01Z', data: { text: 'old q' } },
        { kind: 'router', ts: '2026-12-01T08:00:02Z', data: { agent: 'hermes', task_title: 'T', pipeline: 'research' } },
        { kind: 'system', ts: '2026-12-01T08:00:03Z', data: { source: 'status', note: '[status] step' } },
        { kind: 'system', ts: '2026-12-01T08:00:03Z', data: { note: 'other' } },
        { kind: 'state', ts: '2026-12-01T08:00:03Z', data: {} },
        { kind: 'agent_final', ts: '2026-12-01T08:00:04Z', data: { text: 'a', meta: { response: 'a', info: 'f' } } },
      ],
    })
    expect(lines(s)).toEqual([
      '[harness] resumed session BBBBBBBB',
      '[you] old q',
      '[routed to hermes] T [pipeline research]',
      '[status] step',
      '[response] a',
      '[info] f',
      '[you] live',
    ])
    expect(s.blocks[1].ts).toBe('2026-12-01T08:00:01Z')
    expect(s.replaying).toBe(false)
  })

  it('replayFailed shows the error and unlocks', () => {
    const s = run([
      command({ command: 'session', text: 'resumed session B', session_id: 'BBBBBBBB' }),
      { type: 'replayFailed', message: '500' },
    ])
    expect(lines(s).at(-1)).toBe('[error] history unavailable: 500')
    expect(s.replaying).toBe(false)
  })
})

describe('chatReducer — misc', () => {
  it('requestFailed renders an [error]', () => {
    expect(lines(run([{ type: 'requestFailed', status: 500 }]))).toEqual([
      '[error] request failed: 500',
    ])
    expect(lines(run([{ type: 'requestFailed', status: 'network' }]))).toEqual([
      '[error] request failed: network',
    ])
  })

  it('sessionStatus and streamState update the header state only', () => {
    const s = run([
      { type: 'userSent', text: 'hi' },
      route(),
      { type: 'sessionStatus', state: 'idle' },
      { type: 'streamState', status: 'alive' },
    ])
    expect(s.sessionState).toBe('idle')
    expect(s.streamStatus).toBe('alive')
    expect(s.blocks).toHaveLength(2)
  })

  it('reset returns the initial state', () => {
    expect(run([{ type: 'userSent', text: 'hi' }, route(), { type: 'reset' }])).toEqual(
      initialChatState,
    )
  })

  it('block ids are unique', () => {
    const s = run([
      { type: 'userSent', text: 'a' },
      route(),
      final('x', { info: 'i' }),
      { type: 'userSent', text: 'b' },
    ])
    expect(new Set(s.blocks.map((b) => b.id)).size).toBe(s.blocks.length)
  })
})

describe('chatReducer — running sessions', () => {
  it('a send while the run is live keeps its streaming block (the message is queued)', () => {
    const s = run([{ type: 'userSent', text: 'one' }, route(), chunk('partial'), { type: 'userSent', text: 'two' }])
    expect(types(s)).toEqual(['user', 'router', 'streaming', 'user'])
  })

  const resumed = (extra: Record<string, unknown> = {}) =>
    command({
      command: 'session',
      text: 'resumed session BBBBBBBB — T (agent_running)',
      session_id: 'BBBBBBBB',
      data: { state: 'agent_running', run: { ...RUN, ...extra } },
    })

  it('records when the snapshot was received (banner clock)', () => {
    const s = chatReducer(initialChatState, { ...resumed(), at: 5000 } as ChatAction)
    expect(s.runReceivedAt).toBe(5000)
  })

  it('a route answer of a running turn starts a fresh run snapshot', () => {
    const s = run([{ type: 'userSent', text: 'hi' }, route({ route: { agent: 'hermes', task_title: 'x', pipeline: 'research' } })])
    expect(s.run).toMatchObject({ agent: 'hermes', pipeline: 'research', elapsed_s: 0, last_status: null, owned: true })
  })

  it('sessionStatus to a non-busy state clears the run; a busy one keeps it', () => {
    const busy = run([resumed(), { type: 'sessionStatus', state: 'relaying' }])
    expect(busy.run).not.toBeNull()
    expect(run([{ type: 'sessionStatus', state: 'idle' }], busy).run).toBeNull()
    expect(run([{ type: 'sessionStatus', state: 'failed' }], busy).run).toBeNull()
  })

  it('a status chunk updates run.last_status', () => {
    const s = run([resumed(), chunk('[status] step 2/5', 'status')])
    expect(s.run?.last_status).toBe('[status] step 2/5')
    expect(lines(s).at(-1)).toBe('[status] step 2/5')
  })

  it('a queued answer appends the queued notice and keeps the streaming block', () => {
    const s = run([
      resumed(),
      chunk('partial'),
      { type: 'userSent', text: 'also do y' },
      { type: 'chatAnswered', json: { queued: true, position: 2, session_id: 'BBBBBBBB' } },
    ])
    expect(lines(s).slice(-2)).toEqual([
      '[you] also do y',
      '[harness] queued (2) — runs when the current agent run finishes',
    ])
    expect(types(s)).toContain('streaming')
    expect(s.pendingUserId).toBeNull()
    expect(s.run?.queued).toBe(2)
  })

  it('the queued system chunk is not shown again and raises no fallback banner', () => {
    const s = run([
      resumed(),
      chunk('queued (1) — runs when the current agent run finishes · /stop to interrupt', 'system'),
    ])
    expect(s.fallbackBanner).toBe(false)
    expect(lines(s)).toEqual(['[harness] resumed session BBBBBBBB — T (agent_running)'])
  })

  it('other system notes become [harness] blocks', () => {
    const s = run([
      resumed(),
      chunk('[harness] dropped 1 queued message(s) — the run did not end cleanly', 'system'),
    ])
    expect(lines(s).at(-1)).toBe('[harness] dropped 1 queued message(s) — the run did not end cleanly')
    expect(s.fallbackBanner).toBe(false)
  })

  it('a stopped final clears the run and renders as a neutral [stopped] block', () => {
    const s = run([resumed(), final('[stopped] stopped by user', { failed: true, stopped: true })])
    expect(s.run).toBeNull()
    expect(lines(s).at(-1)).toBe('[stopped] stopped by user')
    expect(s.blocks.at(-1)?.type).toBe('stopped')
    expect(types(s)).not.toContain('error')
  })

  it('a replayed stopped final is the same neutral block', () => {
    const s = run([
      command({ command: 'session', text: 'resumed session BBBBBBBB', session_id: 'BBBBBBBB' }),
      {
        type: 'replayLoaded',
        events: [{ kind: 'agent_final', data: { text: '[stopped] stopped by user', meta: { failed: true, stopped: true } } }],
      },
    ])
    expect(lines(s).at(-1)).toBe('[stopped] stopped by user')
    expect(s.blocks.at(-1)?.type).toBe('stopped')
  })

  it('runRefreshed replaces the snapshot of the pinned session only', () => {
    const base = run([resumed()])
    const fresh = { ...RUN, elapsed_s: 900, last_status: '[status] late' }
    const s = chatReducer(base, { type: 'runRefreshed', sessionId: 'BBBBBBBB', sessionState: 'agent_running', run: fresh, at: 7 })
    expect(s.run).toEqual(fresh)
    expect(s.runReceivedAt).toBe(7)
    const other = chatReducer(base, { type: 'runRefreshed', sessionId: 'CCCCCCCC', sessionState: 'idle', run: null })
    expect(other.run).toEqual(base.run)
    const idle = chatReducer(base, { type: 'runRefreshed', sessionId: 'BBBBBBBB', sessionState: 'idle', run: null })
    expect(idle.run).toBeNull()
    expect(idle.sessionState).toBe('idle')
  })

  it('a task-loop/scheduler run (owned false, no start time) keeps elapsed_s null', () => {
    const base = run([resumed()])
    const synthetic = {
      agent: null, pipeline: null, surface: null, started_at: null,
      elapsed_s: null, last_status: null, queued: 0, owned: false,
    }
    const s = chatReducer(base, { type: 'runRefreshed', sessionId: 'BBBBBBBB', sessionState: 'agent_running', run: synthetic, at: 3 })
    expect(s.run).toEqual(synthetic)
  })

  it('restored carries the run snapshot', () => {
    const s = chatReducer(initialChatState, {
      type: 'restored',
      sessionId: 'BBBBBBBB',
      sessionState: 'agent_running',
      title: 'T',
      run: RUN,
    })
    expect(s.run).toEqual(RUN)
  })

  it('/new clears the run', () => {
    const s = run([
      resumed(),
      command({ command: 'new', text: 'new conversation', new_session: true }),
    ])
    expect(s.run).toBeNull()
  })

  it('requestFailed shows the server detail when there is one', () => {
    const s = run([
      { type: 'requestFailed', status: 409, detail: 'session busy: agent_running (run owned by the task loop/scheduler)' },
    ])
    expect(lines(s)).toEqual(['[error] session busy: agent_running (run owned by the task loop/scheduler)'])
  })
})
