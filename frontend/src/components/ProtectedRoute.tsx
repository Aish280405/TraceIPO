import { Navigate, Outlet, useLocation } from 'react-router-dom'
import { useAuth } from '@/lib/auth'
import type { Permission, Role } from '@/lib/types'
import { ForbiddenPage } from '@/pages/ForbiddenPage'

interface Props {
  /** Require one of these roles. */
  roles?: Role[]
  /** Require this permission. */
  permission?: Permission
}

/** Route guard. Redirects anonymous users to /login. The API remains the real enforcement point. */
export function ProtectedRoute({ roles, permission }: Props) {
  const { status, hasRole, can } = useAuth()
  const location = useLocation()

  if (status === 'loading') {
    return (
      <div className="p-10 text-center text-sm text-muted-foreground" role="status">
        Loading…
      </div>
    )
  }
  if (status === 'anonymous') return <Navigate to="/login" replace state={{ from: location.pathname }} />
  if ((roles && !hasRole(...roles)) || (permission && !can(permission))) return <ForbiddenPage />
  return <Outlet />
}
