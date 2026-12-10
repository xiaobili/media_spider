<script setup lang="ts">
import type { ItemSummaryDTO, LibraryDTO } from '@/api/types'
import PosterCard from '@/components/PosterCard.vue'

defineProps<{
  items: ItemSummaryDTO[]
  library: LibraryDTO
  selectionMode: boolean
  selected: Set<string>
}>()

const emit = defineEmits<{
  open: [item: ItemSummaryDTO]
  select: [item: ItemSummaryDTO]
  action: [payload: { type: string; item: ItemSummaryDTO }]
}>()
</script>

<template>
  <div
    class="grid grid-cols-[repeat(auto-fill,minmax(150px,1fr))] gap-x-3.5 gap-y-4.5 md:grid-cols-[repeat(auto-fill,minmax(168px,1fr))] xl:grid-cols-[repeat(auto-fill,minmax(178px,1fr))] max-sm:grid-cols-[repeat(auto-fill,minmax(122px,1fr))] max-sm:gap-x-2.5 max-sm:gap-y-3.5"
  >
    <PosterCard
      v-for="item in items"
      :key="item.id"
      :item="item"
      :library="library"
      :selection-mode="selectionMode"
      :selected="selected.has(item.id)"
      @open="emit('open', $event)"
      @select="emit('select', $event)"
      @action="emit('action', $event)"
    />
  </div>
</template>
