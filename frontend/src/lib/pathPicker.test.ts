import { beforeEach, describe, expect, it, vi } from 'vitest'

import { browsePath } from './pathPicker'

const { apiRequestMock } = vi.hoisted(() => ({ apiRequestMock: vi.fn() }))

vi.mock('@/api/client', () => ({ apiRequest: apiRequestMock }))

describe('browsePath', () => {
  beforeEach(() => {
    apiRequestMock.mockReset()
    apiRequestMock.mockResolvedValue({
      path: '/',
      parent: null,
      entries: [],
      page: 1,
      page_size: 200,
      total: 0,
    })
  })

  it('browses a saved endpoint with its relative path', async () => {
    await browsePath({ kind: 'endpoint', endpointId: 'ep_1' }, '/Movies', 2)

    expect(apiRequestMock).toHaveBeenCalledWith('/api/endpoints/ep_1/browse', {
      query: { path: '/Movies', page: 2, page_size: 200 },
    })
  })

  it('posts draft credentials for an unsaved endpoint', async () => {
    await browsePath(
      {
        kind: 'draft',
        endpointKind: 'openlist',
        baseUrl: 'http://openlist.local',
        credentials: { token: 'secret' },
      },
      '/QUARK',
    )

    expect(apiRequestMock).toHaveBeenCalledWith('/api/endpoints/browse', {
      method: 'POST',
      body: {
        kind: 'openlist',
        base_url: 'http://openlist.local',
        credentials: { token: 'secret' },
        path: '/QUARK',
        page: 1,
        page_size: 200,
      },
    })
  })

  it('browses host directories for local mount points', async () => {
    await browsePath({ kind: 'host' }, '/media')

    expect(apiRequestMock).toHaveBeenCalledWith('/api/host/browse', {
      query: { path: '/media', page: 1, page_size: 200 },
    })
  })
})
