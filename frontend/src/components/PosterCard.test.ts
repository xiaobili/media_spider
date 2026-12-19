import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import type { ItemSummaryDTO } from '@/api/types'
import PosterCard from './PosterCard.vue'

function item(overrides: Partial<ItemSummaryDTO> = {}): ItemSummaryDTO {
  return {
    id: 'item_1',
    library_id: 'lib_1',
    parent_id: null,
    kind: 'movie',
    source_path: '/Movies/Dune.Part.Two.2024.mkv',
    display_path: '/Movies/Dune.Part.Two.2024.mkv',
    title: '沙丘2',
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

describe('PosterCard rating', () => {
  it('shows the rating with one decimal place', () => {
    const wrapper = mount(PosterCard, { props: { item: item({ rating: 8.316 }) } })

    expect(wrapper.text()).toContain('8.3')
    expect(wrapper.find('button').attributes('aria-label')).toContain('评分 8.3')
  })

  it('hides missing or zero ratings', () => {
    expect(mount(PosterCard, { props: { item: item() } }).text()).not.toContain('★')
    expect(
      mount(PosterCard, { props: { item: item({ rating: 0 }) } }).text(),
    ).not.toContain('★')
  })
})

describe('PosterCard actions', () => {
  it('emits clearCache from the more menu', async () => {
    const wrapper = mount(PosterCard, { props: { item: item() } })
    await wrapper.find('button[aria-label^="更多操作"]').trigger('click')
    const button = wrapper
      .findAll('button')
      .find((entry) => entry.text().includes('删除数据库缓存'))
    expect(button).toBeDefined()
    await button!.trigger('click')
    expect(wrapper.emitted('action')?.[0]?.[0]).toEqual({
      type: 'clearCache',
      item: expect.objectContaining({ id: 'item_1' }),
    })
  })
})
