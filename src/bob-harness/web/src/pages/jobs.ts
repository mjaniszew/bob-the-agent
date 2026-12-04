/** `GET /api/schedule` row (R11 projection: schedule TYPE only). */
export interface JobRow {
  id: string
  kind: string
  created_ts: string | null
  schedule?: { type?: string | null }
}

/** `GET /api/schedule/{id}` body (SchedulerEngine.job_detail). */
export interface JobDetail {
  id: string
  kind: string
  created_ts: string | null
  schedule: { type: string | null; expr?: string | null; seconds?: number | null; at?: string | null }
  next_run: string | null
  /** spawn_agent {agent, prompt} | drop_task {description} |
   * run_script {script, args, timeout_s} — never the argv itself. */
  payload: Record<string, unknown>
  runs: Array<{ ts: string | null; outcome: string | null }>
}
