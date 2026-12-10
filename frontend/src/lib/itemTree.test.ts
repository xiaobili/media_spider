import { describe, expect, it } from 'vitest'

import type { ItemDetailDTO, ItemSummaryDTO } from '@/api/types'
import { flattenItemTree } from '@/lib/itemTree'

function summary(overrides: Partial<ItemSummaryDTO>): ItemSummaryDTO {
  return {
    id: 'item_1',
    library_id: 'lib_1',
    parent_id: null,
    kind: 'episode',
    source_path: '/Show/e01.mkv',
    display_path: '/TV/Show/e01.mkv',
    title: null,
    year: 2023,
    season: 1,
    episode_start: 1,
    episode_end: 1,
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

function detail(overrides: Partial<ItemDetailDTO>): ItemDetailDTO {
  return {
    ...summary(overrides),
    metadata: null,
    children: [],
    files: [],
    candidates: [],
    created_at: '2026-12-10T00:00:00.000Z',
    ...overrides,
  }
}

describe('flattenItemTree', () => {
  it('flattens tv -> season -> episode with season details', () => {
    const season = summary({
      id: 'season_1',
      kind: 'season',
      season: 1,
      parent_id: 'show_1',
    })
    const top = detail({
      id: 'show_1',
      kind: 'tv',
      children: [season],
    })
    const seasonDetail = detail({
      id: 'season_1',
      kind: 'season',
      season: 1,
      children: [
        summary({ id: 'e1', season: 1, episode_start: 1 }),
        summary({ id: 'e2', season: 1, episode_start: 2 }),
      ],
    })

    const tree = flattenItemTree(top, [seasonDetail])

    expect(tree.seasons.map((entry) => entry.id)).toEqual(['season_1'])
    expect(tree.episodes.map((entry) => entry.id)).toEqual(['e1', 'e2'])
  })

  it('flattens flat tv episodes', () => {
    const top = detail({
      id: 'show_1',
      kind: 'tv',
      children: [
        summary({ id: 'e2', season: 2, episode_start: 2 }),
        summary({ id: 'e1', season: 1, episode_start: 1 }),
      ],
    })

    const tree = flattenItemTree(top)
    expect(tree.seasons).toEqual([])
    expect(tree.episodes.map((entry) => entry.id)).toEqual(['e1', 'e2'])
  })

  it('returns no children for movies and itself for episodes', () => {
    const movie = detail({ id: 'movie_1', kind: 'movie' })
    expect(flattenItemTree(movie).episodes).toEqual([])

    const episode = detail({ id: 'e1', kind: 'episode' })
    expect(flattenItemTree(episode).episodes.map((entry) => entry.id)).toEqual([
      'e1',
    ])
  })
})
