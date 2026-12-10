<script setup lang="ts">
import type { ItemSummaryDTO, LibraryDTO } from '@/api/types'
import PosterArt from '@/components/PosterArt.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import { confidenceClass } from '@/lib/format'
import { itemSubtitle, itemTitle, kindLabel } from '@/lib/item'

defineProps<{
  items: ItemSummaryDTO[]
  library: LibraryDTO
  selectionMode: boolean
  selected: Set<string>
}>()

const emit = defineEmits<{
  open: [item: ItemSummaryDTO]
  select: [item: ItemSummaryDTO]
}>()

function choose(item: ItemSummaryDTO, selectionMode: boolean): void {
  if (selectionMode) emit('select', item)
  else emit('open', item)
}
</script>

<template>
  <div class="overflow-x-auto rounded-xl border border-white/8 bg-base-200">
    <table class="table table-sm min-w-[760px]">
      <thead>
        <tr>
          <th>标题</th>
          <th>年份 / 季集</th>
          <th>状态</th>
          <th>置信度</th>
          <th>来源</th>
          <th></th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="item in items"
          :key="item.id"
          class="cursor-pointer hover:bg-white/[0.035]"
          @click="choose(item, selectionMode)"
        >
          <td>
            <div class="flex min-w-0 items-center gap-2.5">
              <input
                v-if="selectionMode"
                class="checkbox checkbox-primary checkbox-sm"
                type="checkbox"
                :checked="selected.has(item.id)"
                :aria-label="`选择 ${itemTitle(item)}`"
                @click.stop
                @change="emit('select', item)"
              />
              <div class="w-[30px] shrink-0">
                <PosterArt
                  :item-id="item.id"
                  :title="itemTitle(item)"
                  :poster-url="item.poster_url"
                />
              </div>
              <div class="min-w-0">
                <div class="truncate text-xs font-semibold">{{ itemTitle(item) }}</div>
                <div class="truncate text-[10.5px] text-base-content/40">
                  {{ item.original_title ?? kindLabel(item, library) }}
                </div>
              </div>
            </div>
          </td>
          <td class="mono">{{ itemSubtitle(item) }}</td>
          <td><StatusBadge :status="item.status" /></td>
          <td>
            <span class="mono text-[11.5px]" :class="`confidence-${confidenceClass(item.confidence)}`">
              {{ item.confidence ?? '—' }}
            </span>
          </td>
          <td class="max-w-[220px] truncate text-[10.5px] text-base-content/40">
            {{ item.display_path }}
          </td>
          <td>
            <button class="btn btn-ghost btn-sm" type="button" @click.stop="emit('open', item)">
              查看
            </button>
          </td>
        </tr>
      </tbody>
    </table>
  </div>

  <div class="flex flex-col gap-2 sm:hidden">
    <article
      v-for="item in items"
      :key="item.id"
      class="flex items-center gap-2.5 rounded-xl border border-white/8 bg-base-200 p-2.5"
      @click="choose(item, selectionMode)"
    >
      <div class="w-8 shrink-0">
        <PosterArt :item-id="item.id" :title="itemTitle(item)" :poster-url="item.poster_url" />
      </div>
      <div class="min-w-0 flex-1">
        <div class="truncate text-xs font-semibold">{{ itemTitle(item) }}</div>
        <div class="truncate text-[10.5px] text-base-content/40">
          {{ itemSubtitle(item) }} · {{ item.original_title ?? kindLabel(item, library) }}
        </div>
      </div>
      <StatusBadge :status="item.status" />
    </article>
  </div>
</template>
