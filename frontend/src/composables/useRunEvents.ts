import { onScopeDispose, shallowRef, watch, type Ref } from 'vue'

import { ApiError, apiRequest } from '@/api/client'
import type { MeDTO, RunDTO, RunStatsDTO } from '@/api/types'

export interface RunLogEntry {
  id: string
  level: string
  message: string
  at: string
}

export interface RunProgress {
  stage: string
  done: number
  total: number
  percent: number
  stats: RunStatsDTO
}

export interface RunEventState {
  snapshot: RunDTO | null
  logs: RunLogEntry[]
  progress: RunProgress | null
  status: string
  done: boolean
}

export interface RunEvent {
  type: string
  data: unknown
}

const TERMINAL = new Set(['completed', 'failed', 'cancelled', 'interrupted'])

export function initialRunEventState(): RunEventState {
  return {
    snapshot: null,
    logs: [],
    progress: null,
    status: 'idle',
    done: false,
  }
}

export function applyRunEvent(
  state: RunEventState,
  event: RunEvent,
): RunEventState {
  if (event.type === 'snapshot') {
    const snapshot = event.data as RunDTO
    return {
      ...state,
      snapshot,
      status: snapshot.status,
      done: TERMINAL.has(snapshot.status),
    }
  }
  if (event.type === 'log') {
    const entry = event.data as Partial<RunLogEntry>
    const id = String(entry.id ?? `log-${state.logs.length}`)
    if (state.logs.some((log) => log.id === id)) return state
    return {
      ...state,
      logs: [
        ...state.logs,
        {
          id,
          level: String(entry.level ?? 'info'),
          message: String(entry.message ?? ''),
          at: String(entry.at ?? ''),
        },
      ],
    }
  }
  if (event.type === 'progress') {
    return { ...state, progress: event.data as RunProgress }
  }
  if (event.type === 'done') {
    const payload = event.data as { status?: string }
    return {
      ...state,
      status: payload.status ?? state.status,
      done: true,
    }
  }
  return state
}

export function useRunEvents(runId: Ref<string | null>) {
  const state = shallowRef(initialRunEventState())
  let source: EventSource | null = null
  let lastAuthProbe = 0

  function close(): void {
    source?.close()
    source = null
  }

  function connect(id: string): void {
    close()
    state.value = initialRunEventState()
    source = new EventSource(`/api/runs/${id}/events`)
    const types = ['snapshot', 'log', 'progress', 'done', 'heartbeat']
    for (const type of types) {
      source.addEventListener(type, (event) => {
        try {
          const data = JSON.parse((event as MessageEvent).data) as unknown
          state.value = applyRunEvent(state.value, { type, data })
        } catch {
          // Ignore malformed SSE frames; EventSource will continue.
        }
        if (type === 'done') close()
      })
    }
    source.onerror = () => {
      const now = Date.now()
      if (now - lastAuthProbe < 10_000) return
      lastAuthProbe = now
      void apiRequest<MeDTO>('/api/auth/me').catch((error: unknown) => {
        if (error instanceof ApiError && error.status === 401) close()
      })
    }
  }

  watch(
    runId,
    (id) => {
      if (id) connect(id)
      else {
        close()
        state.value = initialRunEventState()
      }
    },
    { immediate: true },
  )

  onScopeDispose(close)
  return { state, close }
}
