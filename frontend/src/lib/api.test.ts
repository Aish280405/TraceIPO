import { afterEach, describe, expect, it, vi } from 'vitest'
import { api, ApiError, setUnauthorizedHandler, tokenStore } from './api'

function mockFetch(status: number, body: unknown) {
  const fn = vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status }))
  vi.stubGlobal('fetch', fn)
  return fn
}

afterEach(() => {
  vi.unstubAllGlobals()
  setUnauthorizedHandler(null)
})

describe('api client', () => {
  it('sends login as form-encoded OAuth2 fields without an auth header', async () => {
    tokenStore.set('stale')
    const fn = mockFetch(200, { access_token: 't' })
    await api.login('a@b.co', 'pw')
    const [url, init] = fn.mock.calls[0]
    expect(url).toBe('/api/v1/auth/login')
    expect((init.body as URLSearchParams).get('username')).toBe('a@b.co')
    expect(init.headers.Authorization).toBeUndefined()
  })

  it('attaches the bearer token', async () => {
    tokenStore.set('abc')
    const fn = mockFetch(200, { items: [], total: 0, limit: 25, offset: 0 })
    await api.listCases({ q: 'x' })
    expect(fn.mock.calls[0][1].headers.Authorization).toBe('Bearer abc')
    expect(fn.mock.calls[0][0]).toContain('q=x')
  })

  it('maps the error envelope to ApiError with field errors', async () => {
    tokenStore.set('abc')
    mockFetch(422, {
      error: { code: 'validation_error', message: 'bad', request_id: 'r1', details: [{ field: 'as_of_date', message: 'required' }] },
    })
    const err = await api.createCase({ issuer_name: 'x', issue_type: 'sme', exchange: 'NSE', as_of_date: '' }).catch((e) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(422)
    expect(err.requestId).toBe('r1')
    expect(err.fieldErrors).toEqual({ as_of_date: 'required' })
  })

  it('calls the unauthorized handler on 401 for authenticated requests only', async () => {
    const handler = vi.fn()
    setUnauthorizedHandler(handler)
    tokenStore.set('abc')
    mockFetch(401, { error: { code: 'unauthorized', message: 'no' } })
    await api.me().catch(() => undefined)
    expect(handler).toHaveBeenCalledTimes(1)
    await api.login('a@b.co', 'bad').catch(() => undefined)
    expect(handler).toHaveBeenCalledTimes(1)
  })

  it('reports network failures', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('fail')))
    const err = await api.me().catch((e) => e)
    expect(err.code).toBe('network_error')
  })
})
