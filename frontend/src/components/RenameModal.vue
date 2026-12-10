<script setup lang="ts">
import { shallowRef, watch } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'

import { apiRequest } from '@/api/client'
import type { ChangeSetAckDTO, ItemDetailDTO } from '@/api/types'
import Icon from '@/components/Icon.vue'
import { waitForChangeset } from '@/lib/changesetPoll'
import { useUiStore } from '@/stores/ui'

const props = defineProps<{
  open: boolean
  item: ItemDetailDTO | null
  defaultTarget?: string
}>()
const emit = defineEmits<{ close: []; renamed: [] }>()

const ui = useUiStore()
const queryClient = useQueryClient()
const target = shallowRef('')
const pending = shallowRef(false)
const error = shallowRef<string | null>(null)

watch(
  () => [props.open, props.item, props.defaultTarget] as const,
  () => {
    if (!props.open) return
    target.value = props.defaultTarget || props.item?.display_path || ''
    error.value = null
  },
  { immediate: true },
)

async function submit(): Promise<void> {
  if (!props.item) return
  if (!target.value.trim()) {
    error.value = '目标路径不能为空。'
    return
  }
  pending.value = true
  error.value = null
  try {
    const ack = await apiRequest<ChangeSetAckDTO>(
      `/api/items/${props.item.id}/rename`,
      {
        method: 'POST',
        body: { target_path: target.value.trim() },
      },
    )
    ui.pushToast('正在重命名…', 'info')
    const result = await waitForChangeset(ack.id)
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['item'] }),
      queryClient.invalidateQueries({ queryKey: ['item-tree'] }),
      queryClient.invalidateQueries({ queryKey: ['item-history'] }),
      queryClient.invalidateQueries({ queryKey: ['items'] }),
      queryClient.invalidateQueries({ queryKey: ['libraries'] }),
    ])
    if (result.status === 'failed') {
      ui.pushToast('重命名失败，请查看变更单日志。', 'danger')
    } else if (result.status === 'partially_applied') {
      ui.pushToast('重命名部分完成，请查看变更单。', 'warning')
    } else {
      ui.pushToast('重命名完成', 'success')
    }
    emit('renamed')
    emit('close')
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '重命名失败'
  } finally {
    pending.value = false
  }
}

function close(): void {
  if (pending.value) return
  emit('close')
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="fixed inset-0 z-[85] flex items-center justify-center bg-[rgba(4,6,9,0.72)] p-5 backdrop-blur-[6px]"
      @click.self="close"
    >
      <section
        class="w-[min(560px,100%)] rounded-[18px] border border-white/15 bg-base-200 shadow-2xl"
        role="dialog"
        aria-modal="true"
        aria-labelledby="rename-title"
      >
        <header class="flex items-center justify-between gap-3 px-5 pb-3 pt-4">
          <h2 id="rename-title" class="text-lg font-semibold">重命名条目</h2>
          <button class="btn btn-ghost btn-sm btn-square" type="button" aria-label="关闭" @click="close">
            <Icon name="close" :size="18" />
          </button>
        </header>
        <form class="grid gap-3 px-5 pb-5" @submit.prevent="submit">
          <p class="text-xs text-base-content/40">
            媒体库内的条目可以单独重命名，不会影响其他条目；操作会记录到变更单。
          </p>
          <label class="field">
            <span>目标路径</span>
            <input v-model="target" class="input input-bordered mono" aria-label="目标路径" />
            <span class="hint">包含媒体库根路径，例如 /Movies/新名称 (2024)/新名称 (2024).mkv</span>
          </label>
          <p v-if="error" class="rounded-lg border border-error/30 bg-error/10 px-3 py-2 text-xs text-error" role="alert">
            {{ error }}
          </p>
          <div class="flex justify-end gap-2">
            <button class="btn btn-ghost" type="button" @click="close">取消</button>
            <button class="btn btn-primary" type="submit" :disabled="pending">
              <span v-if="pending" class="loading loading-spinner loading-xs"></span>
              确认重命名
            </button>
          </div>
        </form>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.field > span:first-child {
  font-size: 11.5px;
  font-weight: 600;
  color: rgba(242, 245, 249, 0.7);
}

.hint {
  font-size: 10.5px;
  color: rgba(242, 245, 249, 0.4);
}
</style>
