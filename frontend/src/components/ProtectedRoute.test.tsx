import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AuthProvider } from '@/lib/auth'
import { tokenStore } from '@/lib/api'
import type { CurrentUser } from '@/lib/types'
import { ProtectedRoute } from './ProtectedRoute'

const analyst: CurrentUser = {
  id: '1', email: 'a@b.co', full_name: 'A', role: 'analyst', is_active: true,
  created_at: '', last_login_at: null, permissions: ['case:read', 'case:create'],
}

function renderAt(path: string) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[path]}>
        <AuthProvider>
          <Routes>
            <Route path="/login" element={<div>login page</div>} />
            <Route element={<ProtectedRoute />}>
              <Route path="/secret" element={<div>secret page</div>} />
            </Route>
            <Route element={<ProtectedRoute roles={['admin']} />}>
              <Route path="/admin" element={<div>admin page</div>} />
            </Route>
          </Routes>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

afterEach(() => vi.unstubAllGlobals())

describe('ProtectedRoute', () => {
  it('redirects anonymous users to /login', async () => {
    renderAt('/secret')
    expect(await screen.findByText('login page')).toBeInTheDocument()
  })

  it('renders content for an authenticated user', async () => {
    tokenStore.set('t')
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify(analyst), { status: 200 })))
    renderAt('/secret')
    expect(await screen.findByText('secret page')).toBeInTheDocument()
  })

  it('shows access denied when the role is not allowed', async () => {
    tokenStore.set('t')
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify(analyst), { status: 200 })))
    renderAt('/admin')
    expect(await screen.findByText('Access denied')).toBeInTheDocument()
    expect(screen.queryByText('admin page')).not.toBeInTheDocument()
  })

  it('logs out and redirects when the stored token is rejected', async () => {
    tokenStore.set('expired')
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ error: { code: 'unauthorized', message: 'x' } }), { status: 401 })),
    )
    renderAt('/secret')
    await waitFor(() => expect(screen.getByText('login page')).toBeInTheDocument())
    expect(tokenStore.get()).toBeNull()
  })
})
