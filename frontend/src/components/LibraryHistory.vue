<script setup lang="ts">
import type { ChangeSetSummaryDTO } from '@/api/types'
import Icon from '@/components/Icon.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import { formatDateTime } from '@/lib/format'

defineProps<{ changesets: ChangeSetSummaryDTO[] }>()

const emit = defineEmits<{ open: [id: string] }>()

function badgeStatus(status: string): string {
  return status === 'applied' ? 'applied_cs' : status
}

function dotColor(status: string): string {
  if (status === 'applied') return 'var(--color-success)'
  if (status === 'planned') return 'var(--color-secondary)'
  if (status === 'undone') return 'var(--color-base-content)'
  return 'var(--color-warning)'
}
</script>

<template>
  <div class="rounded-xl border border-white/8 bg-base-200 p-1.5">
    <button
      v-for="changeset in changesets"
      :key="changeset.id"
      class="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2.5 text-left hover:bg-base-300"
      type="button"
      @click="emit('open', changeset.id)"
    >
      <span
        class="h-2 w-2 shrink-0 rounded-full"
        :style="{ backgroundColor: dotColor(changeset.status) }"
      ></span>
      <span class="min-w-0 flex-1">
        <span class="block truncate text-xs font-semibold">
          {{ formatDateTime(changeset.created_at) }} · {{ changeset.policy === 'auto' ? '自动' : '审核' }}运行
        </span>
        <span class="block truncate text-[10.5px] text-base-content/40">
          {{ changeset.stats.items }} 部有变更 · {{ changeset.stats.ops }} 个操作 · 剔除
          {{ changeset.stats.skipped_noop }}
          <template v-if="changeset.applied_at"> · {{ formatDateTime(changeset.applied_at) }} 应用</template>
        </span>
      </span>
      <StatusBadge :status="badgeStatus(changeset.status)" />
      <Icon name="chevronRight" :size="16" class="text-base-content/30" />
    </button>
    <div v-if="!changesets.length" class="px-4 py-10 text-center text-xs text-base-content/40">
      还没有整理记录。运行识别并生成变更单后，这里会显示变更历史。
    </div>
  </div>
</template>
