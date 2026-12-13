import { shallowRef } from 'vue'
import type { ComputedRef, Ref, ShallowRef } from 'vue'

import { apiRequest } from '@/api/client'
import type { ProviderSearchResultDTO } from '@/api/types'

export interface ProviderSearchState {
  results: ShallowRef<ProviderSearchResultDTO[]>
  searching: ShallowRef<boolean>
  error: ShallowRef<string | null>
  query: ShallowRef<string | null>
  search: (raw: string) => Promise<void>
  reset: () => void
}

export function useProviderSearch(
  itemId: Ref<string> | ComputedRef<string>,
): ProviderSearchState {
  const results = shallowRef<ProviderSearchResultDTO[]>([])
  const searching = shallowRef(false)
  const error = shallowRef<string | null>(null)
  const query = shallowRef<string | null>(null)
  let latest = 0

  async function search(raw: string): Promise<void> {
    const keyword = raw.trim()
    if (!keyword) return

    const token = ++latest
    query.value = keyword
    searching.value = true
    error.value = null
    results.value = []
    try {
      const found = await apiRequest<ProviderSearchResultDTO[]>(
        `/api/items/${itemId.value}/search`,
        { query: { q: keyword } },
      )
      if (token === latest) results.value = found
    } catch (cause) {
      if (token === latest) {
        error.value = cause instanceof Error ? cause.message : '搜索失败'
      }
    } finally {
      if (token === latest) searching.value = false
    }
  }

  function reset(): void {
    latest += 1
    query.value = null
    results.value = []
    error.value = null
    searching.value = false
  }

  return { results, searching, error, query, search, reset }
}
