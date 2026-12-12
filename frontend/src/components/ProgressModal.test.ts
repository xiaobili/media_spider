import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ProgressModal from './ProgressModal.vue'

const base = {
  title: '正在生成变更单',
  steps: ['读取识别结果…', '规划操作…'],
  progress: 0,
  text: '读取识别结果…',
}

describe('ProgressModal', () => {
  it('hides the progress bar in indeterminate mode', () => {
    const wrapper = mount(ProgressModal, {
      props: { ...base, indeterminate: true },
    })

    expect(wrapper.find('progress').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('0%')
    expect(wrapper.find('.loading-spinner').exists()).toBe(true)
  })

  it('shows determinate progress when a percentage is known', () => {
    const wrapper = mount(ProgressModal, {
      props: { ...base, progress: 42 },
    })

    const bar = wrapper.find('progress').element as HTMLProgressElement
    expect(bar.value).toBe(42)
    expect(wrapper.text()).toContain('42%')
  })
})
