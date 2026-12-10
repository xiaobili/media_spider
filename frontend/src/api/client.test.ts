import { afterEach, expect, it, vi } from 'vitest'

import { ApiError, apiRequest, setCsrfToken, setUnauthorizedHandler } from './client'

afterEach(() => {
  vi.restoreAllMocks()
  setCsrfToken(null)
  setUnauthorizedHandler(null)
})

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

it('adds the CSRF header to mutations', async () => {
  setCsrfToken('csrf-1')
  const fetchMock = vi
    .spyOn(globalThis, 'fetch')
    .mockResolvedValue(jsonResponse({ ok: true }))

  await apiRequest('/api/items/x/ignore', { method: 'POST' })

  const init = fetchMock.mock.calls[0][1] as RequestInit
  expect(init.headers).toMatchObject({ 'X-CSRF-Token': 'csrf-1' })
  expect(init.method).toBe('POST')
  expect(init.credentials).toBe('same-origin')
})

it('does not add the CSRF header to reads', async () => {
  setCsrfToken('csrf-1')
  const fetchMock = vi
    .spyOn(globalThis, 'fetch')
    .mockResolvedValue(jsonResponse({ items: [] }))

  await apiRequest('/api/items', { query: { library_id: 'lib_1' } })

  const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
  expect(url).toBe('/api/items?library_id=lib_1')
  expect((init.headers as Record<string, string>)['X-CSRF-Token']).toBeUndefined()
})

it('parses ApiErrorDTO', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(
    jsonResponse(
      {
        code: 'NO_CHANGES',
        message: '无变化',
        detail: null,
        request_id: 'req_1',
      },
      409,
    ),
  )

  await expect(
    apiRequest('/api/changesets', { method: 'POST', body: {} }),
  ).rejects.toMatchObject({
    status: 409,
    code: 'NO_CHANGES',
    message: '无变化',
  })
})

it('calls the unauthorized handler on 401', async () => {
  const onUnauthorized = vi.fn()
  setUnauthorizedHandler(onUnauthorized)
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(
    jsonResponse({ code: 'UNAUTHORIZED', message: '未登录', request_id: 'r' }, 401),
  )

  await expect(apiRequest('/api/items?library_id=x')).rejects.toBeInstanceOf(
    ApiError,
  )
  expect(onUnauthorized).toHaveBeenCalledOnce()
})
