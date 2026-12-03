import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AppRoutes } from '@/App'
import { mockFetch, OVERVIEW } from '@/test/fetchMock'

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AppRoutes />
    </MemoryRouter>,
  )
}

const NAV = [
  ['home', 'Home'],
  ['chat', 'Chat'],
  ['tasks', 'Tasks'],
  ['jobs', 'Jobs'],
  ['skills', 'Skills'],
] as const

describe('AppLayout', () => {
  let assign: ReturnType<typeof vi.fn>
  beforeEach(() => {
    localStorage.clear()
    assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })
    mockFetch({ '/api/overview': OVERVIEW, 'POST /api/logout': { ok: true } })
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('on Home, one poll feeds both the sidebar and the dashboard', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const fetchMock = mockFetch({ '/api/overview': OVERVIEW })
    const overviewCalls = () =>
      fetchMock.mock.calls.filter(([url]) => url === '/api/overview').length
    renderAt('/')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    await screen.findByTestId('stat-sessions')
    expect(screen.getByTestId('gateway-status')).toHaveTextContent('Running')
    expect(overviewCalls()).toBe(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(overviewCalls()).toBe(2)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(overviewCalls()).toBe(3)
  })

  it('shows every nav link with an icon and its name', async () => {
    renderAt('/')
    for (const [key, name] of NAV) {
      const link = screen.getByTestId(`nav-${key}`)
      expect(link.querySelector('svg')).not.toBeNull()
      expect(within(link).getByText(name)).toBeInTheDocument()
    }
    await screen.findByText('Running')
  })

  it.each([
    ['/', 'home', 'Home'],
    ['/chat', 'chat', 'Chat'],
    ['/tasks', 'tasks', 'Tasks'],
    ['/jobs', 'jobs', 'Jobs'],
    ['/skills', 'skills', 'Skills'],
  ])('route %s renders its page, title and active nav', async (path, key, title) => {
    renderAt(path)
    expect(screen.getByTestId(`${key}-page`)).toBeInTheDocument()
    expect(screen.getByTestId('page-title')).toHaveTextContent(title)
    expect(screen.getByTestId(`nav-${key}`)).toHaveAttribute('data-active', 'true')
    for (const [other] of NAV.filter(([k]) => k !== key)) {
      expect(screen.getByTestId(`nav-${other}`)).toHaveAttribute('data-active', 'false')
    }
    await screen.findByText('Running')
  })

  it('unknown routes fall back to Home', async () => {
    renderAt('/does-not-exist')
    expect(await screen.findByTestId('home-page')).toBeInTheDocument()
    expect(screen.getByTestId('page-title')).toHaveTextContent('Home')
  })

  it('clicking a nav link navigates', async () => {
    renderAt('/')
    await userEvent.click(screen.getByTestId('nav-tasks'))
    expect(screen.getByTestId('tasks-page')).toBeInTheDocument()
    expect(screen.getByTestId('page-title')).toHaveTextContent('Tasks')
  })

  it('the toggle collapses/expands the sidebar and persists bob.sidebar', async () => {
    renderAt('/')
    const sidebar = () => document.querySelector('[data-slot=sidebar]')!
    expect(sidebar()).toHaveAttribute('data-state', 'expanded')
    await userEvent.click(screen.getByTestId('sidebar-toggle'))
    expect(sidebar()).toHaveAttribute('data-state', 'collapsed')
    expect(sidebar()).toHaveAttribute('data-collapsible', 'icon')
    expect(localStorage.getItem('bob.sidebar')).toBe('false')
    // icons stay; the menu buttons carry tooltips with the names
    expect(screen.getByTestId('nav-chat').querySelector('svg')).not.toBeNull()
    await userEvent.click(screen.getByTestId('sidebar-toggle'))
    expect(sidebar()).toHaveAttribute('data-state', 'expanded')
    expect(localStorage.getItem('bob.sidebar')).toBe('true')
    await screen.findByText('Running')
  })

  it('starts collapsed when bob.sidebar=false', async () => {
    localStorage.setItem('bob.sidebar', 'false')
    renderAt('/')
    expect(document.querySelector('[data-slot=sidebar]')).toHaveAttribute('data-state', 'collapsed')
    await screen.findByText('Running')
  })

  it('collapsed nav shows the name as a tooltip on hover', async () => {
    localStorage.setItem('bob.sidebar', 'false')
    renderAt('/')
    await userEvent.hover(screen.getByTestId('nav-jobs'))
    const tip = await screen.findByRole('tooltip')
    expect(tip).toHaveTextContent('Jobs')
  })

  it('footer: system box, theme switch, user, version', async () => {
    renderAt('/')
    const box = screen.getByTestId('system-box')
    expect(within(box).getByText(/system/i)).toBeInTheDocument()
    await waitFor(() => expect(screen.getByTestId('gateway-status')).toHaveTextContent('Running'))
    expect(screen.getByTestId('active-sessions')).toHaveTextContent('1')
    expect(screen.getByTestId('theme-select')).toBeInTheDocument()
    expect(screen.getByTestId('user-name')).toHaveTextContent('admin')
    expect(screen.getByTestId('version')).toHaveTextContent('v0.1.0')
  })

  it('overview failure shows an unknown status, not a crash', async () => {
    mockFetch({ '/api/overview': () => ({ status: 500, body: { detail: 'x' } }) })
    renderAt('/')
    await waitFor(() => expect(screen.getByTestId('gateway-status')).toHaveTextContent('Unreachable'))
  })

  it('logout posts JSON then goes to /login', async () => {
    const fetchMock = mockFetch({ '/api/overview': OVERVIEW, 'POST /api/logout': { ok: true } })
    renderAt('/')
    await userEvent.click(screen.getByTestId('logout'))
    const call = fetchMock.mock.calls.find(([url]) => url === '/api/logout')!
    expect(call[1]!.method).toBe('POST')
    expect(new Headers(call[1]!.headers).get('Content-Type')).toBe('application/json')
    expect(call[1]!.body).toBe('{}')
    await waitFor(() => expect(assign).toHaveBeenCalledWith('/login'))
  })

  it('toggling never writes a sidebar_state cookie (prefs live in localStorage)', async () => {
    renderAt('/')
    await userEvent.click(screen.getByTestId('sidebar-toggle'))
    await userEvent.click(screen.getByTestId('sidebar-toggle'))
    expect(document.cookie).not.toContain('sidebar_state')
    await screen.findByText('Running')
  })

  it('the toggle reports aria-expanded', async () => {
    renderAt('/')
    const toggle = screen.getByTestId('sidebar-toggle')
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    await userEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    await screen.findByText('Running')
  })

  it('Ctrl/Cmd+B toggles, but not while typing in a field', async () => {
    renderAt('/')
    const sidebar = () => document.querySelector('[data-slot=sidebar]')!
    await userEvent.keyboard('{Control>}b{/Control}')
    expect(sidebar()).toHaveAttribute('data-state', 'collapsed')
    await userEvent.keyboard('{Meta>}b{/Meta}')
    expect(sidebar()).toHaveAttribute('data-state', 'expanded')
    for (const make of [
      () => document.createElement('input'),
      () => document.createElement('textarea'),
      () => {
        const div = document.createElement('div')
        div.setAttribute('contenteditable', 'true') // jsdom lacks the contentEditable IDL property
        div.tabIndex = 0
        return div
      },
    ]) {
      const field = make()
      document.body.appendChild(field)
      field.focus()
      await userEvent.keyboard('{Control>}b{/Control}')
      expect(sidebar()).toHaveAttribute('data-state', 'expanded')
      field.remove()
    }
    await screen.findByText('Running')
  })

  it('collapsed logout button shows a tooltip on hover', async () => {
    localStorage.setItem('bob.sidebar', 'false')
    renderAt('/')
    await userEvent.hover(screen.getByTestId('logout'))
    const tip = await screen.findByRole('tooltip')
    expect(tip).toHaveTextContent('Log out')
  })

  it('brand shows BOB / HARNESS', async () => {
    renderAt('/')
    expect(screen.getByTestId('brand')).toHaveTextContent(/BOB\s*HARNESS/)
    await screen.findByText('Running')
  })
})
