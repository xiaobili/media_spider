import { describe, expect, it } from 'vitest'

import type { ItemSummaryDTO } from '@/api/types'
import { filterItems } from '@/lib/library'

function item(overrides: Partial<ItemSummaryDTO>): ItemSummaryDTO {
  return {
    id: 'item_1',
    library_id: 'lib_1',
    parent_id: null,
    kind: 'movie',
    source_path: '/Movies/Dune.mkv',
    display_path: '/Movies/Dune.mkv',
    title: 'Dune',
    year: 2024,
    season: null,
    episode_start: null,
    episode_end: null,
    status: 'matched',
    confidence: 90,
    provider: 'tmdb',
    provider_id: '1',
    poster_url: null,
    matched_title: null,
    original_title: null,
    genres: [],
    rating: null,
    runtime_minutes: null,
    season_count: null,
    episode_count: null,
    updated_at: '2026-12-10T00:00:00.000Z',
    ...overrides,
  }
}

const items = [
  item({
    id: 'a',
    title: 'Alpha',
    matched_title: '阿尔法',
    year: 2020,
    confidence: 80,
    updated_at: '2026-12-09T00:00:00.000Z',
  }),
  item({
    id: 'b',
    title: 'Beta',
    original_title: 'Bravo',
    year: 2024,
    confidence: 40,
    status: 'needs_review',
    updated_at: '2026-12-10T00:00:00.000Z',
  }),
  item({
    id: 'c',
    title: 'Gamma',
    source_path: '/Movies/Gamma.2022.mkv',
    year: 2022,
    confidence: 95,
    status: 'missing',
    updated_at: '2026-12-08T00:00:00.000Z',
  }),
]

describe('filterItems', () => {
  it('excludes missing by default and keeps input immutable', () => {
    const result = filterItems(items, { filter: 'all', q: '', sort: 'recent' })
    expect(result.map((entry) => entry.id)).toEqual(['b', 'a'])
    expect(items).toHaveLength(3)
  })

  it('filters by status', () => {
    expect(
      filterItems(items, { filter: 'missing', q: '', sort: 'recent' }).map(
        (entry) => entry.id,
      ),
    ).toEqual(['c'])
  })

  it('matches title, matched title, original title, and path', () => {
    expect(
      filterItems(items, { filter: 'all', q: '阿尔法', sort: 'recent' }).map(
        (entry) => entry.id,
      ),
    ).toEqual(['a'])
    expect(
      filterItems(items, { filter: 'all', q: 'bravo', sort: 'recent' }).map(
        (entry) => entry.id,
      ),
    ).toEqual(['b'])
    expect(
      filterItems(items, { filter: 'all', q: 'gamma.2022', sort: 'recent' }).map(
        (entry) => entry.id,
      ),
    ).toEqual([])
    expect(
      filterItems(items, { filter: 'all', q: 'gamma', sort: 'recent' }).map(
        (entry) => entry.id,
      ),
    ).toEqual([])
  })

  it('sorts by year and confidence', () => {
    expect(
      filterItems(items, { filter: 'all', q: '', sort: 'year' }).map(
        (entry) => entry.id,
      ),
    ).toEqual(['b', 'a'])
    expect(
      filterItems(items, { filter: 'all', q: '', sort: 'confidence' }).map(
        (entry) => entry.id,
      ),
    ).toEqual(['b', 'a'])
  })
})
