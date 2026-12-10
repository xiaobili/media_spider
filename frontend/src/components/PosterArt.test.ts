import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'

import PosterArt from './PosterArt.vue'

describe('PosterArt', () => {
  it('falls back to gradient art when the poster fails to load', async () => {
    const wrapper = mount(PosterArt, {
      props: {
        itemId: 'item_1',
        title: '沙丘',
        posterUrl: 'https://example.invalid/poster.jpg',
      },
    })

    expect(wrapper.find('img').exists()).toBe(true)
    await wrapper.find('img').trigger('error')
    await nextTick()

    expect(wrapper.find('img').exists()).toBe(false)
    expect(wrapper.text()).toContain('沙')
  })

  it('retries the image when the poster URL changes', async () => {
    const wrapper = mount(PosterArt, {
      props: {
        itemId: 'item_1',
        title: '沙丘',
        posterUrl: 'https://example.invalid/old.jpg',
      },
    })
    await wrapper.find('img').trigger('error')
    await nextTick()
    expect(wrapper.find('img').exists()).toBe(false)

    await wrapper.setProps({ posterUrl: 'https://example.invalid/new.jpg' })
    await nextTick()
    expect(wrapper.find('img').exists()).toBe(true)
  })
})
