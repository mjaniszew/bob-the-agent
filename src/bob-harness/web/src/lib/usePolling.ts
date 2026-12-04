import { useCallback, useEffect, useRef, useState } from 'react'

export interface Polling<T> {
  data: T | undefined
  error: Error | undefined
  loading: boolean
  refresh: () => Promise<void>
}

/**
 * Call `fn` now and then every `intervalMs`; ticks are skipped while the tab
 * is hidden. The last good `data` is kept when a later call fails.
 */
export function usePolling<T>(fn: () => Promise<T>, intervalMs: number): Polling<T> {
  const [data, setData] = useState<T | undefined>(undefined)
  const [error, setError] = useState<Error | undefined>(undefined)
  const [loading, setLoading] = useState(true)
  const fnRef = useRef(fn)
  const alive = useRef(true)
  fnRef.current = fn

  const refresh = useCallback(async () => {
    try {
      const value = await fnRef.current()
      if (!alive.current) return
      setData(value)
      setError(undefined)
    } catch (err) {
      if (!alive.current) return
      setError(err instanceof Error ? err : new Error(String(err)))
    } finally {
      if (alive.current) setLoading(false)
    }
  }, [])

  useEffect(() => {
    alive.current = true
    void refresh()
    const timer = setInterval(() => {
      if (!document.hidden) void refresh()
    }, intervalMs)
    return () => {
      alive.current = false
      clearInterval(timer)
    }
  }, [refresh, intervalMs])

  return { data, error, loading, refresh }
}
