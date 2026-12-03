/** `GET /api/overview` shape (gateway/overview.py). */
export interface AgentInfo {
  name: string
  enabled: boolean
  default_model: string | null
  default_profile?: string
  default_agent?: string
  profiles?: string[]
}

/** System readings; every field is null when unreadable (D9). */
export interface SystemInfo {
  load: number[] | null
  cpus: number | null
  memory: { used: number | null; limit: number | null } | null
  process_rss: number | null
  disk: { used: number; total: number; path: string } | null
}

export interface Overview {
  version: string
  uptime_s: number
  status: string
  /** The configured web UI username (single-user login) — never the password. */
  user: string
  sessions: { total: number; by_state: Record<string, number>; active: number }
  tasks: { total: number; by_state: Record<string, number> }
  /** null when no scheduler is wired. */
  jobs: { total: number; by_kind: Record<string, number> } | null
  skills: { count: number; names: string[] }
  agents: AgentInfo[]
  router: { calls_today: number; fallback_today: number; model: string }
  system: Partial<SystemInfo>
}
