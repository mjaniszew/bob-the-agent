import type { Block } from './chatReducer'

function hhmmss(iso: string): string {
  let d = new Date(iso)
  if (Number.isNaN(d.getTime())) d = new Date()
  return d.toTimeString().slice(0, 8)
}

/** One typed block: `.ts` `.tag` `.body`, text only (agent text is untrusted). */
export function ChatBlock({ block }: { block: Block }) {
  const pre = block.type === 'info' || block.type === 'harness'
  const Body = pre ? 'pre' : 'span'
  return (
    <div
      className={`msg msg-${block.type}`}
      data-testid="msg"
      data-type={block.type}
      // the transient streaming block is replaced by the final: not announced
      aria-hidden={block.type === 'streaming' ? true : undefined}
    >
      <span className="ts">{hhmmss(block.ts)}</span> <span className="tag">{block.tag}</span>{' '}
      <Body className="body">{block.body}</Body>
    </div>
  )
}

export function ChatLog({ blocks }: { blocks: Block[] }) {
  return (
    <>
      {blocks.map((block) => (
        <ChatBlock key={block.id} block={block} />
      ))}
    </>
  )
}
