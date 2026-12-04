import { useCallback, useEffect, useLayoutEffect, useReducer, useRef, useState } from 'react'
import { ApiError, UnauthorizedError, apiGet, apiPost } from '@/lib/api'
import {
  BUSY_SESSION_STATES,
  type ChatAnswer,
  type RunSnapshot,
  type ChatState,
  type StreamPayload,
  type TranscriptEvent,
  chatReducer,
  initialChatState,
} from './chatReducer'

/** Access to the prompt's value: `send` clears it right away and puts a
 * failed message back (only when the user has not typed a new one). */
export interface InputIO {
  get(): string
  set(value: string): void
}

export interface ChatSession {
  state: ChatState
  /** True while a `/session` switch is posted or its history replays: the
   * prompt is read-only and `send` is a no-op. */
  locked: boolean
  /** Send a typed line (echoed as `[you]`). Blocked while a replay runs. */
  send(text: string, input?: InputIO): Promise<void>
  /** `/session "<id>"` (log cleared, history replayed). */
  continueSession(id: string): Promise<void>
  /** `/new` (unpin: the next message starts a fresh session). */
  newChat(): Promise<void>
  /** `/stop` the pinned session's running agent (not echoed). */
  stop(): Promise<void>
  dismissBanner(): void
}

const SESSION_COMMAND = /^\/session\b/

/** sessionStorage key of the pinned session (kept across page switches). */
export const PINNED_SESSION_KEY = 'bob.chatSession'

function readPinned(): string | null {
  try {
    return sessionStorage.getItem(PINNED_SESSION_KEY)
  } catch {
    return null
  }
}

function writePinned(sid: string | null): void {
  try {
    if (sid) sessionStorage.setItem(PINNED_SESSION_KEY, sid)
    else sessionStorage.removeItem(PINNED_SESSION_KEY)
  } catch {
    // storage unavailable (privacy mode): the pin is just not kept
  }
}

/** `GET /api/session/<id>` answer. */
interface SessionDetail {
  session_id?: string
  title?: string | null
  state?: string | null
  events?: TranscriptEvent[]
  run?: RunSnapshot | null
}

/** Poll interval for the run snapshot while no `[status]` line arrives. */
export const RUN_POLL_MS = 15_000

/** An error line: the server's `detail` when it has a short one. */
function failure(err: unknown): { status: number | string; detail?: string } {
  if (!(err instanceof ApiError)) return { status: 'network' }
  const detail = err.detail.trim()
  return detail && detail.length <= 300 && !detail.startsWith('<')
    ? { status: err.status, detail }
    : { status: err.status }
}

function parse(ev: MessageEvent): StreamPayload {
  try {
    return JSON.parse(String(ev.data)) as StreamPayload
  } catch {
    return {}
  }
}

/**
 * The chat session: `POST /api/chat` (JSON), one `EventSource` per pinned
 * session (`GET /api/chat/stream?session_id=…`), and the `/session` history
 * replay (`GET /api/session/<id>?tail=500`). All rendering decisions live in
 * the pure {@link chatReducer}.
 */
