import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AppRoutes } from '@/App'
import { mockFetch } from '@/test/fetchMock'

function renderLogin() {
  return render(
    <MemoryRouter initialEntries={['/login']}>
      <AppRoutes />
    </MemoryRouter>,
  )
}

async function fill(user = 'admin', pass = 'secret') {
  await waitFor(() => expect(screen.getByLabelText(/username/i)).toBeEnabled())
  await userEvent.type(screen.getByLabelText(/username/i), user)
  await userEvent.type(screen.getByLabelText(/password/i), pass)
}

describe('LoginPage', () => {
  let assign: ReturnType<typeof vi.fn>
  beforeEach(() => {
    assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })
  })
  afterEach(() => vi.unstubAllGlobals())

  it('renders the form with stable ids and no sidebar or theme switch', async () => {
    mockFetch({ '/api/login/status': { configured: true } })
    renderLogin()
    expect(await screen.findByTestId('login-page')).toBeInTheDocument()
    expect(document.querySelector('#username')).not.toBeNull()
    expect(document.querySelector('#password')).toHaveAttribute('type', 'password')
    expect(document.querySelector('#login-submit')).not.toBeNull()
    expect(document.querySelector('[data-slot=sidebar]')).toBeNull()
    expect(screen.queryByTestId('theme-select')).toBeNull()
    expect(screen.getByTestId('login-brand')).toHaveTextContent(/BOB\s*HARNESS/)
  })

  it('posts JSON credentials and goes to / on success', async () => {
    const fetchMock = mockFetch({
      '/api/login/status': { configured: true },
      'POST /api/login': { ok: true },
    })
    renderLogin()
    await fill('admin', 'secret')
    await userEvent.click(screen.getByRole('button', { name: /sign in/i }))
    await waitFor(() => expect(assign).toHaveBeenCalledWith('/'))
    const call = fetchMock.mock.calls.find(([url]) => url === '/api/login')!
    expect(call[1]!.method).toBe('POST')
    expect(new Headers(call[1]!.headers).get('Content-Type')).toBe('application/json')
    expect(JSON.parse(call[1]!.body as string)).toEqual({ username: 'admin', password: 'secret' })
  })

  it('401 shows the inline error, clears the password, no redirect', async () => {
    mockFetch({
      '/api/login/status': { configured: true },
      'POST /api/login': () => ({ status: 401, body: { detail: 'invalid username or password' } }),
    })
    renderLogin()
    await fill()
    await userEvent.click(screen.getByRole('button', { name: /sign in/i }))
    expect(await screen.findByTestId('login-error')).toHaveTextContent('invalid username or password')
    expect(screen.getByLabelText(/password/i)).toHaveValue('')
    expect(screen.getByLabelText(/username/i)).toHaveValue('admin')
    expect(assign).not.toHaveBeenCalled()
  })

  it('503 -> not configured', async () => {
    mockFetch({
      '/api/login/status': { configured: true },
      'POST /api/login': () => ({ status: 503, body: { detail: 'web UI login is not configured' } }),
    })
    renderLogin()
    await fill()
    await userEvent.click(screen.getByRole('button', { name: /sign in/i }))
    expect(await screen.findByTestId('login-error')).toHaveTextContent('web UI login is not configured')
  })

  it('429 -> too many attempts', async () => {
    mockFetch({
      '/api/login/status': { configured: true },
      'POST /api/login': () => ({ status: 429, body: { error: 'rate limited' } }),
    })
    renderLogin()
    await fill()
    await userEvent.click(screen.getByRole('button', { name: /sign in/i }))
    expect(await screen.findByTestId('login-error')).toHaveTextContent('too many attempts, wait a minute')
  })

  it('network failure -> generic error', async () => {
    mockFetch({ '/api/login/status': { configured: true } })
    renderLogin()
    await fill()
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
    await userEvent.click(screen.getByRole('button', { name: /sign in/i }))
    expect(await screen.findByTestId('login-error')).toHaveTextContent(/could not reach the gateway/i)
  })

  it('R2: unconfigured login names BOB_HARNESS_UI_PASSWORD and disables the form', async () => {
    mockFetch({ '/api/login/status': { configured: false } })
    renderLogin()
    const notice = await screen.findByTestId('login-unconfigured')
    expect(notice).toHaveTextContent('Web UI login is not configured')
    expect(notice).toHaveTextContent('BOB_HARNESS_UI_PASSWORD')
    expect(screen.getByLabelText(/username/i)).toBeDisabled()
    expect(screen.getByLabelText(/password/i)).toBeDisabled()
    expect(screen.getByRole('button', { name: /sign in/i })).toBeDisabled()
  })
})
