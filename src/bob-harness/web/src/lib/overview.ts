/** `GET /api/overview` shape (gateway/overview.py). */
export interface Overview {
  version: string
  uptime_s: number
  status: string
  /** The configured web UI username (single-user login) — never the password. */
  user: string
  sessions: { total: number; by_state: Record<string, number>; active: number }
  tasks: { total: number; by_state: Record<string, number> }
  jobs: { total: number; by_kind: Record<string, number> } | null
  skills: { count: number; names: string[] }
  agents: Array<Record<string, unknown>>
  router: { calls_today: number; fallback_today: number; model: string }
  system: Record<string, unknown>
}
