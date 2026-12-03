import { Outlet, useLocation } from 'react-router'
import { SidebarInset, SidebarProvider } from '@/components/ui/sidebar'
import { TooltipProvider } from '@/components/ui/tooltip'
import { AppSidebar } from '@/components/AppSidebar'
import { apiGet } from '@/lib/api'
import { navItemFor } from '@/lib/nav'
import type { Overview } from '@/lib/overview'
import { useLocalStorageBool } from '@/lib/useLocalStorageBool'
import { usePolling } from '@/lib/usePolling'

const fetchOverview = () => apiGet<Overview>('/api/overview')

/** App shell: collapsible left menu (persisted in localStorage `bob.sidebar`),
 * a header with the page title, and the routed page. */
export function AppLayout() {
  const [open, setOpen] = useLocalStorageBool('bob.sidebar', true)
  const { pathname } = useLocation()
  const overview = usePolling(fetchOverview, 10_000)
  const title = navItemFor(pathname).title

  return (
    <TooltipProvider delayDuration={0}>
      <SidebarProvider open={open} onOpenChange={setOpen}>
        <AppSidebar overview={overview.data} overviewError={overview.error} />
        <SidebarInset className="h-svh min-w-0">
          <header className="flex h-12 shrink-0 items-center border-b px-5">
            <h1 data-testid="page-title" className="text-sm font-semibold tracking-wide">
              {title}
            </h1>
          </header>
          <div className="min-h-0 flex-1 overflow-auto">
            <Outlet />
          </div>
        </SidebarInset>
      </SidebarProvider>
    </TooltipProvider>
  )
}
