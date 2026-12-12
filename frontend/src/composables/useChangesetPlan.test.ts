import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('@/api/client', () => ({
  apiRequest: vi.fn(),
}))

import { apiRequest } from '@/api/client'
import { useChangesetPlan } from '@/composables/useChangesetPlan'
import { useUiStore } from '@/stores/ui'

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

describe('useChangesetPlan', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.mocked(apiRequest).mockReset()
  })

  it('opens the progress modal before the planning request settles', async () => {
    const request = deferred<{ id: string }>()
    vi.mocked(apiRequest).mockReturnValue(request.promise as never)

    const ui = useUiStore()
    const { planChangeset } = useChangesetPlan()

    const pending = planChangeset('lib_1', ['item_1', 'item_2'])

    // The click handler must yield with the modal already open: the
    // planning request only runs after this synchronous point.
    expect(ui.modal?.kind).toBe('progress')
    if (ui.modal?.kind !== 'progress') throw new Error('progress modal not open')
    expect(ui.modal.title).toBe('正在生成变更单')
    expect(ui.modal.steps[0]).toContain('2')
    expect(ui.modal.indeterminate).toBe(true)

    request.resolve({ id: 'cs_1' })
    await expect(pending).resolves.toEqual({ id: 'cs_1' })
    expect(ui.modal).toBeNull()
    expect(apiRequest).toHaveBeenCalledWith('/api/changesets', {
      method: 'POST',
      body: { library_id: 'lib_1', item_ids: ['item_1', 'item_2'] },
    })
  })

  it('omits item_ids when planning a whole library', async () => {
    vi.mocked(apiRequest).mockResolvedValueOnce({ id: 'cs_2' } as never)

    const { planChangeset } = useChangesetPlan()

    await expect(planChangeset('lib_1')).resolves.toEqual({ id: 'cs_2' })
    expect(apiRequest).toHaveBeenCalledWith('/api/changesets', {
      method: 'POST',
      body: { library_id: 'lib_1' },
    })
  })

  it('closes the progress modal and reports planning failures', async () => {
    vi.mocked(apiRequest).mockRejectedValueOnce(new Error('planner failed'))

    const ui = useUiStore()
    const { planChangeset } = useChangesetPlan()

    await expect(planChangeset('lib_1')).resolves.toBeNull()

    expect(ui.modal).toBeNull()
    expect(ui.toasts.at(-1)).toMatchObject({
      message: 'planner failed',
      tone: 'danger',
    })
  })
})
