import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import { useLocalStorageBool } from './useLocalStorageBool'

describe('useLocalStorageBool', () => {
  beforeEach(() => localStorage.clear())

  it('uses the default when nothing is stored', () => {
    const { result } = renderHook(() => useLocalStorageBool('bob.x', true))
    expect(result.current[0]).toBe(true)
  })

  it('reads a stored value', () => {
    localStorage.setItem('bob.x', 'false')
    const { result } = renderHook(() => useLocalStorageBool('bob.x', true))
    expect(result.current[0]).toBe(false)
  })

  it('ignores garbage', () => {
    localStorage.setItem('bob.x', 'maybe')
    const { result } = renderHook(() => useLocalStorageBool('bob.x', false))
    expect(result.current[0]).toBe(false)
  })

  it('persists updates', () => {
    const { result } = renderHook(() => useLocalStorageBool('bob.x', true))
    act(() => result.current[1](false))
    expect(result.current[0]).toBe(false)
    expect(localStorage.getItem('bob.x')).toBe('false')
  })
})
