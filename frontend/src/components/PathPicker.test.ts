import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

import PathPicker from './PathPicker.vue'

const { apiRequestMock } = vi.hoisted(() => ({ apiRequestMock: vi.fn() }))

vi.mock('@/api/client', () => ({ apiRequest: apiRequestMock }))

function page(path: string, entries: Array<{ name: string; path: string }>) {
  return {
    path,
    parent: path === '/' ? null : path.slice(0, path.lastIndexOf('/')) || '/',
    entries,
    page: 1,
    page_size: 200,
    total: entries.length,
  }
}

function mountPicker(modelValue = '/Movies') {
  return mount(PathPicker, {
    props: {
      modelValue,
      source: { kind: 'endpoint', endpointId: 'ep_1' } as const,
      ariaLabel: '媒体库根路径',
    },
    global: { stubs: { Teleport: true } },
  })
}

describe('PathPicker', () => {
  beforeEach(() => {
    apiRequestMock.mockReset()
  })

  it('renders a button instead of a manually editable path input', () => {
    const wrapper = mountPicker()

    expect(wrapper.findAll('input')).toHaveLength(0)
    const trigger = wrapper.get('button[aria-label="媒体库根路径"]')
    expect(trigger.text()).toContain('/Movies')
  })

  it('navigates directories and emits the selected path', async () => {
    apiRequestMock
      .mockResolvedValueOnce(
        page('/Movies', [
          { name: 'TV', path: '/Movies/TV' },
          { name: 'Films', path: '/Movies/Films' },
        ]),
      )
      .mockResolvedValueOnce(
        page('/Movies/TV', [{ name: '老友记', path: '/Movies/TV/老友记' }]),
      )

    const wrapper = mountPicker()
    await wrapper.get('button[aria-label="媒体库根路径"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('TV')
    await wrapper.findAll('button').find((item) => item.text().includes('TV'))!.trigger('click')
    await flushPromises()

    expect(apiRequestMock).toHaveBeenLastCalledWith('/api/endpoints/ep_1/browse', {
      query: { path: '/Movies/TV', page: 1, page_size: 200 },
    })

    await wrapper
      .findAll('button')
      .find((item) => item.text().includes('选择当前目录'))!
      .trigger('click')

    expect(wrapper.emitted('update:modelValue')?.[0]).toEqual(['/Movies/TV'])
  })

  it('is disabled until the surrounding form has an endpoint', () => {
    const wrapper = mount(PathPicker, {
      props: { modelValue: '', source: null, ariaLabel: '媒体库根路径' },
      global: { stubs: { Teleport: true } },
    })

    expect(wrapper.get('button[aria-label="媒体库根路径"]').attributes('disabled')).toBeDefined()
  })
})
