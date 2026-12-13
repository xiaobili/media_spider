import { describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'

vi.mock('@/api/client', () => ({ apiRequest: vi.fn() }))

import { apiRequest } from '@/api/client'
import type { ProviderSearchResultDTO } from '@/api/types'
import { useProviderSearch } from '@/composables/useProviderSearch'

const result: ProviderSearchResultDTO = {
  provider: 'tmdb',
  provider_id: '7',
  title: '繁花',
  original_title: 'Blossoms',
  year: 2023,
  media_type: 'tv',
  overview: '上海往事',
  poster_url: null,
  rating: 8.5,
}

describe('useProviderSearch', () => {
  it('trims the keyword and loads provider results', async () => {
    vi.mocked(apiRequest).mockResolvedValueOnce([result] as never)
    const search = useProviderSearch(ref('item_1'))

    await search.search('  繁花 & 上海 ')

    expect(apiRequest).toHaveBeenCalledWith('/api/items/item_1/search', {
      query: { q: '繁花 & 上海' },
    })
    expect(search.query.value).toBe('繁花 & 上海')
    expect(search.results.value).toEqual([result])
    expect(search.error.value).toBeNull()
    expect(search.searching.value).toBe(false)
  })

  it('ignores a blank keyword', async () => {
    const search = useProviderSearch(ref('item_1'))

    await search.search('   ')

    expect(apiRequest).not.toHaveBeenCalled()
  })

  it('exposes the API error message', async () => {
    vi.mocked(apiRequest).mockRejectedValueOnce(new Error('服务不可用'))
    const search = useProviderSearch(ref('item_1'))

    await search.search('繁花')

    expect(search.error.value).toBe('服务不可用')
    expect(search.results.value).toEqual([])
  })

  it('resets all search state', async () => {
    vi.mocked(apiRequest).mockResolvedValueOnce([result] as never)
    const search = useProviderSearch(ref('item_1'))
    await search.search('繁花')

    search.reset()

    expect(search.query.value).toBeNull()
    expect(search.results.value).toEqual([])
    expect(search.error.value).toBeNull()
    expect(search.searching.value).toBe(false)
  })

  it('ignores a stale response after a newer search starts', async () => {
    let resolveFirst: (value: ProviderSearchResultDTO[]) => void = () => {}
    const first = new Promise<ProviderSearchResultDTO[]>((resolve) => {
      resolveFirst = resolve
    })
    vi.mocked(apiRequest)
      .mockReturnValueOnce(first as never)
      .mockResolvedValueOnce([] as never)
    const search = useProviderSearch(ref('item_1'))

    void search.search('旧关键词')
    await search.search('新关键词')
    resolveFirst([result])
    await first
    await Promise.resolve()

    expect(search.query.value).toBe('新关键词')
    expect(search.results.value).toEqual([])
  })
})
