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

  it('a run owned by the task loop has no Stop button', () => {
    render(<RunBanner run={{ ...RUN, owned: false }} receivedAt={0} clock={() => 0} onStop={vi.fn()} />)
    expect(screen.getByTestId('run-banner')).toHaveTextContent('agent running: opencode')
    expect(screen.queryByTestId('run-stop')).toBeNull()
  })

  it('renders nothing without a run', () => {
    const { container } = render(<RunBanner run={null} receivedAt={0} onStop={vi.fn()} />)
    expect(container).toBeEmptyDOMElement()
  })
})
