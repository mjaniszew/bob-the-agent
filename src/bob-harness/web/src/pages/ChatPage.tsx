import { Copy } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { ChatBanner } from '@/chat/ChatBanner'
import { ChatLog } from '@/chat/ChatLog'
import { PromptInput } from '@/chat/PromptInput'
import { RunBanner } from '@/chat/RunBanner'
import { type SessionRow, SessionsPanel } from '@/chat/SessionsPanel'
import { StatusLine } from '@/chat/StatusLine'
import { type InputIO, useChatSession } from '@/chat/useChatSession'
import { BUSY_SESSION_STATES } from '@/chat/chatReducer'
import { apiGet } from '@/lib/api'
import { useOverview } from '@/lib/OverviewContext'
import { usePolling } from '@/lib/usePolling'

const fetchSessions = () => apiGet<SessionRow[]>('/api/sessions')

/**
 * Chat = a web CLI (task 28 D6): a monospace terminal column that fills all
 * free space (welcome banner while empty, typed blocks, status line, `❯`
 * prompt) next to the collapsible sessions panel (D7).
 */
export function ChatPage() {
  const chat = useChatSession()
  const { state } = chat
  const sessions = usePolling(fetchSessions, 5_000)
  const overview = useOverview()
  const logRef = useRef<HTMLDivElement>(null)
  const [copied, setCopied] = useState(false)
  const refreshSessions = sessions.refresh
  const copiedTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  useEffect(() => () => clearTimeout(copiedTimer.current), [])

  // Auto-scroll to the newest block.
  useEffect(() => {
    const log = logRef.current
    if (log) log.scrollTop = log.scrollHeight
  }, [state.blocks])

  // A new session / state change shows up in the panel without waiting for the poll.
  useEffect(() => {
    if (state.sessionId) void refreshSessions()
  }, [state.sessionId, state.sessionState, refreshSessions])

  // The sidebar's active-session count follows a run starting/ending (the
  // shared overview poll is only every 10 s).
  const busy = state.sessionState !== null && BUSY_SESSION_STATES.has(state.sessionState)
  const refreshOverview = overview.refresh
  const wasBusy = useRef(false)
  useEffect(() => {
    if (busy !== wasBusy.current) {
      wasBusy.current = busy
      void refreshOverview()
    }
  }, [busy, refreshOverview])

  const streaming = state.blocks.some((b) => b.type === 'streaming')
  const lastResponse = [...state.blocks].reverse().find((b) => b.type === 'response')

  const copyLast = useCallback(async () => {
    if (!lastResponse) return
    try {
      await navigator.clipboard.writeText(lastResponse.body)
      setCopied(true)
      clearTimeout(copiedTimer.current)
      copiedTimer.current = setTimeout(() => setCopied(false), 1500)
    } catch {
      setCopied(false)
    }
  }, [lastResponse])

  const onSend = useCallback(
    (text: string, input: InputIO) => {
      void chat.send(text, input)
    },
    [chat],
  )

  return (
    <div data-testid="chat-page" className="flex h-full min-h-0">
      <div
        data-testid="chat-column"
        className="relative flex h-full min-w-0 flex-1 flex-col gap-2 px-5 pt-4 pb-3 font-mono"
      >
        {state.fallbackBanner && (
          <div
            data-testid="fallback-banner"
            role="status"
            className="flex items-center gap-3 rounded-sm border border-status-warn/60 px-3 py-1.5 text-xs text-status-warn"
          >
            <span className="flex-1">routed by fallback rules</span>
            <button
              type="button"
              data-testid="fallback-reset"
              className="rounded-sm border border-current px-2 py-0.5 hover:bg-accent"
              onClick={chat.dismissBanner}
            >
              route this session normally again
            </button>
          </div>
        )}
        {state.blocks.length === 0 && (
          <ChatBanner overview={overview.data} sessionId={state.sessionId} />
        )}
        <div
          id="chat-log"
          ref={logRef}
          role="log"
          aria-busy={streaming}
          className="chat-log min-h-0 flex-1 overflow-y-auto font-mono text-[13px] leading-relaxed"
        >
          <ChatLog blocks={state.blocks} />
        </div>
        <RunBanner run={state.run} receivedAt={state.runReceivedAt} onStop={() => void chat.stop()} />
        <StatusLine state={state} sessions={sessions.data?.length} />
        <div className="flex items-center gap-3">
          <div className="min-w-0 flex-1">
            <PromptInput readOnly={chat.locked} onSend={onSend} />
          </div>
          <button
            type="button"
            data-testid="copy-last-response"
            disabled={!lastResponse}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-sm border px-2 py-1 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40"
            onClick={() => void copyLast()}
          >
            <Copy className="size-3" />
            {copied ? 'copied' : 'copy last response'}
          </button>
        </div>
      </div>
      <SessionsPanel
        rows={sessions.data}
        error={sessions.error}
        currentId={state.sessionId}
        onRefresh={() => void sessions.refresh()}
        onNewChat={() => void chat.newChat()}
        locked={chat.locked}
        onContinue={(id) => void chat.continueSession(id)}
        onContinueFocus={() => document.getElementById('chat-text')?.focus()}
      />
    </div>
  )
}
