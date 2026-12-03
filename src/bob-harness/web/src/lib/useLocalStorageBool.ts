import { useCallback, useState } from 'react'

function read(key: string, fallback: boolean): boolean {
  try {
    const raw = localStorage.getItem(key)
    if (raw === 'true') return true
    if (raw === 'false') return false
  } catch {
    // storage unavailable (privacy mode): use the default
  }
  return fallback
}

/** A boolean UI preference persisted in localStorage (not security relevant). */
export function useLocalStorageBool(
  key: string,
  fallback: boolean,
): [boolean, (value: boolean) => void] {
  const [value, setValue] = useState(() => read(key, fallback))
  const update = useCallback(
    (next: boolean) => {
      setValue(next)
      try {
        localStorage.setItem(key, String(next))
      } catch {
        // ignore
      }
    },
    [key],
  )
  return [value, update]
}
