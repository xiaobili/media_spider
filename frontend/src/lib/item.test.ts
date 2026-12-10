import { describe, expect, it } from 'vitest'

import type { ItemSummaryDTO, LibraryDTO } from '@/api/types'
import { artColors } from '@/lib/art'
import { episodeLabel, itemSubtitle, itemTitle, kindLabel } from '@/lib/item'

function item(overrides: Partial<ItemSummaryDTO>): ItemSummaryDTO {
  return {
    id: 'item_1',
    library_id: 'lib_1',
    parent_id: null,
    kind: 'movie',
    source_path: '/Movies/Dune.Part.Two.2024.mkv',
    display_path: '/Movies/Dune.Part.Two.2024.mkv',
    title: null,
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

describe('item helpers', () => {
  it('falls back to the filename stem when no title exists', () => {
    expect(itemTitle(item({}))).toBe('Dune.Part.Two.2024')
  })

  it('prefers matched title over parsed title', () => {
    expect(itemTitle(item({ title: '沙丘2', matched_title: '沙丘：第二部' }))).toBe(
      '沙丘：第二部',
    )
  })

  it('builds subtitles for movies, shows, and episodes', () => {
    expect(itemSubtitle(item({ genres: ['科幻', '冒险'] }))).toBe('2024 · 科幻')
    expect(itemSubtitle(item({}))).toBe('2024 · —')
    expect(
      itemSubtitle(
        item({ kind: 'tv', year: 2023, season_count: 2, episode_count: 16 }),
      ),
    ).toBe('2023 · 2 季 · 16 集')
    expect(
      itemSubtitle(
        item({ kind: 'episode', year: 2023, season: 1, episode_start: 3 }),
      ),
    ).toBe('2023 · S01E03')
  })

  it('labels kinds from the library media type', () => {
    const anime = { media_type: 'anime' } as LibraryDTO
    const tv = { media_type: 'tv' } as LibraryDTO
    expect(kindLabel(item({ kind: 'tv' }), anime)).toBe('动漫')
    expect(kindLabel(item({ kind: 'tv' }), tv)).toBe('电视剧')
    expect(kindLabel(item({ kind: 'episode' }), tv)).toBe('单集')
  })

  it('formats episode labels and deterministic art colors', () => {
    expect(episodeLabel(item({ season: 4, episode_start: 2 }))).toBe('S04E02')
    expect(artColors('item_1')).toEqual(artColors('item_1'))
    expect(artColors('item_1')).not.toEqual(artColors('item_2'))
  })
})
