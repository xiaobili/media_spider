import { describe, expect, it } from 'vitest'

import type { ItemDetailDTO } from '@/api/types'
import { renderTemplatePreview } from '@/lib/templatePreview'

const item = {
  id: 'item_1',
  library_id: 'lib_1',
  kind: 'episode',
  title: '沙丘',
  matched_title: '沙丘：第二部',
  year: 2024,
  season: 1,
  episode_start: 3,
  metadata: {
    title: '沙丘：第二部',
    original_title: 'Dune: Part Two',
    aliases: [],
    year: 2024,
    overview: null,
    poster_url: null,
    backdrop_url: null,
    genres: [],
    runtime_minutes: 166,
    rating: 8.5,
    provider: 'tmdb',
    provider_id: '1',
    external_ids: {},
  },
} as unknown as ItemDetailDTO

describe('renderTemplatePreview', () => {
  it('substitutes known variables', () => {
    expect(
      renderTemplatePreview(
        '{{ title }}/Season {{ season }}/{{ title }} - S{{ season }}E{{ episode }}{{ ext }}',
        item,
      ),
    ).toBe('沙丘：第二部/Season 01/沙丘：第二部 - S01E03.mkv')
  })

  it('drops unknown variables', () => {
    expect(renderTemplatePreview('{{ title }}{{ nope }}', item)).toBe(
      '沙丘：第二部',
    )
  })
})
