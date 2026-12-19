import { Navigate, Route, Routes } from 'react-router-dom'
import { AppLayout } from '@/components/layout/AppLayout'
import { ProtectedRoute } from '@/components/ProtectedRoute'
import { CaseDetailPage } from '@/pages/CaseDetailPage'
import { CasesPage } from '@/pages/CasesPage'
import { LoginPage } from '@/pages/LoginPage'
import { NewCasePage } from '@/pages/NewCasePage'
import { NotFoundPage } from '@/pages/NotFoundPage'
import { UsersPage } from '@/pages/UsersPage'

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route element={<ProtectedRoute />}>
        <Route element={<AppLayout />}>
          <Route index element={<Navigate to="/cases" replace />} />
          <Route path="/cases" element={<CasesPage />} />
          <Route element={<ProtectedRoute permission="case:create" />}>
            <Route path="/cases/new" element={<NewCasePage />} />
          </Route>
          <Route path="/cases/:caseId" element={<CaseDetailPage />} />
          <Route element={<ProtectedRoute roles={['admin']} />}>
            <Route path="/admin/users" element={<UsersPage />} />
          </Route>
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Route>
    </Routes>
  )
}
