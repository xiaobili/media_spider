import type { ItemSummaryDTO } from '@/api/types'

export type LibraryFilter =
  | 'all'
  | 'needs_review'
  | 'planned'
  | 'failed'
  | 'missing'
  | 'applied'
  | 'ignored'

export type LibrarySort = 'recent' | 'title' | 'year' | 'confidence'

export interface LibraryFilters {
  filter: LibraryFilter
  q: string
  sort: LibrarySort
}

export function filterItems(
  items: ItemSummaryDTO[],
  filters: LibraryFilters,
): ItemSummaryDTO[] {
  let list = items.filter((item) =>
    filters.filter === 'all'
      ? item.status !== 'missing'
      : item.status === filters.filter,
  )

  const query = filters.q.trim().toLowerCase()
  if (query) {
    list = list.filter((item) =>
      [
        item.title,
        item.matched_title,
        item.original_title,
        item.source_path,
      ].some((value) => value?.toLowerCase().includes(query)),
    )
  }

  const sorted = [...list]
  if (filters.sort === 'title') {
    sorted.sort((left, right) =>
      (left.matched_title ?? left.title ?? '').localeCompare(
        right.matched_title ?? right.title ?? '',
        'zh-CN',
      ),
    )
  } else if (filters.sort === 'year') {
    sorted.sort((left, right) => (right.year ?? 0) - (left.year ?? 0))
  } else if (filters.sort === 'confidence') {
    sorted.sort(
      (left, right) => (left.confidence ?? 0) - (right.confidence ?? 0),
    )
  } else {
    sorted.sort((left, right) => right.updated_at.localeCompare(left.updated_at))
  }
  return sorted
}
