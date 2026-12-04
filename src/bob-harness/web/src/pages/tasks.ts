/** `GET /api/tasks` row (meta only). */
export interface TaskRow {
  id: string
  state: string | null
  title: string
  depth: number | null
  parent: string | null
  updated: string | null
}

/** One `events.jsonl` line (gate_* data sanitized server-side). */
export interface TaskEvent {
  task_id?: string
  kind: string
  ts?: string | null
  data?: unknown
}

/** `GET /api/task/{id}` body. */
export interface TaskDetail {
  task_id: string
  state: string | null
  task: {
    description: string | null
    origin: string | null
    parent: string | null
    depth: number | null
    depends_on: string[]
    oneway: boolean
  }
  events: TaskEvent[]
  result_md: boolean
  result_md_bytes: number | null
}

/** `POST /api/tasks/answer/{id}` success body. */
export interface AnswerResult {
  ok: boolean
  task_id: string
  state: string | null
}
