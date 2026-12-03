import { createContext, useContext, type ReactNode } from 'react'
import { apiGet } from '@/lib/api'
import type { Overview } from '@/lib/overview'
import { usePolling, type Polling } from '@/lib/usePolling'

const fetchOverview = () => apiGet<Overview>('/api/overview')

const OverviewContext = createContext<Polling<Overview> | null>(null)

/** Polls `GET /api/overview` every 10 s ONCE for the whole app shell; the
 * sidebar and the Home dashboard both read it via `useOverview()`. */
export function OverviewProvider({ children }: { children: ReactNode }) {
  const overview = usePolling(fetchOverview, 10_000)
  return <OverviewContext.Provider value={overview}>{children}</OverviewContext.Provider>
}

/** The shared overview poll; must be rendered inside `OverviewProvider`. */
export function useOverview(): Polling<Overview> {
  const value = useContext(OverviewContext)
  if (value === null) throw new Error('useOverview must be used inside <OverviewProvider>')
  return value
}
