import type { AgentInfo, Overview } from '@/lib/overview'

// "ANSI Shadow" block letters (6 rows each) for the BOB-HARNESS title.
const GLYPHS: Record<string, string[]> = {
  B: ['██████╗ ', '██╔══██╗', '██████╔╝', '██╔══██╗', '██████╔╝', '╚═════╝ '],
  O: [' ██████╗ ', '██╔═══██╗', '██║   ██║', '██║   ██║', '╚██████╔╝', ' ╚═════╝ '],
  '-': ['      ', '      ', '█████╗', '╚════╝', '      ', '      '],
  H: ['██╗  ██╗', '██║  ██║', '███████║', '██╔══██║', '██║  ██║', '╚═╝  ╚═╝'],
  A: [' █████╗ ', '██╔══██╗', '███████║', '██╔══██║', '██║  ██║', '╚═╝  ╚═╝'],
  R: ['██████╗ ', '██╔══██╗', '██████╔╝', '██╔══██╗', '██║  ██║', '╚═╝  ╚═╝'],
  N: ['███╗   ██╗', '████╗  ██║', '██╔██╗ ██║', '██║╚██╗██║', '██║ ╚████║', '╚═╝  ╚═══╝'],
  E: ['███████╗', '██╔════╝', '█████╗  ', '██╔══╝  ', '███████╗', '╚══════╝'],
  S: ['███████╗', '██╔════╝', '███████╗', '╚════██║', '███████║', '╚══════╝'],
}

const TITLE = 'BOB-HARNESS'

function blockLetters(text: string): string {
  return Array.from({ length: 6 }, (_, row) =>
    Array.from(text, (ch) => GLYPHS[ch]?.[row] ?? '').join(''),
  ).join('\n')
}

const ART = blockLetters(TITLE)

function agentLine(agent: AgentInfo): string {
  const parts = [agent.name || '?']
  if (agent.default_model) parts.push(String(agent.default_model))
  const profile = agent.default_profile ?? agent.default_agent
  if (profile) parts.push(`profile ${String(profile)}`)
  if (agent.enabled === false) parts.push('disabled')
  return parts.join(' · ')
}

/** Welcome banner shown while the log is empty (task 28 D6). */
export function ChatBanner({ overview, sessionId }: { overview?: Overview; sessionId: string | null }) {
  const agents = overview?.agents ?? []
  return (
    <div data-testid="chat-banner" className="mb-6 select-none">
      <pre
        aria-label={TITLE}
        role="img"
        className="overflow-hidden text-[10px] leading-[1.1] font-bold text-foreground/70 sm:text-xs"
      >
        {ART}
      </pre>
      <p className="mt-1 text-xs text-muted-foreground">
        One harness to rule them all - Minimal questions, maximum autonomy, full send
      </p>
      <div className="mt-4 max-w-4xl rounded-sm border border-foreground/30 px-5 py-4 text-xs leading-relaxed">
        <p className="mb-3 text-center font-semibold text-foreground">
          bob-harness {overview ? `v${overview.version}` : ''}
        </p>
        <p className="font-semibold text-foreground">▸ Agents</p>
        {agents.length === 0 && <p className="text-muted-foreground">loading…</p>}
        {agents.map((agent) => (
          <p key={String(agent.name)} className="text-muted-foreground">
            {agentLine(agent)}
          </p>
        ))}
        <p className="mt-3 font-semibold text-foreground">▸ Router</p>
        <p className="text-muted-foreground">{overview?.router.model ?? '…'}</p>
        <p className="mt-3 text-foreground/90">
          {overview ? `${overview.skills.count} skills` : '… skills'} ·{' '}
          <span className="text-muted-foreground">/help for commands</span>
        </p>
        <p className="mt-1 text-muted-foreground">Session: {sessionId ?? 'new'}</p>
      </div>
    </div>
  )
}
