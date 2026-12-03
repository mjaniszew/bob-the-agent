import type { ChatState, StreamStatus } from './chatReducer'

const RUNNING = new Set(['routing', 'agent_running', 'relaying'])

const STREAM_LABEL: Record<StreamStatus, string> = {
  off: 'off',
  connecting: 'connecting',
  live: 'live',
  alive: 'alive',
  interrupted: 'interrupted (reconnects auto)',
  closed: 'closed',
}

/** `● ready │ session <id> (<state>) │ stream: <s> │ <n> sessions` */
export function StatusLine({ state, sessions }: { state: ChatState; sessions: number | undefined }) {
  const busy = state.replaying || (state.sessionState !== null && RUNNING.has(state.sessionState))
  const phase = state.replaying ? 'replaying' : busy ? 'working' : 'ready'
  const sep = <span className="text-foreground/25">│</span>
  return (
    <div data-testid="status-line" className="flex flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
      <span className={busy ? 'text-status-warn' : 'text-foreground/80'}>● {phase}</span>
      {sep}
      <span data-testid="session-label">
        {state.sessionId
          ? `session ${state.sessionId}${state.sessionState ? ` (${state.sessionState})` : ''}`
          : 'no session yet'}
      </span>
      {sep}
      <span data-testid="stream-status">stream: {STREAM_LABEL[state.streamStatus]}</span>
      {sep}
      <span>{sessions === undefined ? '…' : sessions} sessions</span>
    </div>
  )
}
