import { describe, expect, it, vi } from 'vitest'

vi.mock('@/api/client', () => ({ apiRequest: vi.fn() }))

import { apiRequest } from '@/api/client'
import type { ChangeSetDTO } from '@/api/types'
import { waitForChangeset } from '@/lib/changesetPoll'

function changeset(status: string): ChangeSetDTO {
  return {
    id: 'cs_1',
    library_id: 'lib_1',
    status,
    policy: 'review_all',
    stats: {
      selected: 1,
      items: 1,
      ops: 1,
      skipped_noop: 0,
      auto: 0,
      review: 1,
    },
    created_at: '2026-12-10T00:00:00.000Z',
    applied_at: null,
    undone_at: null,
    operations: [],
    items: [],
  } as ChangeSetDTO
}

describe('waitForChangeset', () => {
  it('polls until the changeset reaches a terminal status', async () => {
    vi.mocked(apiRequest)
      .mockResolvedValueOnce(changeset('applying'))
      .mockResolvedValueOnce(changeset('applied'))

    const result = await waitForChangeset('cs_1', { intervalMs: 1 })

    expect(result.status).toBe('applied')
    expect(apiRequest).toHaveBeenCalledTimes(2)
  })
})
