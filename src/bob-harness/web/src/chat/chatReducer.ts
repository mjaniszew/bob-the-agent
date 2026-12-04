/**
 * Pure chat-log state machine (task 28 D6): a port of the typed-block logic
 * of the removed htmx page (gateway/ui.py renderMsg / renderFinal /
 * renderRoute / replayEvent / retireStreaming). No DOM, no fetch.
 *
 * - The route line is single-sourced from the `POST /api/chat` answer and
 *   goes right after its turn's `[you]` block (SSE blocks may already be
 *   showing); the SSE `router` chunk is ignored.
 * - A fallback answer shows the banner and ONE `[harness] routed by fallback
 *   rules` block right after the route line; an SSE `system` chunk only
 *   (re)shows the banner.
 * - Agent text feeds ONE transient `[…]` streaming block that the final
 *   replaces; a leftover one is retired (non-empty → `[harness]` "stream
 *   interrupted" notice, empty → removed) when a new turn starts or the
 *   stream is replaced.
 * - A successful `/session` switch clears the log, shows the command's first
 *   line and replays the history right after it (`replayLoaded`); live
 *   blocks that arrived meanwhile stay after the history.
 * - A running session (fix-blocked-sessions) carries a `run` snapshot (from
 *   `/session`, the mount restore, a poll, or synthesized from this page's
 *   own route answer): status ticks update its `last_status`, a non-busy
 *   session state or a stopped final clears it. A message sent while it runs
 *   is queued by the server and answered with a `[harness] queued (n)` line.
 */

export type BlockType =
  | 'user'
  | 'router'
  | 'response'
  | 'info'
  | 'tool'
  | 'status'
  | 'harness'
  | 'error'
  | 'stopped'
  | 'streaming'

export interface Block {
  id: number
  type: BlockType
  tag: string
  body: string
  /** ISO time (browser arrival time live, transcript `ts` on replay). */
  ts: string
}

/** Session states of a run in flight (the status line shows "working"). */
export const BUSY_SESSION_STATES: ReadonlySet<string> = new Set(['routing', 'agent_running', 'relaying'])

/** A live agent run (`RunRegistry` snapshot / `run.json`). */
export interface RunSnapshot {
  agent: string | null
  pipeline: string | null
  surface?: string | null
  started_at?: string | null
  /** null: start time unknown (a task-loop/scheduler run). */
  elapsed_s: number | null
  last_status: string | null
  queued?: number
  /** false: owned by the task loop/scheduler (not stoppable, not queueable). */
  owned?: boolean
}

export type StreamStatus = 'off' | 'connecting' | 'live' | 'alive' | 'interrupted' | 'closed'

export interface ChatState {
  blocks: Block[]
  sessionId: string | null
  streamStatus: StreamStatus
  sessionState: string | null
  fallbackBanner: boolean
  replaying: boolean
  /** The live turn's `[you]` block: its route line goes right after it. */
  pendingUserId: number | null
  /** The `/session` header the history replay is inserted after. */
  replayAnchorId: number | null
  nextId: number
  /** The pinned session's live run (null: none known / not running). */
  run: RunSnapshot | null
  /** `performance.now()` when `run` was received (elapsed = elapsed_s + delta). */
  runReceivedAt: number
}

export interface StreamPayload {
  text?: string | null
  source?: string | null
  meta?: Record<string, unknown> | null
}

export interface TranscriptEvent {
  kind: string
  ts?: string
  data?: Record<string, unknown> | null
}

/** `POST /api/chat` JSON: a route answer or a harness command answer. */
export type ChatAnswer = Record<string, unknown>

export type ChatAction =
  | { type: 'userSent'; text: string; ts?: string }
  | { type: 'chatAnswered'; json: ChatAnswer; ts?: string; at?: number }
  | { type: 'chunk'; payload: StreamPayload; ts?: string }
  | { type: 'final'; payload: StreamPayload; ts?: string }
  | { type: 'sessionStatus'; state: string }
  | { type: 'streamState'; status: StreamStatus }
  | { type: 'replayStarted' }
  | {
      type: 'restored'
      sessionId: string
      sessionState: string | null
      title: string | null
      run?: RunSnapshot | null
      ts?: string
      at?: number
    }
  | { type: 'runRefreshed'; sessionId: string; sessionState: string | null; run: RunSnapshot | null; at?: number }
  | { type: 'replayLoaded'; events: TranscriptEvent[] }
  | { type: 'replayFailed'; message: string; ts?: string }
  | { type: 'requestFailed'; status: number | string; detail?: string; ts?: string }
  | { type: 'reset' }
  | { type: 'bannerDismissed' }

