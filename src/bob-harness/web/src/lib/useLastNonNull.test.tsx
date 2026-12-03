import { renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { useLastNonNull } from './useLastNonNull'

describe('useLastNonNull', () => {
  it('keeps the last non-null value (sheet titles stay during the close animation)', () => {
    const { result, rerender } = renderHook(({ v }) => useLastNonNull(v), {
      initialProps: { v: null as string | null },
    })
    expect(result.current).toBeNull()
    rerender({ v: 'A' })
    expect(result.current).toBe('A')
    rerender({ v: null })
    expect(result.current).toBe('A')
    rerender({ v: 'B' })
    expect(result.current).toBe('B')
  })
})
