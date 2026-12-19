import type { QueryClient } from '@tanstack/vue-query'

export async function invalidateAfterCacheClear(
  queryClient: QueryClient,
  options: { libraryId: string; deletedItemId?: string },
): Promise<void> {
  if (options.deletedItemId) {
    queryClient.removeQueries({ queryKey: ['item', options.deletedItemId] })
    queryClient.removeQueries({ queryKey: ['item-tree', options.deletedItemId] })
    queryClient.removeQueries({
      queryKey: ['item-history', options.deletedItemId],
    })
  }
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: ['items'] }),
    queryClient.invalidateQueries({ queryKey: ['libraries'] }),
    queryClient.invalidateQueries({ queryKey: ['changesets'] }),
    queryClient.invalidateQueries({ queryKey: ['home-items'] }),
    queryClient.invalidateQueries({ queryKey: ['library', options.libraryId] }),
  ])
}
