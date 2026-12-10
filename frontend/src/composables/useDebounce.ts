import { getCurrentScope, onScopeDispose, shallowRef, watch, type Ref } from 'vue'

export function useDebounce<T>(source: Ref<T>, delay = 250): Ref<T> {
  const value = shallowRef(source.value)
  let timer: number | undefined

  watch(
    source,
    (next) => {
      window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        value.value = next
      }, delay)
    },
    { immediate: true },
  )

  if (getCurrentScope()) {
    onScopeDispose(() => window.clearTimeout(timer))
  }

  return value
}
