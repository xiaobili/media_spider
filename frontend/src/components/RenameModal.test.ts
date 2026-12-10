import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { VueQueryPlugin } from '@tanstack/vue-query'
import { createPinia } from 'pinia'

import type { ItemDetailDTO } from '@/api/types'
import RenameModal from './RenameModal.vue'

function item(overrides: Partial<ItemDetailDTO> = {}): ItemDetailDTO {
  return {
    id: 'item_1',
    library_id: 'lib_1',
    parent_id: null,
    kind: 'movie',
    source_path: '/Movie',
    display_path: '/Movies/Movie',
    title: 'Movie',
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
    metadata: null,
    children: [],
    files: [],
    candidates: [],
    created_at: '2026-12-10T00:00:00.000Z',
    ...overrides,
  }
}

function mountModal(defaultTarget?: string) {
  return mount(RenameModal, {
    props: { open: true, item: item(), defaultTarget },
    global: {
      plugins: [createPinia(), VueQueryPlugin],
      stubs: { Teleport: true },
    },
  })
}

describe('RenameModal', () => {
  it('prefills the video file path passed by the item page', () => {
    const wrapper = mountModal('/Movies/Movie/movie.mkv')
    const input = wrapper.find('input[aria-label="目标路径"]')
      .element as HTMLInputElement

    expect(input.value).toBe('/Movies/Movie/movie.mkv')
  })

  it('falls back to the item display path when no target is supplied', () => {
    const wrapper = mountModal()
    const input = wrapper.find('input[aria-label="目标路径"]')
      .element as HTMLInputElement

    expect(input.value).toBe('/Movies/Movie')
  })
})
