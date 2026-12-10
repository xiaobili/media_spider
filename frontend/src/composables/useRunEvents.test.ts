import { describe, expect, it, vi } from 'vitest'
import { effectScope, nextTick, shallowRef } from 'vue'
import { flushPromises } from '@vue/test-utils'

vi.mock('@/api/client', () => {
  class ApiError extends Error {
    status: number
    code: string

    constructor(status: number, code: string, message: string) {
      super(message)
      this.status = status
      this.code = code
    }
  }
  return { apiRequest: vi.fn(), ApiError }
})

import { ApiError, apiRequest } from '@/api/client'
import type { RunDTO } from '@/api/types'
import {
  applyRunEvent,
  initialRunEventState,
  useRunEvents,
  type RunEventState,
} from '@/composables/useRunEvents'

const snapshot = {
  id: 'run_1',
  library_id: 'lib_1',
  kind: 'identify',
  scan_mode: 'incremental',
  scope_item_id: null,
  status: 'running',
  stage: 'scan',
  stats: {
    scanned: 10,
    processed: 2,
    skipped: 8,
    missing: 0,
    merged: 0,
    parsed: 0,
    matched: 0,
    needs_review: 0,
    rejected: 0,
  },
  error: null,
  created_at: '2026-12-10T00:00:00.000Z',
  started_at: '2026-12-10T00:00:01.000Z',
  finished_at: null,
} as RunDTO

function apply(state: RunEventState, type: string, data: unknown): RunEventState {
  return applyRunEvent(state, { type, data })
}

describe('applyRunEvent', () => {
  it('replaces the snapshot on snapshot events', () => {
    const state = apply(initialRunEventState(), 'snapshot', snapshot)
    expect(state.snapshot?.id).toBe('run_1')
    expect(state.status).toBe('running')
  })

  it('appends logs once by id and ignores duplicates', () => {
    let state = initialRunEventState()
    state = apply(state, 'log', {
      id: 'log_1',
      level: 'info',
      message: 'scan started',
      at: '2026-12-10T00:00:02.000Z',
    })
    state = apply(state, 'log', {
      id: 'log_1',
      level: 'info',
      message: 'scan started',
      at: '2026-12-10T00:00:02.000Z',
    })
    state = apply(state, 'log', {
      id: 'log_2',
      level: 'warn',
      message: 'retry',
      at: '2026-12-10T00:00:03.000Z',
    })
    expect(state.logs.map((log) => log.id)).toEqual(['log_1', 'log_2'])
  })

  it('tracks progress and terminal status', () => {
    let state = apply(initialRunEventState(), 'progress', {
      stage: 'scrape',
      done: 3,
      total: 4,
      percent: 75,
      stats: snapshot.stats,
    })
    expect(state.progress?.percent).toBe(75)

    state = apply(state, 'done', { status: 'completed', stats: snapshot.stats, error: null })
    expect(state.status).toBe('completed')
    expect(state.done).toBe(true)
  })
})

it('closes the SSE connection when a probe returns 401', async () => {
  class FakeEventSource {
    static instances: FakeEventSource[] = []
    closed = false
    onerror: (() => void) | null = null

    constructor(public url: string) {
      FakeEventSource.instances.push(this)
    }

    addEventListener(): void {
      // Listeners are exercised through applyRunEvent directly.
    }

    close(): void {
      this.closed = true
    }
  }
  vi.stubGlobal('EventSource', FakeEventSource)
  vi.mocked(apiRequest).mockRejectedValueOnce(
    new ApiError(401, 'UNAUTHORIZED', 'expired'),
  )

  const scope = effectScope()
  const runId = shallowRef<string | null>('run_1')
  scope.run(() => useRunEvents(runId))
  await nextTick()

  const source = FakeEventSource.instances.at(-1)
  expect(source).toBeDefined()
  source?.onerror?.()
  await flushPromises()

  expect(apiRequest).toHaveBeenCalledWith('/api/auth/me')
  expect(source?.closed).toBe(true)

  scope.stop()
  vi.unstubAllGlobals()
})
