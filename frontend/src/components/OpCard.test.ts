import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import type { ChangeOpDTO } from '@/api/types'
import OpCard from './OpCard.vue'

function op(overrides: Partial<ChangeOpDTO>): ChangeOpDTO {
  return {
    id: 'op_1',
    item_id: 'item_1',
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

describe('OpCard', () => {
  it('shows undone operations as non-actionable', () => {
    const wrapper = mount(OpCard, {
      props: { op: op({ status: 'undone' }), selected: false },
    })

    expect(wrapper.text()).toContain('已撤销')
    expect(wrapper.text()).not.toContain('待应用')
    const checkbox = wrapper.find('input[type="checkbox"]')
    expect(checkbox.attributes('disabled')).toBeDefined()
    expect(wrapper.find('input[aria-label="视频 · 移动 目标路径"]').exists()).toBe(
      false,
    )
    expect(wrapper.text()).toContain('/dst.mkv')
  })

  it('keeps pending operations selectable and editable', () => {
    const wrapper = mount(OpCard, {
      props: { op: op({ status: 'pending' }), selected: false },
    })

    const checkbox = wrapper.find('input[type="checkbox"]')
    expect(checkbox.attributes('disabled')).toBeUndefined()
    expect(wrapper.find('input[aria-label="视频 · 移动 目标路径"]').exists()).toBe(
      true,
    )
  })
})