export const STREAM_INTERRUPTED =
  '(stream interrupted — reply not received; see /session history)'

export const initialChatState: ChatState = {
  blocks: [],
  sessionId: null,
  streamStatus: 'off',
  sessionState: null,
  fallbackBanner: false,
  replaying: false,
  pendingUserId: null,
  replayAnchorId: null,
  nextId: 1,
  run: null,
  runReceivedAt: 0,
}

const clock = () => (typeof performance !== 'undefined' ? performance.now() : Date.now())

function asRun(value: unknown): RunSnapshot | null {
  if (!value || typeof value !== 'object') return null
  const raw = value as Record<string, unknown>
  return {
    ...(raw as Partial<RunSnapshot>),
    agent: typeof raw.agent === 'string' ? raw.agent : null,
    pipeline: typeof raw.pipeline === 'string' ? raw.pipeline : null,
    elapsed_s: typeof raw.elapsed_s === 'number' ? raw.elapsed_s : raw.elapsed_s === null ? null : 0,
    last_status: typeof raw.last_status === 'string' ? raw.last_status : null,
  }
}

function withRun(state: ChatState, run: RunSnapshot | null, at: number): ChatState {
  return { ...state, run, runReceivedAt: run ? at : state.runReceivedAt }
}

const isBusy = (sessionState: string | null) =>
  sessionState !== null && BUSY_SESSION_STATES.has(sessionState)

type Draft = Omit<Block, 'id'>

const now = () => new Date().toISOString()

function str(value: unknown): string {
  return value === undefined || value === null ? '' : String(value)
}

/** Insert `draft` at `index` (end when null); returns the new state + id. */
function insert(state: ChatState, draft: Draft, index: number | null = null): [ChatState, number] {
  const block: Block = { ...draft, id: state.nextId }
  const blocks = [...state.blocks]
  blocks.splice(index === null ? blocks.length : index, 0, block)
  return [{ ...state, blocks, nextId: state.nextId + 1 }, block.id]
}

function append(state: ChatState, draft: Draft): ChatState {
  return insert(state, draft)[0]
}

function indexOf(state: ChatState, id: number | null): number {
  return id === null ? -1 : state.blocks.findIndex((b) => b.id === id)
}

function retireStreaming(state: ChatState): ChatState {
  const index = state.blocks.findIndex((b) => b.type === 'streaming')
  if (index < 0) return state
  const streaming = state.blocks[index]
  const blocks = [...state.blocks]
  if (streaming.body) {
    blocks[index] = { ...streaming, type: 'harness', tag: '[harness]', body: STREAM_INTERRUPTED }
  } else {
    blocks.splice(index, 1)
  }
  return { ...state, blocks }
}

function statusBody(text: unknown): string {
  const value = str(text)
  return value.startsWith('[status] ') ? value.slice(9) : value
}

function pipelineTag(pipeline: unknown): string {
  return pipeline ? ` [pipeline ${str(pipeline)}]` : ''
}

function routeDraft(route: Record<string, unknown>, ts: string): Draft {
  return {
    type: 'router',
    tag: `[routed to ${str(route.agent) || '?'}]`,
    body: str(route.task_title) + pipelineTag(route.pipeline),
    ts,
  }
}

/** An agent final: [tool] activity, then [response] and [info] (or [error]). */
function finalDrafts(payload: StreamPayload, ts: string): Draft[] {
  const meta = (payload.meta ?? {}) as Record<string, unknown>
  // A user stop is not a failure: neutral, checked before `failed`.
  if (meta.stopped === true) {
    const text = str(payload.text)
    const body = text.startsWith('[stopped] ') ? text.slice(10) : text || 'stopped by user'
    return [{ type: 'stopped', tag: '[stopped]', body, ts }]
  }
  if (meta.failed) return [{ type: 'error', tag: '[error]', body: str(payload.text), ts }]
  const drafts: Draft[] = []
  const activity = Array.isArray(meta.activity) ? meta.activity : []
  for (const line of activity) drafts.push({ type: 'tool', tag: '[tool]', body: str(line), ts })
  const response =
    meta.response !== undefined && meta.response !== null ? str(meta.response) : str(payload.text)
  const info = str(meta.info)
  if (response) drafts.push({ type: 'response', tag: '[response]', body: response, ts })
  else if (!info) drafts.push({ type: 'response', tag: '[response]', body: '(empty reply)', ts })
  if (info) drafts.push({ type: 'info', tag: '[info]', body: info, ts })
  return drafts
}

