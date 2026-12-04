import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { type SessionRow, SessionsPanel } from './SessionsPanel'

const NOW = Date.parse('2026-12-03T12:00:00Z')
const XSS = '<img src=x onerror=alert(1)>'

const ROWS: SessionRow[] = [
  { session_id: 'AAAAAAAA', state: 'idle', title: 'Old one', created: null, updated: '2026-12-01T12:00:00Z', archived: false },
  { session_id: 'BBBBBBBB', state: 'agent_running', title: 'Newest', created: null, updated: '2026-12-03T11:50:00Z', archived: false, running: true, stoppable: true },
  { session_id: 'CCCCCCCC', state: 'idle', title: null, created: null, updated: '2026-12-03T07:00:00Z', archived: false },
]

function setup(props: Partial<Parameters<typeof SessionsPanel>[0]> = {}) {
  const handlers = {
    onRefresh: vi.fn(),
    onNewChat: vi.fn(),
    onContinue: vi.fn(),
  }
  render(
    <SessionsPanel rows={ROWS} currentId="BBBBBBBB" now={NOW} {...handlers} {...props} />,
  )
  return handlers
}

beforeEach(() => localStorage.clear())

describe('SessionsPanel', () => {
  it('lists rows newest first with title (or id), relative time and state', () => {
    setup()
    const rows = screen.getAllByTestId('session-row')
    expect(rows.map((r) => within(r).getByTestId('session-title').textContent)).toEqual([
      'Newest',
      'CCCCCCCC',
      'Old one',
    ])
    expect(rows[0]).toHaveTextContent('10m ago')
    expect(rows[0]).toHaveTextContent('agent_running')
    expect(rows[2]).toHaveTextContent('2d ago')
    expect(screen.getByText('Sessions')).toBeInTheDocument()
  })

  it('a running row shows a running badge; idle rows do not', () => {
    setup()
    const rows = screen.getAllByTestId('session-row')
    expect(within(rows[0]).getByTestId('session-running')).toHaveTextContent('running')
    expect(within(rows[1]).queryByTestId('session-running')).toBeNull()
    expect(within(rows[2]).queryByTestId('session-running')).toBeNull()
  })

  it('highlights the current session', () => {
    setup()
    const rows = screen.getAllByTestId('session-row')
    expect(rows[0].dataset.current).toBe('true')
    expect(rows[1].dataset.current).toBe('false')
  })

  it('New chat and refresh call their handlers', async () => {
    const user = userEvent.setup()
    const h = setup()
    await user.click(screen.getByTestId('sessions-new'))
    expect(h.onNewChat).toHaveBeenCalledOnce()
    await user.click(screen.getByTestId('sessions-refresh'))
    expect(h.onRefresh).toHaveBeenCalledOnce()
  })

  it('a row opens the continue dialog; Cancel does nothing, Continue continues', async () => {
    const user = userEvent.setup()
    const h = setup()
    await user.click(screen.getAllByTestId('session-row')[2])
    let dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('Continue session ‹Old one›?')
    await user.click(within(dialog).getByTestId('continue-cancel'))
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(h.onContinue).not.toHaveBeenCalled()

    await user.click(screen.getAllByTestId('session-row')[2])
    dialog = await screen.findByRole('alertdialog')
    await user.click(within(dialog).getByTestId('continue-confirm'))
    expect(h.onContinue).toHaveBeenCalledWith('AAAAAAAA')
    expect(screen.queryByRole('alertdialog')).toBeNull()
  })

  it('R10: a hostile title renders literally in the list and the dialog', async () => {
    const user = userEvent.setup()
    setup({ rows: [{ ...ROWS[0], title: XSS }] })
    const row = screen.getByTestId('session-row')
    expect(within(row).getByTestId('session-title').textContent).toBe(XSS)
    expect(row.querySelector('img')).toBeNull()
    await user.click(row)
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog.textContent).toContain(`‹${XSS}›`)
    expect(dialog.querySelector('img')).toBeNull()
    expect(document.querySelector('img')).toBeNull()
  })

  it('collapse leaves only the expand icon and persists in localStorage', async () => {
    const user = userEvent.setup()
    setup()
    const panel = screen.getByTestId('sessions-panel')
    expect(panel.dataset.state).toBe('expanded')
    await user.click(screen.getByTestId('sessions-collapse'))
    expect(panel.dataset.state).toBe('collapsed')
    expect(localStorage.getItem('bob.sessionsPanel')).toBe('false')
    expect(screen.queryAllByTestId('session-row')).toHaveLength(0)
    expect(screen.queryByTestId('sessions-new')).toBeNull()
    expect(screen.queryByTestId('sessions-collapse')).toBeNull()
    expect(screen.getByTestId('sessions-expand')).toBeInTheDocument()
    expect(panel.className).toContain('w-10')
    await user.click(screen.getByTestId('sessions-expand'))
    expect(panel.dataset.state).toBe('expanded')
    expect(localStorage.getItem('bob.sessionsPanel')).toBe('true')
  })

  it('starts collapsed when localStorage says so', () => {
    localStorage.setItem('bob.sessionsPanel', 'false')
    setup()
    expect(screen.getByTestId('sessions-panel').dataset.state).toBe('collapsed')
  })

  it('shows an empty hint and an error line', () => {
    setup({ rows: [], error: new Error('boom') })
    expect(screen.getByText('no sessions yet')).toBeInTheDocument()
    expect(screen.getByText(/boom/)).toBeInTheDocument()
  })
})

describe('SessionsPanel — locked chat', () => {
  it('Continue is disabled while the chat is locked (restore/switch in flight)', async () => {
    const user = userEvent.setup()
    const onContinue = vi.fn()
    render(
      <SessionsPanel rows={ROWS} currentId={null} now={NOW} locked onRefresh={vi.fn()} onNewChat={vi.fn()} onContinue={onContinue} />,
    )
    await user.click(screen.getAllByTestId('session-row')[1])
    const confirm = await screen.findByTestId('continue-confirm')
    expect(confirm).toBeDisabled()
    await user.click(confirm)
    expect(onContinue).not.toHaveBeenCalled()
  })
})
