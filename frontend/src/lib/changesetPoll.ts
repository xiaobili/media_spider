import { apiRequest } from '@/api/client'
import type { ChangeSetDTO } from '@/api/types'

const TERMINAL = new Set(['applied', 'partially_applied', 'failed', 'undone'])

export interface WaitForChangesetOptions {
  timeoutMs?: number
  intervalMs?: number
}

export async function waitForChangeset(
  changesetId: string,
  options: WaitForChangesetOptions = {},
): Promise<ChangeSetDTO> {
  const timeoutMs = options.timeoutMs ?? 120_000
  const intervalMs = options.intervalMs ?? 1000
  const deadline = Date.now() + timeoutMs
  for (;;) {
    const changeset = await apiRequest<ChangeSetDTO>(
      `/api/changesets/${changesetId}`,
    )
    if (TERMINAL.has(changeset.status)) return changeset
    if (Date.now() >= deadline) return changeset
    await new Promise((resolve) => window.setTimeout(resolve, intervalMs))
  }
}
