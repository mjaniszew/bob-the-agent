import { useRef } from 'react'

/** The last non-null value seen — keeps a sheet's title while it animates
 * closed after its id prop went back to null. */
export function useLastNonNull<T>(value: T | null): T | null {
  const last = useRef<T | null>(value)
  if (value !== null) last.current = value
  return last.current
}
