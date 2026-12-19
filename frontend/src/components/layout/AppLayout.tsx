import { LogOut } from 'lucide-react'
import { NavLink, Outlet } from 'react-router-dom'
import { ErrorBoundary } from '@/components/ErrorBoundary'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { useAuth } from '@/lib/auth'
import { cn } from '@/lib/utils'

const linkClass = ({ isActive }: { isActive: boolean }) =>
  cn(
    'rounded-md px-3 py-1.5 text-sm font-medium transition-colors',
    isActive ? 'bg-accent text-accent-foreground' : 'text-muted-foreground hover:text-foreground',
  )

export function AppLayout() {
  const { user, logout, hasRole } = useAuth()
  return (
    <div className="min-h-screen">
      <header className="border-b bg-card">
        <div className="mx-auto flex h-14 max-w-6xl items-center justify-between px-4">
          <div className="flex items-center gap-6">
            <span className="text-lg font-bold tracking-tight">
              Trace<span className="text-primary">IPO</span>
            </span>
            <nav aria-label="Main" className="flex gap-1">
              <NavLink to="/cases" className={linkClass}>
                IPO cases
              </NavLink>
              {hasRole('admin') && (
                <NavLink to="/admin/users" className={linkClass}>
                  Users
                </NavLink>
              )}
            </nav>
          </div>
          <div className="flex items-center gap-3 text-sm">
            <span className="hidden text-muted-foreground sm:inline">{user?.full_name}</span>
            <Badge variant="outline">{user?.role}</Badge>
            <Button variant="ghost" size="sm" onClick={logout} aria-label="Log out">
              <LogOut className="h-4 w-4" /> Log out
            </Button>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-4 py-8">
        <ErrorBoundary>
          <Outlet />
        </ErrorBoundary>
      </main>
      <footer className="mx-auto max-w-6xl px-4 pb-8 text-xs text-muted-foreground">
        AI finds and drafts. Code calculates. People decide.
      </footer>
    </div>
  )
}
