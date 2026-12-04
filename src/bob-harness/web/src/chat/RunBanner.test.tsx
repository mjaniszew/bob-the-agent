import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { RunSnapshot } from './chatReducer'
import { RunBanner } from './RunBanner'

const RUN: RunSnapshot = {
  agent: 'opencode',
  pipeline: 'coding',
  surface: 'web',
  started_at: '2026-12-04T10:00:00Z',
  elapsed_s: 240,
  last_status: '[status] step 2/5 build',
  queued: 0,
  owned: true,
}

afterEach(() => {
  vi.useRealTimers()
})

describe('RunBanner', () => {
  it('shows agent, pipeline, elapsed (snapshot + local delta) and the last status', () => {
    render(<RunBanner run={RUN} receivedAt={1000} clock={() => 1000} onStop={vi.fn()} />)
    expect(screen.getByTestId('run-banner')).toHaveTextContent(
      'agent running: opencode (pipeline coding) · 4m · last: [status] step 2/5 build',
    )
    expect(screen.getByRole('button', { name: 'Stop' })).toBeInTheDocument()
  })

  it('ticks the elapsed time locally every second', () => {
    vi.useFakeTimers()
    let t = 1000
    render(<RunBanner run={RUN} receivedAt={1000} clock={() => t} onStop={vi.fn()} />)
    t += 65_000
    act(() => {
      vi.advanceTimersByTime(1000)
    })
    expect(screen.getByTestId('run-banner')).toHaveTextContent('· 5m 5s ·')
  })

  it('omits the pipeline and last status when unknown', () => {
    render(
      <RunBanner
        run={{ ...RUN, pipeline: null, last_status: null, elapsed_s: 3 }}
        receivedAt={0}
        clock={() => 0}
        onStop={vi.fn()}
      />,
    )
    expect(screen.getByTestId('run-banner').textContent).toMatch(/agent running: opencode · 3s\s*Stop$/)
  })

  it('Stop asks for confirmation; Cancel does nothing, confirming calls onStop', async () => {
    const user = userEvent.setup()
    const onStop = vi.fn()
    render(<RunBanner run={RUN} receivedAt={0} clock={() => 0} onStop={onStop} />)
    await user.click(screen.getByTestId('run-stop'))
    expect(await screen.findByRole('alertdialog')).toHaveTextContent('Stop the running agent?')
    await user.click(screen.getByTestId('stop-cancel'))
    expect(onStop).not.toHaveBeenCalled()
    await user.click(screen.getByTestId('run-stop'))
    await user.click(await screen.findByTestId('stop-confirm'))
    expect(onStop).toHaveBeenCalledOnce()
  })

  it('a run owned by the task loop/scheduler is read-only: no Stop, no elapsed', () => {
    const synthetic: RunSnapshot = {
      agent: null, pipeline: null, surface: null, started_at: null,
      elapsed_s: null, last_status: null, queued: 0, owned: false,
    }
    render(<RunBanner run={synthetic} receivedAt={0} clock={() => 0} onStop={vi.fn()} />)
    expect(screen.getByTestId('run-banner').textContent?.trim()).toBe('●agent running (task loop/scheduler)')
    expect(screen.queryByTestId('run-stop')).toBeNull()
    expect(screen.queryByTestId('run-elapsed')).toBeNull()
  })

  it('an owned run without elapsed_s shows no elapsed time', () => {
    render(<RunBanner run={{ ...RUN, elapsed_s: null, last_status: null }} receivedAt={0} clock={() => 0} onStop={vi.fn()} />)
    expect(screen.queryByTestId('run-elapsed')).toBeNull()
    expect(screen.getByTestId('run-banner-text')).toHaveTextContent(/^agent running: opencode \(pipeline coding\)$/)
  })

  it('renders nothing without a run', () => {
    const { container } = render(<RunBanner run={null} receivedAt={0} onStop={vi.fn()} />)
    expect(container).toBeEmptyDOMElement()
  })
})

describe('RunBanner — a11y and clock reset', () => {
  it('announces agent + last status only; the ticking elapsed time is not live', () => {
    render(<RunBanner run={RUN} receivedAt={0} clock={() => 0} onStop={vi.fn()} />)
    expect(screen.getByTestId('run-banner')).not.toHaveAttribute('role')
    const status = screen.getByRole('status')
    expect(status).toHaveTextContent('agent running: opencode (pipeline coding)')
    expect(status).toHaveTextContent('last: [status] step 2/5 build')
    const elapsed = screen.getByTestId('run-elapsed')
    expect(elapsed).toHaveAttribute('aria-live', 'off')
    expect(elapsed).toHaveTextContent('4m')
  })

  it('a new snapshot (receivedAt changes) re-reads the clock at once', () => {
    let t = 0
    const clock = () => t
    const { rerender } = render(<RunBanner run={RUN} receivedAt={0} clock={clock} onStop={vi.fn()} />)
    t = 5000
    rerender(<RunBanner run={{ ...RUN, elapsed_s: 100 }} receivedAt={2000} clock={clock} onStop={vi.fn()} />)
    expect(screen.getByTestId('run-elapsed')).toHaveTextContent('1m 43s')
  })
})
