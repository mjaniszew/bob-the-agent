import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, UnauthorizedError, apiGet, apiPost, resetRedirectForTests } from './api'

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('api client', () => {
  let assign: ReturnType<typeof vi.fn>
  beforeEach(() => {
    assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })
    resetRedirectForTests()
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('apiGet sends same-origin credentials and parses JSON', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(200, { ok: 1 }))
    vi.stubGlobal('fetch', fetchMock)
    await expect(apiGet('/api/x')).resolves.toEqual({ ok: 1 })
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/x')
    expect(init.credentials).toBe('same-origin')
    expect(init.method ?? 'GET').toBe('GET')
  })

  it('401 redirects to /login and rejects with UnauthorizedError', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(401, { detail: 'nope' })))
    await expect(apiGet('/api/x')).rejects.toBeInstanceOf(UnauthorizedError)
    expect(assign).toHaveBeenCalledWith('/login')
  })

  it('repeated 401s redirect only once', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation(async () => jsonResponse(401, { detail: 'x' })))
    await Promise.allSettled([apiGet('/api/a'), apiGet('/api/b'), apiGet('/api/c')])
    await apiGet('/api/d').catch(() => undefined)
    expect(assign).toHaveBeenCalledTimes(1)
  })

  it('401 can skip the redirect (login form)', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(401, { detail: 'bad' })))
    await expect(apiPost('/api/login', {}, { redirectOn401: false })).rejects.toMatchObject({
      status: 401,
      detail: 'bad',
    })
    expect(assign).not.toHaveBeenCalled()
  })

  it('non-2xx rejects with ApiError(status, detail)', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(404, { detail: 'unknown job' })))
    const err = (await apiGet('/api/schedule/x').catch((e: unknown) => e)) as ApiError
    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(404)
    expect(err.detail).toBe('unknown job')
  })

  it('non-JSON error bodies fall back to the status text', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response('boom', { status: 500, statusText: 'Server Error' })),
    )
    const err = (await apiGet('/api/x').catch((e: unknown) => e)) as ApiError
    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(500)
    expect(err.detail).toBe('boom')
  })

  it('apiPost sends a JSON body', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(200, { ok: true }))
    vi.stubGlobal('fetch', fetchMock)
    await apiPost('/api/logout', {})
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/logout')
    expect(init.method).toBe('POST')
    expect(init.credentials).toBe('same-origin')
    expect(new Headers(init.headers).get('Content-Type')).toBe('application/json')
    expect(init.body).toBe('{}')
  })
})
