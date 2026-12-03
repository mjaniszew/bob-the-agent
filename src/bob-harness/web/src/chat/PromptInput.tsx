import { type KeyboardEvent, useRef, useState } from 'react'
import type { InputIO } from './useChatSession'

export interface PromptInputProps {
  readOnly: boolean
  onSend(text: string, input: InputIO): void
}

/** The `❯` prompt: Enter sends, empty input is ignored, ↑/↓ walk the sent lines. */
export function PromptInput({ readOnly, onSend }: PromptInputProps) {
  const [value, setValue] = useState('')
  const ref = useRef<HTMLInputElement>(null)
  const history = useRef<string[]>([])
  const cursor = useRef(0)

  // The hook reads/writes the live field (restoreUnsent after a failed send).
  const io: InputIO = {
    get: () => ref.current?.value ?? '',
    set: (next) => {
      if (ref.current) ref.current.value = next
      setValue(next)
    },
  }

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === 'Enter') {
      event.preventDefault()
      if (readOnly) return
      const text = event.currentTarget.value
      if (!text.trim()) return
      history.current.push(text)
      cursor.current = history.current.length
      onSend(text, io)
    } else if (event.key === 'ArrowUp' && history.current.length) {
      event.preventDefault()
      cursor.current = Math.max(0, cursor.current - 1)
      setValue(history.current[cursor.current])
    } else if (event.key === 'ArrowDown' && history.current.length) {
      event.preventDefault()
      cursor.current = Math.min(history.current.length, cursor.current + 1)
      setValue(history.current[cursor.current] ?? '')
    }
  }

  return (
    <label data-testid="prompt" className="flex items-center gap-2 text-sm">
      <span aria-hidden="true" className="font-bold text-foreground">
        ❯
      </span>
      <input
        id="chat-text"
        ref={ref}
        type="text"
        autoComplete="off"
        spellCheck={false}
        aria-label="Message"
        placeholder="Ask me anything…"
        className="min-w-0 flex-1 bg-transparent caret-foreground outline-none placeholder:text-muted-foreground/70 read-only:opacity-60"
        value={value}
        readOnly={readOnly}
        autoFocus
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={onKeyDown}
      />
    </label>
  )
}