/** A transcript event in the live format, stamped with its recorded time. */
function replayDrafts(event: TranscriptEvent): Draft[] {
  const data = (event.data ?? {}) as Record<string, unknown>
  const ts = str(event.ts) || now()
  switch (event.kind) {
    case 'user':
      return [{ type: 'user', tag: '[you]', body: str(data.text), ts }]
    case 'router':
      return [routeDraft(data, ts)]
    case 'agent_final':
      return finalDrafts({ text: str(data.text), meta: data.meta as StreamPayload['meta'] }, ts)
    case 'system':
      return data.source === 'status'
        ? [{ type: 'status', tag: '[status]', body: statusBody(data.note), ts }]
        : []
    default:
      return []
  }
}

/** Pin a (new) session: the previous stream's leftover block is retired. */
function pin(state: ChatState, sessionId: string, sessionState: string | null): ChatState {
  if (sessionId === state.sessionId) {
    return sessionState ? { ...state, sessionState } : state
  }
  return {
    ...retireStreaming(state),
    sessionId,
    sessionState,
    streamStatus: 'connecting',
  }
}

function answerCommand(state: ChatState, json: ChatAnswer, ts: string, at: number): ChatState {
  const ok = json.ok === true
  const text = str(json.text)
  const target = typeof json.session_id === 'string' && json.session_id ? json.session_id : null
  let next = state
  if (ok && json.command === 'session' && target) {
    // The log shows only the target session: cleared, the header, then the
    // replayed history (replayLoaded) right after it.
    const cleared: ChatState = { ...state, blocks: [], pendingUserId: null }
    const [withHeader, headerId] = insert(cleared, {
      type: 'harness',
      tag: '[harness]',
      body: text.split('\n')[0],
      ts,
    })
    next = { ...withHeader, replaying: true, replayAnchorId: headerId }
  } else {
    next = append(state, {
      type: ok ? 'harness' : 'error',
      tag: ok ? '[harness]' : '[error]',
      body: text,
      ts,
    })
  }
  if (json.new_session === true) {
    return {
      ...retireStreaming(next),
      sessionId: null,
      sessionState: null,
      streamStatus: 'off',
      pendingUserId: null,
      run: null,
    }
  }
  if (target) {
    const data = (json.data ?? {}) as Record<string, unknown>
    const pinned = pin(next, target, typeof data.state === 'string' ? data.state : next.sessionState)
    if (ok && json.command === 'session') return withRun(pinned, asRun(data.run), at)
    return pinned
  }
  return next
}

function answerQueued(state: ChatState, json: ChatAnswer, ts: string): ChatState {
  const position = typeof json.position === 'number' ? json.position : null
  const next = append(
    { ...state, pendingUserId: null },
    {
      type: 'harness',
      tag: '[harness]',
      body: `queued${position === null ? '' : ` (${position})`} — runs when the current agent run finishes`,
      ts,
    },
  )
  return next.run && position !== null ? { ...next, run: { ...next.run, queued: position } } : next
}

function answerRoute(state: ChatState, json: ChatAnswer, ts: string, at: number): ChatState {
  const route = (json.route ?? {}) as Record<string, unknown>
  const after = indexOf(state, state.pendingUserId)
  let [next, routeId] = insert(state, routeDraft(route, ts), after >= 0 ? after + 1 : null)
  if (json.fallback === true) {
    next = insert(
      { ...next, fallbackBanner: true },
      { type: 'harness', tag: '[harness]', body: 'routed by fallback rules', ts },
      indexOf(next, routeId) + 1,
    )[0]
  }
  next = { ...next, pendingUserId: null }
  const sid = typeof json.session_id === 'string' && json.session_id ? json.session_id : null
  if (!sid) return next
  const sessionState = typeof json.state === 'string' ? json.state : null
  next = pin(next, sid, sessionState)
  if (!isBusy(sessionState)) return next
  // This page started the run: a fresh snapshot until the server sends one.
  return withRun(
    next,
    {
      agent: route.agent ? str(route.agent) : null,
      pipeline: route.pipeline ? str(route.pipeline) : null,
      elapsed_s: 0,
      last_status: null,
      queued: 0,
      owned: true,
    },
    at,
  )
}

