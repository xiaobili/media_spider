import { apiRequest } from '@/api/client'
import { useUiStore } from '@/stores/ui'

export interface ChangesetCreatedDTO {
  id: string
}

/**
 * Generates a changeset while giving the click immediate feedback.
 *
 * `POST /api/changesets` plans operations and runs endpoint preflight
 * synchronously on the server, so it can take seconds. The progress
 * modal must therefore be opened synchronously, before the first
 * await, or the button appears frozen for the whole request.
 */
export function useChangesetPlan() {
  const ui = useUiStore()

  function dismissProgress(): void {
    // Never close a different modal the user may have opened after
    // dismissing the progress dialog while the request was in flight.
    if (ui.modal?.kind === 'progress') ui.closeModal()
  }

  async function planChangeset(
    libraryId: string,
    itemIds?: string[],
  ): Promise<ChangesetCreatedDTO | null> {
    const scope = itemIds?.length
      ? `读取 ${itemIds.length} 个条目的识别结果…`
      : '读取媒体库的识别结果…'
    ui.openProgress(
      '正在生成变更单',
      [
        scope,
        '规划目标路径与元数据…',
        '检查目标端点可用性…',
        '写入变更单…',
      ],
      { indeterminate: true },
    )
    try {
      return await apiRequest<ChangesetCreatedDTO>('/api/changesets', {
        method: 'POST',
        body: {
          library_id: libraryId,
          ...(itemIds?.length ? { item_ids: itemIds } : {}),
        },
      })
    } catch (error) {
      ui.pushToast(
        error instanceof Error ? error.message : '生成变更单失败',
        'danger',
      )
      return null
    } finally {
      dismissProgress()
    }
  }

  return { planChangeset }
}
