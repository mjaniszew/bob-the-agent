import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { StateBadge, stateTone } from './StateBadge'

describe('StateBadge', () => {
  it.each([
    ['DONE', 'ok'],
    ['ok', 'ok'],
    ['FAILED', 'error'],
    ['error', 'error'],
    ['INTERRUPTED', 'error'],
    ['WAITING_INPUT', 'waiting'],
    ['RUNNING', 'neutral'],
    ['appeared', 'neutral'],
    ['something-else', 'neutral'],
  ])('%s -> %s tone', (state, tone) => {
    expect(stateTone(state)).toBe(tone)
  })

  it('renders the state text with its tone', () => {
    render(<StateBadge state="WAITING_INPUT" />)
    const badge = screen.getByTestId('state-badge')
    expect(badge).toHaveTextContent('WAITING_INPUT')
    expect(badge.dataset.tone).toBe('waiting')
  })

  it('renders n/a for a missing state', () => {
    render(<StateBadge state={null} />)
    expect(screen.getByTestId('state-badge')).toHaveTextContent('n/a')
  })
})

describe('StateBadge scheduler outcomes', () => {
  it.each([
    ['fired', 'ok'],
    ['error', 'error'],
    ['misfire_skip', 'waiting'],
  ])('%s -> %s tone', (state, tone) => {
    expect(stateTone(state)).toBe(tone)
  })
})
