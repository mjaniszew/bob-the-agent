import type { ReactNode } from 'react'

/** One label/value row of a detail sheet (uppercase mono label). */
export function DetailField({
  label,
  testId,
  children,
}: {
  label: string
  testId?: string
  children: ReactNode
}) {
  return (
    <div data-testid={testId} className="grid grid-cols-[7.5rem_1fr] gap-3 py-1.5 text-xs">
      <dt className="font-mono tracking-wider text-muted-foreground uppercase">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  )
}

/** Uppercase mono section heading inside a sheet. */
export function SheetSection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-2">
      <h3 className="border-b pb-1 font-mono text-[11px] font-medium tracking-widest text-muted-foreground uppercase">
        {title}
      </h3>
      {children}
    </section>
  )
}
