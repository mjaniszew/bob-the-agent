import { Search } from 'lucide-react'
import { useMemo, useState } from 'react'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { apiGet } from '@/lib/api'
import { usePolling } from '@/lib/usePolling'

/** `GET /api/skills` item. */
export interface Skill {
  slug: string
  name: string
  description: string
}

const fetchSkills = () =>
  apiGet<{ skills: Skill[]; count: number }>('/api/skills').then((body) => body.skills ?? [])

/** Skills page (task 28 D10): search box + card grid (name, slug,
 * description clamped to 3 lines, full text in the title tooltip). */
export function SkillsPage() {
  const { data, error } = usePolling(fetchSkills, 30_000)
  const [query, setQuery] = useState('')
  const skills = useMemo(() => data ?? [], [data])
  const needle = query.trim().toLowerCase()
  const shown = useMemo(
    () =>
      needle
        ? skills.filter((skill) =>
            [skill.name, skill.slug, skill.description].some((field) =>
              field.toLowerCase().includes(needle),
            ),
          )
        : skills,
    [skills, needle],
  )

  return (
    <div data-testid="skills-page" className="space-y-3 p-5">
      <div className="flex items-center justify-between gap-3">
        <div className="relative w-full max-w-sm">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            data-testid="skills-search"
            type="search"
            aria-label="Search skills"
            placeholder="Search skills…"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            className="pl-8 font-mono text-xs"
          />
        </div>
        <span
          data-testid="skills-count"
          className="rounded-sm border px-2 py-0.5 font-mono text-[11px] text-muted-foreground"
        >
          {needle ? `${shown.length} / ${skills.length} skills` : `${skills.length} skills`}
        </span>
      </div>

      {error && (
        <p data-testid="skills-error" role="alert" className="rounded-md border border-red-600/30 bg-red-500/5 px-3 py-2 font-mono text-xs text-red-700 dark:text-red-400">
          [error] {error.message}
        </p>
      )}

      {!data && !error && (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-28 rounded-md" />
          ))}
        </div>
      )}

      {data && shown.length === 0 && (
        <p data-testid="skills-empty" className="rounded-md border border-dashed py-10 text-center text-xs text-muted-foreground">
          {skills.length === 0 ? 'no skills yet' : `no skills match “${query.trim()}”`}
        </p>
      )}

      {shown.length > 0 && (
        <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {shown.map((skill) => (
            <li
              key={skill.slug}
              data-testid="skill-card"
              className="flex flex-col gap-1.5 rounded-md border bg-card px-4 py-3"
            >
              <div className="flex items-baseline justify-between gap-2">
                <h2 className="truncate text-sm font-medium">{skill.name}</h2>
                <span className="shrink-0 font-mono text-[11px] text-muted-foreground">{skill.slug}</span>
              </div>
              <p
                data-testid="skill-description"
                title={skill.description}
                className="line-clamp-3 text-xs leading-relaxed text-muted-foreground"
              >
                {skill.description}
              </p>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
