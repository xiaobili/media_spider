import { nextTick, shallowRef } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useDebounce } from './useDebounce'

describe('useDebounce', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('only publishes the last value after the quiet period', async () => {
    const source = shallowRef('')
    const debounced = useDebounce(source, 250)

    source.value = 'a'
    await nextTick()
    source.value = 'ab'
    await nextTick()
    source.value = 'abc'
    await nextTick()

    expect(debounced.value).toBe('')
    vi.advanceTimersByTime(249)
    expect(debounced.value).toBe('')
    vi.advanceTimersByTime(1)
    expect(debounced.value).toBe('abc')
  })
})
