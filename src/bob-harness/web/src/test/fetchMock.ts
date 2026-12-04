import { vi } from 'vitest'

export type Route = (init?: RequestInit) => { status?: number; body: unknown }

/** Install a `fetch` stub answering by URL (method-insensitive unless the
 * route key is prefixed `POST `). Returns the mock for call assertions. */
export function mockFetch(routes: Record<string, Route | unknown>) {
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString()
    const method = (init?.method ?? 'GET').toUpperCase()
    const route = routes[`${method} ${url}`] ?? routes[url]
    if (route === undefined) {
      return new Response(JSON.stringify({ detail: 'not found' }), { status: 404 })
    }
    const answer =
      typeof route === 'function' ? (route as Route)(init) : { status: 200, body: route }
    return new Response(JSON.stringify(answer.body), {
      status: answer.status ?? 200,
      headers: { 'Content-Type': 'application/json' },
    })
  })
  vi.stubGlobal('fetch', fn)
  return fn
}

export const OVERVIEW = {
  version: '0.1.0',
  uptime_s: 12,
  status: 'running',
  user: 'admin',
  sessions: { total: 3, by_state: { idle: 2, agent_running: 1 }, active: 1 },
  tasks: { total: 0, by_state: {} },
  jobs: null,
  skills: { count: 0, names: [] },
  agents: [],
  router: { calls_today: 0, fallback_today: 0, model: 'x' },
  system: {},
}