function onChunk(state: ChatState, payload: StreamPayload, ts: string): ChatState {
  const live: ChatState = { ...state, streamStatus: 'live' }
  const text = str(payload.text)
  if (payload.source === 'status') {
    const withStatus = live.run ? { ...live, run: { ...live.run, last_status: text } } : live
    return append(withStatus, { type: 'status', tag: '[status]', body: statusBody(text), ts })
  }
  if (payload.source === 'system') {
    // The queued notice already came with the POST answer.
    if (text.startsWith('queued')) return live
    if (!text || text.includes('fallback')) return { ...live, fallbackBanner: true }
    const body = text.startsWith('[harness] ') ? text.slice(10) : text
    return append(live, { type: 'harness', tag: '[harness]', body, ts })
  }
  if (payload.source === 'router') return live
  if (text.startsWith('[tool] ')) {
    return append(live, { type: 'tool', tag: '[tool]', body: text.slice(7), ts })
  }
  const index = live.blocks.findIndex((b) => b.type === 'streaming')
  if (index < 0) return append(live, { type: 'streaming', tag: '[…]', body: `${text}\n`, ts })
  const blocks = [...live.blocks]
  blocks[index] = { ...blocks[index], body: `${blocks[index].body}${text}\n` }
  return { ...live, blocks }
}

function onFinal(state: ChatState, payload: StreamPayload, ts: string): ChatState {
  let next: ChatState = { ...state, blocks: state.blocks.filter((b) => b.type !== 'streaming') }
  for (const draft of finalDrafts(payload, ts)) next = append(next, draft)
  const meta = (payload.meta ?? {}) as Record<string, unknown>
  return meta.stopped === true ? { ...next, run: null } : next
}

function onReplay(state: ChatState, events: TranscriptEvent[]): ChatState {
  let next = state
  let at = indexOf(state, state.replayAnchorId)
  at = at < 0 ? 0 : at + 1
  for (const event of events) {
    for (const draft of replayDrafts(event)) {
      next = insert(next, draft, at)[0]
      at += 1
    }
  }
  return { ...next, replaying: false, replayAnchorId: null }
}

export function chatReducer(state: ChatState, action: ChatAction): ChatState {
  switch (action.type) {
    case 'userSent': {
      // A message to a running session is queued: its stream keeps going.
      const keep = action.text.startsWith('/') || state.run !== null || isBusy(state.sessionState)
      const base = keep ? state : retireStreaming(state)
      const [next, id] = insert(base, {
        type: 'user',
        tag: '[you]',
        body: action.text,
        ts: action.ts ?? now(),
      })
      return { ...next, pendingUserId: id }
    }
    case 'chatAnswered': {
      const ts = action.ts ?? now()
      const at = action.at ?? clock()
      if (action.json.queued === true) return answerQueued(state, action.json, ts)
      return typeof action.json.command === 'string'
        ? answerCommand(state, action.json, ts, at)
        : answerRoute(state, action.json, ts, at)
    }
    case 'chunk':
      return onChunk(state, action.payload, action.ts ?? now())
    case 'final':
      return onFinal(state, action.payload, action.ts ?? now())
    case 'sessionStatus':
      return {
        ...state,
        sessionState: action.state,
        run: isBusy(action.state) ? state.run : null,
      }
    case 'runRefreshed': {
      if (action.sessionId !== state.sessionId) return state
      const busy = isBusy(action.sessionState)
      return withRun(
        { ...state, sessionState: action.sessionState ?? state.sessionState },
        busy ? asRun(action.run) : null,
        action.at ?? clock(),
      )
    }
    case 'streamState':
      return { ...state, streamStatus: action.status }
    case 'replayStarted':
      return { ...state, replaying: true }
    case 'replayLoaded':
      return onReplay(state, action.events)
    case 'restored': {
      // A page mount re-pins the session kept in sessionStorage: header, then
      // the history (replayLoaded) right after it.
      const [withHeader, headerId] = insert(
        { ...state, blocks: [], pendingUserId: null },
        {
          type: 'harness',
          tag: '[harness]',
          body: `resumed session ${action.sessionId} — ${action.title || '(untitled)'} (${action.sessionState ?? 'unknown'})`,
          ts: action.ts ?? now(),
        },
      )
      const pinned = pin(
        { ...withHeader, replaying: true, replayAnchorId: headerId },
        action.sessionId,
        action.sessionState,
      )
      return withRun(pinned, isBusy(action.sessionState) ? asRun(action.run) : null, action.at ?? clock())
    }
    case 'replayFailed':
      return append(
        { ...state, replaying: false, replayAnchorId: null },
        { type: 'error', tag: '[error]', body: `history unavailable: ${action.message}`, ts: action.ts ?? now() },
      )
    case 'requestFailed':
      return append(
        { ...state, pendingUserId: null },
        {
          type: 'error',
          tag: '[error]',
          body: action.detail ? action.detail : `request failed: ${action.status}`,
          ts: action.ts ?? now(),
        },
      )
    case 'reset':
      return initialChatState
    case 'bannerDismissed':
      return { ...state, fallbackBanner: false }
  }
}
