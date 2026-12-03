import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ThemeSelect } from './ThemeSelect'

describe('ThemeSelect', () => {
  afterEach(() => {
    delete (window as { bobTheme?: unknown }).bobTheme
  })

  it('offers System / Light / Dark and shows the current mode', () => {
    window.bobTheme = { mode: () => 'dark', set: vi.fn() }
    render(<ThemeSelect />)
    const select = screen.getByTestId('theme-select') as HTMLSelectElement
    const labels = Array.from(select.options).map((o) => o.textContent)
    expect(labels).toEqual(['System', 'Light', 'Dark'])
    expect(select.value).toBe('dark')
  })

  it('changing the option calls bobTheme.set', async () => {
    const set = vi.fn()
    window.bobTheme = { mode: () => 'system', set }
    render(<ThemeSelect />)
    await userEvent.selectOptions(screen.getByTestId('theme-select'), 'light')
    expect(set).toHaveBeenCalledWith('light')
    expect((screen.getByTestId('theme-select') as HTMLSelectElement).value).toBe('light')
  })

  it('re-syncs from the theme mode on pageshow', () => {
    let mode = 'light'
    window.bobTheme = { mode: () => mode, set: vi.fn() }
    render(<ThemeSelect />)
    expect((screen.getByTestId('theme-select') as HTMLSelectElement).value).toBe('light')
    mode = 'dark'
    act(() => {
      window.dispatchEvent(new Event('pageshow'))
    })
    expect((screen.getByTestId('theme-select') as HTMLSelectElement).value).toBe('dark')
  })
})
