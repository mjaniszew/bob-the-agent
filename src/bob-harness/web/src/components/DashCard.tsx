import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'

/** Dense dashboard panel: thin border, uppercase mono heading, optional
 * action on the right of the heading. */
export function DashCard({
  title,
  action,
  children,
  className,
  ...rest
}: {
  title: ReactNode
  action?: ReactNode
  children: ReactNode
  className?: string
  'data-testid'?: string
}) {
  return (
    <section
      className={cn('flex flex-col rounded-md border bg-card text-card-foreground', className)}
      {...rest}
    >
      <header className="flex h-9 items-center justify-between border-b px-3">
        <h2 className="font-mono text-[11px] font-medium tracking-widest text-muted-foreground uppercase">
          {title}
        </h2>
        {action}
      </header>
      <div className="flex-1 p-3">{children}</div>
    </section>
  )
}
