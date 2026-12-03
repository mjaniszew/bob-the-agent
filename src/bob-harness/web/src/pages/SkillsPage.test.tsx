import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { mockFetch } from '@/test/fetchMock'
import { SkillsPage } from './SkillsPage'

const LONG = 'Extract tables and text from PDF files. '.repeat(20)
const SKILLS = [
  { slug: 'web-search', name: 'Web search', description: 'Search the web and cite sources.' },
  { slug: 'pdf-extract', name: 'PDF extract', description: LONG },
  { slug: 's3-upload', name: 'S3 upload', description: 'Upload results to an AWS bucket.' },
  { slug: 'xss', name: '<img src=x onerror=alert(1)>', description: '<b>bold?</b>' },
]

const cards = () => screen.getAllByTestId('skill-card')

describe('SkillsPage', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('renders a card per skill: name, mono slug, clamped description with full title', async () => {
    mockFetch({ '/api/skills': { skills: SKILLS, count: 4 } })
    render(<SkillsPage />)
    expect(screen.getByTestId('skills-page')).toBeInTheDocument()
    await waitFor(() => expect(cards()).toHaveLength(4))
    const pdf = cards()[1]
    expect(within(pdf).getByText('PDF extract')).toBeInTheDocument()
    expect(within(pdf).getByText('pdf-extract')).toHaveClass('font-mono')
    const desc = within(pdf).getByTestId('skill-description')
    expect(desc).toHaveClass('line-clamp-3')
    expect(desc).toHaveAttribute('title', LONG)
    expect(screen.getByTestId('skills-count')).toHaveTextContent('4 skills')
  })

  it('renders names and descriptions as literal text', async () => {
    mockFetch({ '/api/skills': { skills: SKILLS, count: 4 } })
    render(<SkillsPage />)
    await waitFor(() => expect(cards()).toHaveLength(4))
    const xss = cards()[3]
    expect(xss).toHaveTextContent('<img src=x onerror=alert(1)>')
    expect(xss.querySelector('img, b')).toBeNull()
  })

  it('search filters by name, slug or description, case-insensitive', async () => {
    mockFetch({ '/api/skills': { skills: SKILLS, count: 4 } })
    const user = userEvent.setup()
    render(<SkillsPage />)
    await waitFor(() => expect(cards()).toHaveLength(4))
    const search = screen.getByTestId('skills-search')
    await user.type(search, 'web SEARCH')
    expect(cards()).toHaveLength(1)
    expect(cards()[0]).toHaveTextContent('Web search')
    await user.clear(search)
    await user.type(search, 'S3-UP')
    expect(cards()).toHaveLength(1)
    await user.clear(search)
    await user.type(search, 'aws bucket')
    expect(cards()[0]).toHaveTextContent('S3 upload')
    expect(screen.getByTestId('skills-count')).toHaveTextContent('1 / 4 skills')
    await user.clear(search)
    await user.type(search, 'nothing-matches')
    expect(screen.queryAllByTestId('skill-card')).toHaveLength(0)
    expect(screen.getByTestId('skills-empty')).toHaveTextContent('no skills match')
  })

  it('shows an empty state when no skills exist', async () => {
    mockFetch({ '/api/skills': { skills: [], count: 0 } })
    render(<SkillsPage />)
    expect(await screen.findByTestId('skills-empty')).toHaveTextContent('no skills yet')
    expect(screen.getByTestId('skills-count')).toHaveTextContent('0 skills')
  })

  it('shows an error', async () => {
    mockFetch({ '/api/skills': () => ({ status: 500, body: { detail: 'skills dir unreadable' } }) })
    render(<SkillsPage />)
    expect(await screen.findByTestId('skills-error')).toHaveTextContent('skills dir unreadable')
  })
})
