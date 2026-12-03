/**
 * Fetch wrapper for the gateway JSON API: same-origin credentials (the
 * HttpOnly session cookie), JSON bodies, FastAPI `detail` parsing. A 401
 * sends the browser to `/login` (unless `redirectOn401: false`, used by the
 * login form itself) and rejects with `UnauthorizedError`.
 */

export class ApiError extends Error {
  readonly status: number
  readonly detail: string
  constructor(status: number, detail: string) {
    super(detail || `HTTP ${status}`)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

export class UnauthorizedError extends ApiError {
  constructor(detail: string) {
    super(401, detail)
    this.name = 'UnauthorizedError'
  }
}

export interface ApiOptions {
  /** Redirect to /login on 401 (default true). */
  redirectOn401?: boolean
  signal?: AbortSignal
}

// One redirect per page: parallel polls that all get 401 must not call
// location.assign('/login') repeatedly.
let redirecting = false

/** Test hook: forget a previous redirect. */
export function resetRedirectForTests(): void {
  redirecting = false
}

async function errorDetail(response: Response): Promise<string> {
  const text = await response.text().catch(() => '')
  if (text) {
    try {
      const parsed = JSON.parse(text) as { detail?: unknown }
      if (typeof parsed?.detail === 'string') return parsed.detail
      if (parsed?.detail !== undefined) return JSON.stringify(parsed.detail)
    } catch {
      return text
    }
    return text
  }
  return response.statusText || `HTTP ${response.status}`
}

async function request<T>(url: string, init: RequestInit, options: ApiOptions = {}): Promise<T> {
  const response = await fetch(url, { ...init, credentials: 'same-origin', signal: options.signal })
  if (!response.ok) {
    const detail = await errorDetail(response)
    if (response.status === 401) {
      if (options.redirectOn401 !== false && !redirecting) {
        redirecting = true
        location.assign('/login')
      }
      throw new UnauthorizedError(detail)
    }
    throw new ApiError(response.status, detail)
  }
  if (response.status === 204) return undefined as T
  const text = await response.text()
  return (text ? JSON.parse(text) : undefined) as T
}

export function apiGet<T = unknown>(url: string, options?: ApiOptions): Promise<T> {
  return request<T>(url, { method: 'GET', headers: { Accept: 'application/json' } }, options)
}

export function apiPost<T = unknown>(url: string, body: unknown, options?: ApiOptions): Promise<T> {
  return request<T>(
    url,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify(body ?? {}),
    },
    options,
  )
}
