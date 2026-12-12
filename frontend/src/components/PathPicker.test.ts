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

function mountHostPicker(modelValue = '/mnt') {
  return mount(PathPicker, {
    props: {
      modelValue,
      source: { kind: 'host' } as const,
      ariaLabel: '本地挂载路径',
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

  it('offers folder creation only for host paths', async () => {
    apiRequestMock.mockResolvedValueOnce(page('/Movies', []))

    const endpoint = mountPicker()
    await endpoint.get('button[aria-label="媒体库根路径"]').trigger('click')
    await flushPromises()
    expect(endpoint.text()).not.toContain('新建文件夹')

    apiRequestMock.mockResolvedValueOnce(page('/mnt', []))
    const host = mountHostPicker()
    await host.get('button[aria-label="本地挂载路径"]').trigger('click')
    await flushPromises()
    expect(host.text()).toContain('新建文件夹')
  })

  it('creates a folder and enters it', async () => {
    apiRequestMock
      .mockResolvedValueOnce(page('/mnt', [{ name: 'Movies', path: '/mnt/Movies' }]))
      .mockResolvedValueOnce({ path: '/mnt/media' })
      .mockResolvedValueOnce(page('/mnt/media', []))

    const wrapper = mountHostPicker()
    await wrapper.get('button[aria-label="本地挂载路径"]').trigger('click')
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((item) => item.text().includes('新建文件夹'))!
      .trigger('click')
    await wrapper.get('input[aria-label="新文件夹名称"]').setValue('media')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(apiRequestMock).toHaveBeenCalledWith('/api/host/mkdir', {
      method: 'POST',
      body: { path: '/mnt/media' },
    })
    expect(apiRequestMock).toHaveBeenLastCalledWith('/api/host/browse', {
      query: { path: '/mnt/media', page: 1, page_size: 200 },
    })
    expect(wrapper.text()).toContain('/mnt/media')
  })

  it('rejects names with a path separator without calling the API', async () => {
    apiRequestMock.mockResolvedValueOnce(page('/mnt', []))

    const wrapper = mountHostPicker()
    await wrapper.get('button[aria-label="本地挂载路径"]').trigger('click')
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((item) => item.text().includes('新建文件夹'))!
      .trigger('click')
    await wrapper.get('input[aria-label="新文件夹名称"]').setValue('bad/name')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(apiRequestMock).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('名称不能包含')
  })
})