export function useChatSession(): ChatSession {
  const [state, dispatch] = useReducer(chatReducer, initialChatState)
  const stateRef = useRef(state)
  useLayoutEffect(() => {
    stateRef.current = state
  }, [state])
  // Synchronous lock from the moment a /session switch is POSTed until its
  // replay settles (the ref closes the gap before the re-render; `switching`
  // drives the read-only prompt).
  const replayLock = useRef(false)
  const [switching, setSwitching] = useState(false)
  const lock = useCallback((on: boolean) => {
    replayLock.current = on
    setSwitching(on)
  }, [])
  // Mount restore of the pinned session: sends wait for it (read-only prompt).
  const restoringRef = useRef(readPinned() !== null)
  const [restoring, setRestoring] = useState(() => readPinned() !== null)
  // The live stream; `stop()` closes it and mutes its late events.
  const stream = useRef<{ sid: string; stop: () => void } | null>(null)
  // Immediate run-snapshot refresh (set while the run poll below is active).
  const refreshRun = useRef<(() => void) | null>(null)

  // One EventSource per pinned session; closed on change/unmount.
  useEffect(() => {
    const sid = state.sessionId
    if (!sid) return
    let active = true
    const source = new EventSource(`/api/chat/stream?session_id=${encodeURIComponent(sid)}`)
    const on = (name: string, handle: (ev: MessageEvent) => void) =>
      source.addEventListener(name, (ev) => {
        if (active) handle(ev as MessageEvent)
      })
    on('reply.chunk', (ev) => dispatch({ type: 'chunk', payload: parse(ev) }))
    on('reply.final', (ev) => dispatch({ type: 'final', payload: parse(ev) }))
    on('session.status', (ev) => {
      const payload = parse(ev) as { new?: unknown }
      if (typeof payload.new === 'string') dispatch({ type: 'sessionStatus', state: payload.new })
    })
    on('heartbeat', () => dispatch({ type: 'streamState', status: 'alive' }))
    // After a reconnect, events of the gap are lost (no bus replay): re-read
    // the run snapshot so a missed final/state change cannot stick.
    let dropped = false
    source.onopen = () => {
      if (!active) return
      dispatch({ type: 'streamState', status: 'live' })
      if (dropped) {
        dropped = false
        refreshRun.current?.()
      }
    }
    source.onerror = () => {
      if (!active) return
      dropped = true
      // CONNECTING = the browser retries by itself; CLOSED = it gave up.
      dispatch({
        type: 'streamState',
        status: source.readyState === EventSource.CLOSED ? 'closed' : 'interrupted',
      })
    }
    const stop = () => {
      active = false
      source.close()
    }
    stream.current = { sid, stop }
    return () => {
      stop()
      if (stream.current?.stop === stop) stream.current = null
    }
  }, [state.sessionId])

  // Keep the pinned id across page switches. Only a pinned -> unpinned
  // change removes it (the first null render must not wipe a stored pin
  // before the restore below reads it).
  const lastPinned = useRef<string | null>(null)
  useEffect(() => {
    const sid = state.sessionId
    if (sid) writePinned(sid)
    else if (lastPinned.current) writePinned(null)
    lastPinned.current = sid
  }, [state.sessionId])

  // Mount: re-pin the stored session (history replay + stream, no POST).
  useEffect(() => {
    const sid = readPinned()
    if (!sid) return
    let active = true
    restoringRef.current = true
    void (async () => {
      try {
        const data = await apiGet<SessionDetail>(`/api/session/${encodeURIComponent(sid)}?tail=500`)
        if (!active) return
        dispatch({
          type: 'restored',
          sessionId: sid,
          sessionState: typeof data?.state === 'string' ? data.state : null,
          title: typeof data?.title === 'string' ? data.title : null,
          run: data?.run ?? null,
        })
        dispatch({ type: 'replayLoaded', events: data?.events ?? [] })
      } catch (err) {
        if (!active || err instanceof UnauthorizedError) return
        if (err instanceof ApiError && err.status === 404) writePinned(null)
        else dispatch({ type: 'replayFailed', message: err instanceof Error ? err.message : String(err) })
      } finally {
        if (active) {
          restoringRef.current = false
          setRestoring(false)
        }
      }
    })()
    return () => {
      active = false
    }
  }, [])

  // The run snapshot: while the pinned session is busy or has a run, refresh
  // it from `GET /api/session/<id>?tail=1` every RUN_POLL_MS (covers runs of
  // other surfaces, queued follow-up turns, and a final lost while the stream
  // was down — the banner can never stay up forever); right away when no
  // snapshot is known at all, and after a stream reconnect.
  const pinnedSid = state.sessionId
  const busy = state.sessionState !== null && BUSY_SESSION_STATES.has(state.sessionState)
  const runMissing = busy && state.run === null
  const needsRun = pinnedSid !== null && (busy || state.run !== null)
  useEffect(() => {
    if (!needsRun || !pinnedSid) return
    let active = true
    const refresh = async () => {
      try {
        const data = await apiGet<SessionDetail>(`/api/session/${encodeURIComponent(pinnedSid)}?tail=1`)
        if (!active) return
        dispatch({
          type: 'runRefreshed',
          sessionId: pinnedSid,
          sessionState: typeof data?.state === 'string' ? data.state : null,
          run: data?.run ?? null,
        })
      } catch {
        // the next tick retries (a 401 already went to /login)
      }
    }
    if (runMissing) void refresh()
    const timer = setInterval(() => void refresh(), RUN_POLL_MS)
    const kick = () => void refresh()
    refreshRun.current = kick
    return () => {
      active = false
      clearInterval(timer)
      if (refreshRun.current === kick) refreshRun.current = null
    }
  }, [pinnedSid, needsRun, runMissing])

  const replay = useCallback(async (sid: string) => {
    try {
      const data = await apiGet<{ events?: TranscriptEvent[] }>(
        `/api/session/${encodeURIComponent(sid)}?tail=500`,
      )
      dispatch({ type: 'replayLoaded', events: data?.events ?? [] })
    } catch (err) {
      if (err instanceof UnauthorizedError) return
      dispatch({ type: 'replayFailed', message: err instanceof Error ? err.message : String(err) })
    }
  }, [])

  const post = useCallback(
    async (text: string, echo: boolean, input?: InputIO) => {
      if (replayLock.current || restoringRef.current || stateRef.current.replaying) return
      if (!text.trim()) return
      const isSwitch = SESSION_COMMAND.test(text.trim())
      if (isSwitch) lock(true)
      try {
        input?.set('')
        if (echo) dispatch({ type: 'userSent', text })
        const restore = () => {
          if (input && !input.get()) input.set(text)
        }
        let json: ChatAnswer
        try {
          json = await apiPost<ChatAnswer>('/api/chat', {
            text,
            session_id: stateRef.current.sessionId,
          })
        } catch (err) {
          restore()
          if (err instanceof UnauthorizedError) return // api.ts already went to /login
          dispatch({ type: 'requestFailed', ...failure(err) })
          return
        }
        // Leaving the pinned session: close its stream NOW so no late event
        // of the old session lands after the switch.
        const target = typeof json.session_id === 'string' ? json.session_id : null
        if (stream.current && (json.new_session === true || (target && target !== stream.current.sid))) {
          stream.current.stop()
          stream.current = null
        }
        dispatch({ type: 'chatAnswered', json })
        if (json.command === 'session' && json.ok === true && target) await replay(target)
      } finally {
        if (isSwitch) lock(false)
      }
    },
    [replay, lock],
  )

  const send = useCallback((text: string, input?: InputIO) => post(text, true, input), [post])
  const continueSession = useCallback((id: string) => post(`/session "${id}"`, false), [post])
  const newChat = useCallback(() => post('/new', false), [post])
  const stop = useCallback(() => post('/stop', false), [post])
  const dismissBanner = useCallback(() => dispatch({ type: 'bannerDismissed' }), [])

  return {
    state,
    locked: switching || restoring || state.replaying,
    send,
    continueSession,
    newChat,
    stop,
    dismissBanner,
  }
}
