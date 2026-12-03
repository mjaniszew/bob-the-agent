import { act, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { TaskDetailSheet } from './TaskDetailSheet'
import type { TaskDetail } from './tasks'

function detail(id: string, extra: Partial<TaskDetail> = {}): TaskDetail {
  return {
    task_id: id,
    state: 'DONE',
    task: { description: `desc ${id}`, origin: 'user', parent: null, depth: 0, depends_on: [], oneway: false },
    events: [],
    result_md: false,
    result_md_bytes: null,
    ...extra,
  }
}

/** fetch stub whose answers are resolved by hand, per URL, in any order. */
function deferredFetch() {
  const pending = new Map<string, Array<(body: unknown) => void>>()
  const fn = vi.fn(
    (input: RequestInfo | URL) =>
      new Promise<Response>((resolve) => {
        const url = String(input)
        pending.set(url, [
          ...(pending.get(url) ?? []),
          (body) => resolve(new Response(JSON.stringify(body), { status: 200 })),
        ])
      }),
  )
  vi.stubGlobal('fetch', fn)
  return {
    fn,
    async resolve(url: string, body: unknown) {
      const queue = pending.get(url) ?? []
      const next = queue.shift()
      if (!next) throw new Error(`no pending fetch for ${url}`)
      await act(async () => next(body))
    },
  }
}

const noop = () => {}

describe('TaskDetailSheet', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('ignores a stale detail answer: open A, open B, B resolves, A resolves -> B shown', async () => {
    const fetches = deferredFetch()
    const { rerender } = render(<TaskDetailSheet taskId="TASKAAAA" onClose={noop} onAnswered={noop} />)
    rerender(<TaskDetailSheet taskId="TASKBBBB" onClose={noop} onAnswered={noop} />)
    await fetches.resolve('/api/task/TASKBBBB', detail('TASKBBBB'))
    await fetches.resolve('/api/task/TASKAAAA', detail('TASKAAAA'))
    const sheet = screen.getByTestId('task-sheet')
    await waitFor(() => expect(sheet).toHaveTextContent('desc TASKBBBB'))
    expect(sheet).not.toHaveTextContent('desc TASKAAAA')
  })

  it('ignores a stale error for a previous task', async () => {
    const fn = vi.fn(async (input: RequestInfo | URL) =>
      String(input).includes('TASKAAAA')
        ? new Response(JSON.stringify({ detail: 'old boom' }), { status: 500 })
        : new Response(JSON.stringify(detail('TASKBBBB')), { status: 200 }),
    )
    vi.stubGlobal('fetch', fn)
    const { rerender } = render(<TaskDetailSheet taskId="TASKAAAA" onClose={noop} onAnswered={noop} />)
    rerender(<TaskDetailSheet taskId="TASKBBBB" onClose={noop} onAnswered={noop} />)
    const sheet = screen.getByTestId('task-sheet')
    await waitFor(() => expect(sheet).toHaveTextContent('desc TASKBBBB'))
    expect(sheet).not.toHaveTextContent('old boom')
  })

  it('null result bytes and unparsable event times show n/a', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify(
            detail('TASKAAAA', {
              result_md: true,
              result_md_bytes: null,
              events: [{ kind: 'transition', ts: 'garbage', data: null }],
            }),
          ),
        ),
      ),
    )
    render(<TaskDetailSheet taskId="TASKAAAA" onClose={noop} onAnswered={noop} />)
    const sheet = screen.getByTestId('task-sheet')
    const result = await within(sheet).findByTestId('task-field-result')
    expect(result).toHaveTextContent('result.md · n/a')
    expect(result.textContent).not.toMatch(/—|NaN/)
    expect(within(sheet).getByTestId('task-events')).toHaveTextContent('n/a')
    expect(within(sheet).getByTestId('task-events')).not.toHaveTextContent('garbage')
  })

  it('reloads the open task when the refresh key changes', async () => {
    const fn = vi.fn(async () => new Response(JSON.stringify(detail('TASKAAAA'))))
    vi.stubGlobal('fetch', fn)
    const { rerender } = render(
      <TaskDetailSheet taskId="TASKAAAA" refreshKey={1} onClose={noop} onAnswered={noop} />,
    )
    await screen.findByText('desc TASKAAAA')
    expect(fn).toHaveBeenCalledTimes(1)
    rerender(<TaskDetailSheet taskId="TASKAAAA" refreshKey={2} onClose={noop} onAnswered={noop} />)
    await waitFor(() => expect(fn).toHaveBeenCalledTimes(2))
  })
})
