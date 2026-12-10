import { describe, expect, it } from 'vitest'

import type { ChangeOpDTO, ChangeSetDTO, ItemSummaryDTO } from '@/api/types'
import { groupOperations, opLabel } from '@/lib/changeset'

function item(overrides: Partial<ItemSummaryDTO>): ItemSummaryDTO {
  return {
    id: 'item_1',
    library_id: 'lib_1',
    parent_id: null,
    kind: 'movie',
    source_path: '/Movies/x.mkv',
    display_path: '/Movies/x.mkv',
    title: 'X',
    year: 2024,
    season: null,
    episode_start: null,
    episode_end: null,
    status: 'planned',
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

function op(overrides: Partial<ChangeOpDTO>): ChangeOpDTO {
  return {
    id: 'op_1',
    item_id: null,
    kind: 'move',
    role: 'video',
    source_path: '/src.mkv',
    target_path: '/dst.mkv',
    confidence: 90,
    gate: 'review',
    reason: '测试',
    status: 'pending',
    error: null,
    applied_at: null,
    ...overrides,
  }
}

function changeset(items: ItemSummaryDTO[], operations: ChangeOpDTO[]): ChangeSetDTO {
  return {
    id: 'cs_1',
    library_id: 'lib_1',
    status: 'planned',
    policy: 'review_all',
    stats: {
      selected: 1,
      items: 1,
      ops: operations.length,
      skipped_noop: 0,
      auto: 0,
      review: operations.length,
    },
    created_at: '2026-12-10T00:00:00.000Z',
    applied_at: null,
    undone_at: null,
    operations,
    items,
  }
}

describe('groupOperations', () => {
  it('groups episode ops under their show and unknown ops last', () => {
    const tv = item({ id: 'tv_1', kind: 'tv', title: '剧集' })
    const season = item({ id: 'season_1', kind: 'season', parent_id: 'tv_1' })
    const episode = item({
      id: 'ep_1',
      kind: 'episode',
      parent_id: 'season_1',
      title: '单集',
    })
    const movie = item({ id: 'movie_1', kind: 'movie', title: '电影' })
    const body = changeset(
      [tv, season, episode, movie],
      [
        op({ id: 'op_tv', item_id: 'tv_1' }),
        op({ id: 'op_ep', item_id: 'ep_1', status: 'pending' }),
        op({ id: 'op_movie', item_id: 'movie_1' }),
        op({ id: 'op_unknown', item_id: 'missing_1' }),
      ],
    )

    const groups = groupOperations(body)

    expect(groups.map((group) => group.key)).toEqual([
      'tv_1',
      'movie_1',
      'unknown',
    ])
    expect(groups[0].operations.map((entry) => entry.id)).toEqual([
      'op_tv',
      'op_ep',
    ])
    expect(groups[2].operations.map((entry) => entry.id)).toEqual([
      'op_unknown',
    ])
  })
})

describe('opLabel', () => {
  it('combines role and kind', () => {
    expect(opLabel(op({ kind: 'move', role: 'video' }))).toBe('视频 · 移动')
    expect(opLabel(op({ kind: 'write_text', role: 'episode_nfo' }))).toBe(
      '单集 NFO · 写入',
    )
  })
})
