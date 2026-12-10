<script setup lang="ts">
import { computed } from 'vue'

import type { ItemHistoryEntryDTO, ItemSummaryDTO } from '@/api/types'
import StatusBadge from '@/components/StatusBadge.vue'
import { formatDateTime } from '@/lib/format'

const props = defineProps<{
  entries: ItemHistoryEntryDTO[]
  items: ItemSummaryDTO[]
}>()

const itemMap = computed(
  () => new Map(props.items.map((item) => [item.id, item])),
)

const OP_LABELS: Record<string, string> = {
  mkdir: '建目录',
  rename: '重命名',
  move: '移动',
  upload: '上传',
  write_text: '写入',
}

function itemName(itemId: string | null): string {
  if (!itemId) return '媒体库'
  const item = itemMap.value.get(itemId)
  return item?.matched_title ?? item?.title ?? itemId
}
</script>

<template>
  <section class="rounded-xl border border-white/8 bg-base-200 p-4">
    <div class="mb-3 flex items-center justify-between gap-3">
      <h2 class="text-[15px] font-semibold">整理记录</h2>
      <span class="text-[11px] text-base-content/40">该条目的操作历史</span>
    </div>
    <div v-if="!entries.length" class="rounded-xl border border-dashed border-white/15 px-4 py-10 text-center text-xs text-base-content/40">
      还没有整理记录。
    </div>
    <div v-else class="flex flex-col gap-3">
      <article v-for="entry in entries" :key="entry.changeset.id" class="rounded-xl border border-white/8 bg-white/[0.012] p-3">
        <div class="mb-2 flex flex-wrap items-center justify-between gap-2">
          <div>
            <div class="text-xs font-semibold">
              {{ formatDateTime(entry.changeset.created_at) }} ·
              {{ entry.changeset.policy === 'auto' ? '自动' : '审核' }}运行
            </div>
            <div class="text-[10.5px] text-base-content/40">{{ entry.changeset.id }}</div>
          </div>
          <StatusBadge :status="entry.changeset.status === 'applied' ? 'applied_cs' : entry.changeset.status" />
        </div>
        <div class="flex flex-col gap-1.5">
          <div
            v-for="op in entry.operations"
            :key="op.id"
            class="rounded-lg border border-white/8 bg-base-200/60 p-2"
          >
            <div class="mb-0.5 flex flex-wrap items-center gap-1.5">
              <span class="text-[10px] font-bold uppercase tracking-[0.06em] text-primary">
                {{ OP_LABELS[op.kind] ?? op.kind }}
              </span>
              <span class="text-[10.5px] text-base-content/40">{{ itemName(op.item_id) }}</span>
              <span class="mono text-[10.5px] text-base-content/50">{{ op.confidence ?? '—' }}</span>
              <StatusBadge :status="op.status === 'applied' ? 'applied_cs' : op.status" />
            </div>
            <div class="mono break-all text-[10.5px] text-base-content/60">
              {{ op.source_path ?? '—' }} → {{ op.target_path ?? '—' }}
            </div>
          </div>
        </div>
      </article>
    </div>
  </section>
</template>
