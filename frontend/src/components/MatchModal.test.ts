import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import type {
  CandidateDTO,
  ItemDetailDTO,
  ProviderSearchResultDTO,
} from '@/api/types'
import MatchModal from './MatchModal.vue'

type ModalProps = {
  open: boolean
  item: ItemDetailDTO | null
  candidates: CandidateDTO[]
  searchResults: ProviderSearchResultDTO[]
  searching: boolean
  searchError: string | null
  searchQuery: string | null
}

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

function mountModal(overrides: Partial<ModalProps> = {}) {
  return mount(MatchModal, {
    props: {
      open: true,
      item: null,
      candidates: [],
      searchResults: [],
      searching: false,
      searchError: null,
      searchQuery: null,
      ...overrides,
    },
    global: { stubs: { Teleport: true } },
  })
}

describe('MatchModal', () => {
  it('emits the trimmed keyword on submit', async () => {
    const wrapper = mountModal()
    await wrapper.find('input[aria-label="搜索片名"]').setValue('  繁花  ')

    await wrapper.find('form[role="search"]').trigger('submit')

    expect(wrapper.emitted('search')).toEqual([['繁花']])
  })

  it('does not emit a blank keyword', async () => {
    const wrapper = mountModal()
    await wrapper.find('input[aria-label="搜索片名"]').setValue('   ')

    await wrapper.find('form[role="search"]').trigger('submit')

    expect(wrapper.emitted('search')).toBeUndefined()
  })

  it('renders search results and emits the chosen one', async () => {
    const wrapper = mountModal({ searchResults: [result], searchQuery: '繁花' })
    const choose = wrapper
      .findAll('button')
      .find((button) => button.text() === '设为匹配')

    await choose?.trigger('click')

    expect(wrapper.emitted('choose')?.[0]?.[0]).toMatchObject({
      provider: 'tmdb',
      provider_id: '7',
      title: '繁花',
    })
  })

  it('renders the search error as an alert', () => {
    const wrapper = mountModal({ searchError: 'TMDB 限流' })

    expect(wrapper.find('[role="alert"]').text()).toContain('TMDB 限流')
  })

  it('points to manual search when there are no candidates', () => {
    const wrapper = mountModal()

    expect(wrapper.text()).toContain('输入片名')
  })
})
