import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { VueQueryPlugin } from '@tanstack/vue-query'
import { createPinia } from 'pinia'

import { useUiStore } from '@/stores/ui'
import TemplatesSection from './TemplatesSection.vue'

const { apiRequestMock, state } = vi.hoisted(() => ({
  apiRequestMock: vi.fn(),
  state: {
    templates: [] as Array<{
      id: string
      name: string
      media_type: string
      template: string
      is_default: boolean
    }>,
  },
}))

vi.mock('@/api/client', () => ({ apiRequest: apiRequestMock }))

vi.mock('@/api/queries', () => ({
  useSettingsQuery: () => ({ data: { value: { templates: state.templates } } }),
}))

function mountSection() {
  const pinia = createPinia()
  const wrapper = mount(TemplatesSection, {
    global: { plugins: [pinia, VueQueryPlugin] },
  })
  return { wrapper, ui: useUiStore(pinia) }
}

function button(wrapper: ReturnType<typeof mountSection>['wrapper'], label: string) {
  const match = wrapper.findAll('button').find((item) => item.text().includes(label))
  if (!match) throw new Error(`button not found: ${label}`)
  return match
}

describe('TemplatesSection', () => {
  beforeEach(() => {
    state.templates = [
      {
        id: 'tpl_movie',
        name: '电影默认',
        media_type: 'movie',
        template: '{{ title }}',
        is_default: true,
      },
      {
        id: 'tpl_extra',
        name: '备选模板',
        media_type: 'movie',
        template: '{{ title }} ({{ year }})',
        is_default: false,
      },
    ]
    apiRequestMock.mockReset()
    apiRequestMock.mockResolvedValue(undefined)
  })

  it('removes an unsaved template locally without calling the API', async () => {
    const { wrapper } = mountSection()

    await button(wrapper, '新增模板').trigger('click')
    expect(wrapper.text()).toContain('新模板')

    await button(wrapper, '删除模板').trigger('click')

    expect(wrapper.text()).not.toContain('新模板')
    expect(apiRequestMock).not.toHaveBeenCalled()
  })

  it('deletes a saved template through the API after confirmation', async () => {
    const { wrapper, ui } = mountSection()
    vi.spyOn(ui, 'openConfirm').mockImplementation((options) => options.onConfirm())

    await wrapper.findAll('button').find((item) => item.text().includes('备选模板'))!.trigger('click')
    await button(wrapper, '删除模板').trigger('click')
    await flushPromises()

    expect(apiRequestMock).toHaveBeenCalledWith(
      '/api/settings/templates/tpl_extra',
      { method: 'DELETE' },
    )
  })
})
