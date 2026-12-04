import { Link, useLocation } from 'react-router'
import { LogOut } from 'lucide-react'
import { cn } from 'cn'
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarSeparator,
  SidebarTrigger,
  useSidebar,
} from '@/components/ui/sidebar'
import { ThemeSelect } from '@/components/ThemeSelect'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { apiPost } from '@/lib/api'
import { NAV_ITEMS, navItemFor } from '@/lib/nav'
import type { Overview } from '@/lib/overview'

const HIDE_COLLAPSED = 'group-data-[collapsible=icon]:hidden'

export interface AppSidebarProps {
  overview: Overview | undefined
  overviewError: Error | undefined
}

async function logout() {
  try {
    await apiPost('/api/logout', {}, { redirectOn401: false })
  } finally {
    location.assign('/login')
  }
}

function GatewayStatus({ overview, error }: { overview?: Overview; error?: Error }) {
  if (error && !overview) {
    return <span className="text-status-error">Unreachable</span>
  }
  if (!overview) return <span className="text-muted-foreground">…</span>
  const running = overview.status === 'running'
  return (
    <span className={running ? 'text-status-ok' : 'text-status-warn'}>
      {running ? 'Running' : overview.status}
    </span>
  )
}

/** Left menu: brand + collapse, nav, system box, theme, user/logout, version. */
export function AppSidebar({ overview, overviewError }: AppSidebarProps) {
  const { pathname } = useLocation()
  const active = navItemFor(pathname)
  const { state, isMobile } = useSidebar()

  return (
    <Sidebar collapsible="icon" data-testid="sidebar">
      <SidebarHeader className="flex-row items-start justify-between gap-1 px-3 pt-3 group-data-[collapsible=icon]:flex-col group-data-[collapsible=icon]:items-center group-data-[collapsible=icon]:px-2">
        <Link
          to="/"
          data-testid="brand"
          aria-label="bob-harness home"
          className="font-heading text-[15px] leading-[0.95] font-extrabold tracking-wide text-sidebar-foreground uppercase"
        >
          <span className={cn('block', HIDE_COLLAPSED)}>
            BOB
            <br />
            HARNESS
          </span>
          <span
            aria-hidden
            className="hidden size-8 place-items-center rounded-md border border-sidebar-border text-sm group-data-[collapsible=icon]:grid"
          >
            B
          </span>
        </Link>
        <SidebarTrigger
          data-testid="sidebar-toggle"
          aria-label="Toggle menu"
          className="text-muted-foreground hover:text-sidebar-foreground"
        />
      </SidebarHeader>
      <SidebarSeparator className="mx-0" />
      <SidebarContent>
        <SidebarGroup>
          <SidebarMenu>
            {NAV_ITEMS.map((item) => (
              <SidebarMenuItem key={item.key}>
                <SidebarMenuButton
                  asChild
                  isActive={item.key === active.key}
                  tooltip={item.title}
                  data-testid={`nav-${item.key}`}
                  className="text-xs font-medium tracking-[0.12em] uppercase"
                >
                  <Link to={item.path}>
                    <item.icon aria-hidden />
                    <span data-testid="nav-label">{item.title}</span>
                  </Link>
                </SidebarMenuButton>
              </SidebarMenuItem>
            ))}
          </SidebarMenu>
        </SidebarGroup>
      </SidebarContent>
      <SidebarFooter className="gap-0 p-0 text-xs">
        <div
          data-testid="system-box"
          className={cn('space-y-0.5 border-t border-sidebar-border px-3 py-3', HIDE_COLLAPSED)}
        >
          <div className="mb-1 text-[11px] font-medium tracking-wide text-muted-foreground">
            System
          </div>
          <div>
            Gateway Status:{' '}
            <span data-testid="gateway-status" className="font-medium">
              <GatewayStatus overview={overview} error={overviewError} />
            </span>
          </div>
          <div>
            Active Sessions:{' '}
            <span data-testid="active-sessions">{overview ? overview.sessions.active : '–'}</span>
          </div>
        </div>
        <div className={cn('border-t border-sidebar-border px-3 py-2', HIDE_COLLAPSED)}>
          <ThemeSelect />
        </div>
        <div className="flex items-center justify-between gap-2 border-t border-sidebar-border px-3 py-2 group-data-[collapsible=icon]:justify-center group-data-[collapsible=icon]:px-2">
          <div className={cn('min-w-0', HIDE_COLLAPSED)}>
            <div data-testid="user-name" className="truncate font-medium">
              {overview?.user ?? ''}
            </div>
            <div className="text-[11px] text-muted-foreground">via password</div>
          </div>
          <Tooltip>
            <TooltipTrigger asChild>
              <button
                type="button"
                data-testid="logout"
                aria-label="Log out"
                onClick={() => void logout()}
                className="grid size-7 shrink-0 place-items-center rounded-md text-muted-foreground hover:bg-sidebar-accent hover:text-sidebar-foreground focus-visible:ring-2 focus-visible:ring-sidebar-ring focus-visible:outline-none"
              >
                <LogOut className="size-4" aria-hidden />
              </button>
            </TooltipTrigger>
            <TooltipContent side="right" align="center" hidden={state !== 'collapsed' || isMobile}>
              Log out
            </TooltipContent>
          </Tooltip>
        </div>
        <div
          className={cn(
            'flex items-center justify-between border-t border-sidebar-border px-3 py-2 text-[11px] text-muted-foreground',
            HIDE_COLLAPSED,
          )}
        >
          <span data-testid="version">{overview ? `v${overview.version}` : ''}</span>
          <span>bob-harness</span>
        </div>
      </SidebarFooter>
    </Sidebar>
  )
}
