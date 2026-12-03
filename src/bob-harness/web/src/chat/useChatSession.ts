import { useCallback, useEffect, useLayoutEffect, useReducer, useRef, useState } from 'react'
import { ApiError, UnauthorizedError, apiGet, apiPost } from '@/lib/api'
import {
  type ChatAnswer,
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
  dismissBanner(): void
}

const SESSION_COMMAND = /^\/session\b/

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
  // The live stream; `stop()` closes it and mutes its late events.
  const stream = useRef<{ sid: string; stop: () => void } | null>(null)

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
    source.onopen = () => {
      if (active) dispatch({ type: 'streamState', status: 'live' })
    }
    source.onerror = () => {
      if (!active) return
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
      if (replayLock.current || stateRef.current.replaying) return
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
          dispatch({ type: 'requestFailed', status: err instanceof ApiError ? err.status : 'network' })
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
  const dismissBanner = useCallback(() => dispatch({ type: 'bannerDismissed' }), [])

  return { state, locked: switching || state.replaying, send, continueSession, newChat, dismissBanner }
}
