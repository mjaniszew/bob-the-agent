import { Bot, House, ListChecks, MessageSquareText, Sparkles, type LucideIcon } from 'lucide-react'

export interface NavItem {
  key: 'home' | 'chat' | 'tasks' | 'jobs' | 'skills'
  path: string
  title: string
  icon: LucideIcon
}

export const NAV_ITEMS: NavItem[] = [
  { key: 'home', path: '/', title: 'Home', icon: House },
  { key: 'chat', path: '/chat', title: 'Chat', icon: MessageSquareText },
  { key: 'tasks', path: '/tasks', title: 'Tasks', icon: ListChecks },
  { key: 'jobs', path: '/jobs', title: 'Jobs', icon: Bot },
  { key: 'skills', path: '/skills', title: 'Skills', icon: Sparkles },
]

/** The nav item for a pathname (unknown paths -> Home). */
export function navItemFor(pathname: string): NavItem {
  const clean = pathname.replace(/\/+$/, '') || '/'
  return NAV_ITEMS.find((item) => item.path === clean) ?? NAV_ITEMS[0]
}
