import { describe, expect, it } from 'vitest'

import type { RunDTO } from '@/api/types'
import {
  applyRunEvent,
  initialRunEventState,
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
