import type { QueryClient } from '@tanstack/vue-query'
import { describe, expect, it, vi } from 'vitest'

import { invalidateAfterCacheClear } from './cacheInvalidation'

function fakeClient() {
  const invalidateQueries = vi.fn(
    async (_options: { queryKey: unknown }) => undefined,
  )
  const removeQueries = vi.fn((_options: { queryKey: unknown }) => undefined)
  return {
    client: { invalidateQueries, removeQueries } as unknown as QueryClient,
    invalidateQueries,
    removeQueries,
  }
}

describe('invalidateAfterCacheClear', () => {
  it('invalidates list and library detail keys and removes deleted item queries', async () => {
    const { client, invalidateQueries, removeQueries } = fakeClient()

    await invalidateAfterCacheClear(client, {
      libraryId: 'lib_1',
      deletedItemId: 'item_1',
    })

    const invalidated = invalidateQueries.mock.calls.map(
      ([options]) => options.queryKey,
    )
    expect(invalidated).toEqual(
      expect.arrayContaining([
        ['items'],
        ['libraries'],
        ['changesets'],
        ['home-items'],
        ['library', 'lib_1'],
      ]),
    )
    expect(invalidated).not.toContainEqual(['item', 'item_1'])
    const removed = removeQueries.mock.calls.map(([options]) => options.queryKey)
    expect(removed).toEqual(
      expect.arrayContaining([
        ['item', 'item_1'],
        ['item-tree', 'item_1'],
        ['item-history', 'item_1'],
      ]),
    )
  })

  it('does not remove item queries when no item was deleted', async () => {
    const { client, invalidateQueries, removeQueries } = fakeClient()

    await invalidateAfterCacheClear(client, { libraryId: 'lib_1' })

    expect(removeQueries).not.toHaveBeenCalled()
    expect(invalidateQueries).toHaveBeenCalledWith({
      queryKey: ['library', 'lib_1'],
    })
  })
})
