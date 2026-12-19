import type {
  AuditEvent,
  CaseCreateInput,
  CaseList,
  CaseStatus,
  CurrentUser,
  IpoCase,
  TokenResponse,
  User,
} from './types'

const BASE = '/api/v1'
const TOKEN_KEY = 'traceipo.token'

export const tokenStore = {
  get: () => sessionStorage.getItem(TOKEN_KEY),
  set: (token: string) => sessionStorage.setItem(TOKEN_KEY, token),
  clear: () => sessionStorage.removeItem(TOKEN_KEY),
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: unknown,
    public requestId?: string | null,
  ) {
    super(message)
    this.name = 'ApiError'
  }

  /** Field-level messages from a 422 response, keyed by field name. */
  get fieldErrors(): Record<string, string> {
    if (!Array.isArray(this.details)) return {}
    return Object.fromEntries(
      (this.details as { field: string; message: string }[]).map((d) => [d.field, d.message]),
    )
  }
}

let onUnauthorized: (() => void) | null = null
/** Registered by the auth provider: called when an authenticated request gets a 401. */
export function setUnauthorizedHandler(fn: (() => void) | null) {
  onUnauthorized = fn
}

interface RequestOptions {
  method?: string
  json?: unknown
  form?: Record<string, string>
  auth?: boolean
}

export async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  const token = tokenStore.get()
  if (opts.auth !== false && token) headers.Authorization = `Bearer ${token}`

  let body: BodyInit | undefined
  if (opts.json !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(opts.json)
  } else if (opts.form) {
    body = new URLSearchParams(opts.form)
  }

  let res: Response
  try {
    res = await fetch(`${BASE}${path}`, { method: opts.method ?? 'GET', headers, body })
  } catch {
    throw new ApiError(0, 'network_error', 'Cannot reach the server. Check your connection and try again.')
  }

  if (res.status === 204) return undefined as T
  const payload = await res.json().catch(() => null)
  if (!res.ok) {
    const err = payload?.error
    if (res.status === 401 && opts.auth !== false && token) onUnauthorized?.()
    throw new ApiError(
      res.status,
      err?.code ?? `http_${res.status}`,
      err?.message ?? res.statusText ?? 'Request failed',
      err?.details,
      err?.request_id,
    )
  }
  return payload as T
}

export const api = {
  login: (email: string, password: string) =>
    request<TokenResponse>('/auth/login', { method: 'POST', form: { username: email, password }, auth: false }),
  me: () => request<CurrentUser>('/auth/me'),
  listUsers: () => request<User[]>('/users'),
  listCases: (params: { q?: string; status?: CaseStatus | ''; limit?: number; offset?: number } = {}) => {
    const qs = new URLSearchParams()
    if (params.q) qs.set('q', params.q)
    if (params.status) qs.set('status', params.status)
    qs.set('limit', String(params.limit ?? 25))
    qs.set('offset', String(params.offset ?? 0))
    return request<CaseList>(`/cases?${qs}`)
  },
  getCase: (id: string) => request<IpoCase>(`/cases/${id}`),
  createCase: (input: CaseCreateInput) => request<IpoCase>('/cases', { method: 'POST', json: input }),
  caseAudit: (id: string) => request<AuditEvent[]>(`/cases/${id}/audit-events`),
}
