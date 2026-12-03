import { useCallback, useEffect, useLayoutEffect, useReducer, useRef } from 'react'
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
  /** Send a typed line (echoed as `[you]`). Blocked while a replay runs. */
  send(text: string, input?: InputIO): Promise<void>
  /** `/session "<id>"` (log cleared, history replayed). */
  continueSession(id: string): Promise<void>
  /** `/new` (unpin: the next message starts a fresh session). */
  newChat(): Promise<void>
  dismissBanner(): void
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
  // Synchronous lock: a send right after a /session answer (before the
  // re-render) must also wait for the replay.
  const replayLock = useRef(false)

  // One EventSource per pinned session; closed on change/unmount.
  useEffect(() => {
    const sid = state.sessionId
    if (!sid) return
    const source = new EventSource(`/api/chat/stream?session_id=${encodeURIComponent(sid)}`)
    source.addEventListener('reply.chunk', (ev) =>
      dispatch({ type: 'chunk', payload: parse(ev as MessageEvent) }),
    )
    source.addEventListener('reply.final', (ev) =>
      dispatch({ type: 'final', payload: parse(ev as MessageEvent) }),
    )
    source.addEventListener('session.status', (ev) => {
      const payload = parse(ev as MessageEvent) as { new?: unknown }
      if (typeof payload.new === 'string') dispatch({ type: 'sessionStatus', state: payload.new })
    })
    source.addEventListener('heartbeat', () => dispatch({ type: 'streamState', status: 'alive' }))
    source.onerror = () => {
      // CONNECTING = the browser retries by itself; CLOSED = it gave up.
      dispatch({
        type: 'streamState',
        status: source.readyState === EventSource.CLOSED ? 'closed' : 'interrupted',
      })
    }
    return () => source.close()
  }, [state.sessionId])

  const replay = useCallback(async (sid: string) => {
    replayLock.current = true
    try {
      const data = await apiGet<{ events?: TranscriptEvent[] }>(
        `/api/session/${encodeURIComponent(sid)}?tail=500`,
      )
      dispatch({ type: 'replayLoaded', events: data?.events ?? [] })
    } catch (err) {
      if (err instanceof UnauthorizedError) return
      dispatch({ type: 'replayFailed', message: err instanceof Error ? err.message : String(err) })
    } finally {
      replayLock.current = false
    }
  }, [])

  const post = useCallback(
    async (text: string, echo: boolean, input?: InputIO) => {
      if (replayLock.current || stateRef.current.replaying) return
      if (!text.trim()) return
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
      const switching =
        json.command === 'session' && json.ok === true && typeof json.session_id === 'string'
      if (switching) replayLock.current = true
      dispatch({ type: 'chatAnswered', json })
      if (switching) await replay(json.session_id as string)
    },
    [replay],
  )

  const send = useCallback((text: string, input?: InputIO) => post(text, true, input), [post])
  const continueSession = useCallback((id: string) => post(`/session "${id}"`, false), [post])
  const newChat = useCallback(() => post('/new', false), [post])
  const dismissBanner = useCallback(() => dispatch({ type: 'bannerDismissed' }), [])

  return { state, send, continueSession, newChat, dismissBanner }
}
