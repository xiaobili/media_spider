<script setup lang="ts">
import type { ItemSummaryDTO } from '@/api/types'
import Icon from '@/components/Icon.vue'
import PosterArt from '@/components/PosterArt.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import type { ReviewGroup } from '@/lib/changeset'
import { itemTitle, kindLabel } from '@/lib/item'

defineProps<{
  groups: ReviewGroup[]
  activeKey: string | null
  selectedGroups: Set<string>
}>()

const emit = defineEmits<{
  activate: [key: string]
  toggleGroup: [key: string]
}>()

function topTitle(group: ReviewGroup): string {
  return group.top ? itemTitle(group.top) : '未知条目'
}

function topMeta(group: ReviewGroup): string {
  if (!group.top) return `${group.operations.length} 个操作`
  const pending = group.operations.filter((op) => op.status === 'pending').length
  return `${group.top.confidence ?? '—'} · ${pending} 个待应用操作`
}

function topLibraryLabel(group: ReviewGroup): string {
  return group.top ? kindLabel(group.top) : '条目已不存在'
}

function poster(item: ItemSummaryDTO | null): {
  id: string
  title: string
  posterUrl: string | null
} {
  return {
    id: item?.id ?? 'unknown',
    title: item ? itemTitle(item) : '未知条目',
    posterUrl: item?.poster_url ?? null,
  }
}
</script>

<template>
  <aside class="max-h-[calc(100vh-190px)] overflow-auto rounded-[14px] border border-white/8 bg-base-200 p-1.5 md:sticky md:top-[86px]">
    <article
      v-for="group in groups"
      :key="group.key"
      class="grid cursor-pointer grid-cols-[auto_46px_minmax(0,1fr)_auto] items-center gap-2.5 rounded-[10px] border p-2.5"
      :class="activeKey === group.key ? 'border-primary/28 bg-primary/[0.08]' : 'border-transparent hover:bg-white/[0.035]'"
      @click="emit('activate', group.key)"
    >
      <label class="flex h-[18px] w-[18px] items-center justify-center" @click.stop>
        <input
          class="checkbox checkbox-primary checkbox-sm"
          type="checkbox"
          :checked="selectedGroups.has(group.key)"
          :aria-label="`选择 ${topTitle(group)}`"
          @change="emit('toggleGroup', group.key)"
        />
      </label>
      <div class="w-[46px]">
        <PosterArt
          :item-id="poster(group.top).id"
          :title="poster(group.top).title"
          :poster-url="poster(group.top).posterUrl"
        />
      </div>
      <div class="min-w-0">
        <div class="truncate text-[12.5px] font-semibold leading-snug">{{ topTitle(group) }}</div>
        <div class="mt-0.5 text-[10.5px] text-base-content/40">
          {{ topLibraryLabel(group) }} · {{ topMeta(group) }}
        </div>
      </div>
      <StatusBadge v-if="group.top" :status="group.top.status" />
      <Icon v-else name="alert" :size="16" class="text-warning" />
    </article>
    <p v-if="!groups.length" class="px-4 py-10 text-center text-xs text-base-content/40">
      这个变更单没有操作。
    </p>
  </aside>
</template>
