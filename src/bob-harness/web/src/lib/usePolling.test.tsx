import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { usePolling } from './usePolling'

function setHidden(hidden: boolean) {
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden })
}

describe('usePolling', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    setHidden(false)
  })
  afterEach(() => {
    vi.useRealTimers()
    setHidden(false)
  })

  it('calls immediately, then on every interval', async () => {
    const fn = vi.fn().mockResolvedValue(1)
    const { result } = renderHook(() => usePolling(fn, 5000))
    expect(result.current.loading).toBe(true)
    await waitFor(() => expect(result.current.data).toBe(1))
    expect(result.current.loading).toBe(false)
    expect(fn).toHaveBeenCalledTimes(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(fn).toHaveBeenCalledTimes(2)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(fn).toHaveBeenCalledTimes(3)
  })

  it('skips ticks while the tab is hidden', async () => {
    const fn = vi.fn().mockResolvedValue(1)
    renderHook(() => usePolling(fn, 5000))
    await waitFor(() => expect(fn).toHaveBeenCalledTimes(1))
    setHidden(true)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15000)
    })
    expect(fn).toHaveBeenCalledTimes(1)
    setHidden(false)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(fn).toHaveBeenCalledTimes(2)
  })

  it('exposes errors and keeps the last good data', async () => {
    const fn = vi.fn().mockResolvedValueOnce('a').mockRejectedValueOnce(new Error('down'))
    const { result } = renderHook(() => usePolling(fn, 5000))
    await waitFor(() => expect(result.current.data).toBe('a'))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(result.current.error?.message).toBe('down')
    expect(result.current.data).toBe('a')
  })

  it('refresh() fetches right away', async () => {
    const fn = vi.fn().mockResolvedValue(1)
    const { result } = renderHook(() => usePolling(fn, 5000))
    await waitFor(() => expect(fn).toHaveBeenCalledTimes(1))
    await act(async () => {
      await result.current.refresh()
    })
    expect(fn).toHaveBeenCalledTimes(2)
  })

  it('stops polling on unmount', async () => {
    const fn = vi.fn().mockResolvedValue(1)
    const { unmount } = renderHook(() => usePolling(fn, 5000))
    await waitFor(() => expect(fn).toHaveBeenCalledTimes(1))
    unmount()
    await vi.advanceTimersByTimeAsync(20000)
    expect(fn).toHaveBeenCalledTimes(1)
  })
})
